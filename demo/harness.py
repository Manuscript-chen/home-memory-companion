"""v2 线束自检：背景模型 + 触发 + 状态机 + 证据 + 数据库 + 问答，全部在隔离目录。

与真机无关：这里用合成的 MOG2 前景和自造检测框走通软件链路，不打开摄像头，
也不代表实拍有效像素、夜间或 24 小时连续运行已经验证。

隔离规则（说明书 6.3）：
- 默认用 isolation.prepare_run("harness") 新建 data/acceptance/ 下的库和证据目录；
- 显式 --db/--evidence 指到真实库或真实证据目录时直接拒绝，不打开、不清理；
- 所有清理只发生在隔离库上；本脚本不会调用真实库的 delete_all。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import argparse
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import yaml

import background
import evidence
import instances
import isolation
import memory
import state_machine
import trigger

ROOT = _REPO_ROOT
W, H = 640, 480
BASE = datetime(2026, 11, 18, 8, 0, 0)
PASS_SENTENCE = "线束通过。隔离、状态机、证据命名、数据库和问答均符合说明书第 6、8、9 章。"
FAILURES: list[str] = []


def expect(cond: bool, message: str) -> None:
    if not cond:
        FAILURES.append(message)


def ts_of(seconds: float) -> str:
    return (BASE + timedelta(seconds=round(seconds, 3))).strftime("%Y-%m-%dT%H:%M:%S")


def dt_of(seconds: float) -> datetime:
    return BASE + timedelta(seconds=round(seconds, 3))


def guard(label: str, value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).resolve()
    try:
        isolation.assert_isolated(path)
    except isolation.IsolationError as exc:
        print(f"拒绝：{label} {path} 不是隔离路径：{exc}")
        raise SystemExit(2)
    return path


def load_sites() -> dict:
    data = yaml.safe_load((ROOT / "config" / "sites.yaml").read_text(encoding="utf-8"))
    return {cam["id"]: cam for cam in data["cameras"]}


class Lane:
    """一路摄像头的最小软件链路：背景→触发→状态机→证据→数据库。"""

    def __init__(self, cam: dict, conn, evidence_dir: Path) -> None:
        self.cam = cam
        self.cam_id = cam["id"]
        self.slot_id = cam["slot_id"]
        self.conn = conn
        self.evidence_dir = evidence_dir
        self.background = background.create_background("mog2")
        self.trigger = trigger.Trigger()
        self.tracks: list = []
        self.instances = instances.InstanceMap()
        self.events: list[dict] = []
        self.writes: list[str] = []
        self.clock = 0.0

    def advance(self, frames: int) -> float:
        self.clock += frames * 0.2
        return self.clock

    def step(self, frame, detections, now: float | None = None) -> list[dict]:
        import cv2
        import numpy as np

        if now is not None:
            self.clock = now
        small = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        self.trigger.observe_brightness(self.clock, float(np.mean(gray)))
        learning = 0 if self.clock < self.trigger.freeze_until else -1
        mask = self.background.apply(gray, learningRate=learning)
        _ret, mask = cv2.threshold(mask, 200, 255, cv2.THRESH_BINARY)
        area = float(np.count_nonzero(mask)) / float(W * H)
        if self.clock < self.trigger.freeze_until:
            return []
        if not self.trigger.update(self.clock, area):
            # 主码流窗口关闭后仍有未结束的轨迹：像 run_camera 的窗口尾部一样，
            # 继续用空检测把 removed/occluded 判定完，避免轨迹永远悬着。
            if not any(not track.closed for track in self.tracks):
                return []
            detections = []

        emitted = state_machine.update_tracks(self.tracks, detections, self.clock, W, H)
        written: list[dict] = []
        for cls, action, score, track_id in emitted:
            if track_id is None:
                instance_id = 1
            else:
                instance_id = self.instances.get(cls, track_id)
            when = dt_of(self.clock)
            path = ""
            if action in evidence.PHOTO_ACTIONS:
                path = evidence.save_frame(
                    frame,
                    self.evidence_dir,
                    self.cam_id,
                    cls,
                    instance_id,
                    action,
                    when,
                )
                if not path:
                    FAILURES.append(f"{cls} {action} 的证据图片没写成")
                else:
                    self.writes.append(path)
            memory.apply_event(
                self.conn,
                ts_of(self.clock),
                cls,
                self.slot_id,
                action,
                round(float(score), 4),
                self.cam_id,
                path,
                instance_id=instance_id,
            )
            row = {"cam": self.cam_id, "object": cls, "instance": instance_id,
                   "action": action, "score": round(float(score), 4), "ts": ts_of(self.clock),
                   "evidence": path}
            self.events.append(row)
            written.append(row)
        for track in self.tracks:
            if track.closed and track.track_id is not None:
                self.instances.release(track.cls, track.track_id)
        return written


def frame_with_box(x: float, y: float = 240.0):
    import numpy as np

    frame = np.zeros((H, W, 3), dtype=np.uint8)
    frame[:, :] = 40
    x0 = max(0, int(x) - 40)
    x1 = min(W, int(x) + 40)
    frame[int(y) - 30 : int(y) + 30, x0:x1] = 230
    return frame


def empty_frame():
    import numpy as np

    frame = np.zeros((H, W, 3), dtype=np.uint8)
    frame[:, :] = 40
    return frame


def idle(lane: Lane, frames: int = 20) -> None:
    """空场重置：让背景学走残留、触发冷却，不产生事件。"""
    for _ in range(frames):
        lane.step(empty_frame(), [])
        lane.advance(1)


def still(lane: Lane, x: float, score: float, track_id: int | None, frames: int = 16) -> None:
    for _ in range(frames):
        det = ("keys", x, 240, score) if track_id is None else ("keys", x, 240, score, track_id)
        lane.step(frame_with_box(x), [det])
        lane.advance(1)


def run_lane(conn, evidence_dir: Path) -> Lane:
    lane = Lane(load_sites()["cam_entry"], conn, evidence_dir)

    # 1) 空场：背景学习，不产生事件。
    idle(lane, 40)
    expect(lane.events == [], "空场不应产生事件")

    # 2) 亮度突变冻结：冻结期内有运动也不写。
    lane.trigger.observe_brightness(lane.clock, 230.0)
    frozen = lane.trigger.freeze_until
    expect(frozen > lane.clock, "亮度突变应触发冻结")
    for _ in range(8):
        lane.step(frame_with_box(320), [("keys", 320, 240, 0.9, 11)])
        lane.advance(1)
    expect(lane.events == [], "亮度冻结期间不应产生事件")
    lane.clock = frozen + 0.4
    idle(lane, 20)

    # 3) 短促挥手：连续帧数不够，不触发。
    for _ in range(6):
        lane.step(frame_with_box(200), [("keys", 200, 240, 0.9, 12)])
        lane.advance(1)
    before = len(lane.events)
    for _ in range(12):
        lane.step(frame_with_box(200), [])
        lane.advance(1)
    expect(not any(e["action"] in ("placed", "removed") for e in lane.events[before:]),
           "短促移动不应产生 placed/removed，也不应存图")
    expect(not any(e["evidence"] for e in lane.events[before:]), "短促移动不应写证据图片")
    idle(lane, 20)

    # 4) 同类两件、编号不同且分开：各自 placed，两个实例、两张图。
    for _ in range(16):
        lane.step(
            frame_with_box(120),
            [("keys", 120, 240, 0.92, 31), ("keys", 520, 240, 0.55, 32)],
        )
        lane.advance(1)
    placed = [e for e in lane.events if e["action"] == "placed"]
    expect(len(placed) >= 2, f"分开的两件应各自 placed，实际 {len(placed)} 条")
    expect(len({e["instance"] for e in placed}) >= 2, "两件应有不同 instance_id")
    expect(all(e["evidence"] for e in placed), "placed 都应有证据路径")
    idle(lane, 20)

    # 5) 同类两件重叠且没有编号：unseparated 分记、不存图、状态可查。
    before = len(lane.events)
    for _ in range(16):
        lane.step(
            frame_with_box(300),
            [("keys", 300, 240, 0.88), ("keys", 330, 240, 0.66)],
        )
        lane.advance(1)
    unsep = [e for e in lane.events[before:] if e["action"] == "unseparated"]
    expect(len(unsep) == 2, f"重叠且编号不稳的两件应各报一次 unseparated，实际 {len(unsep)}")
    expect(all(e["evidence"] == "" for e in unsep), "unseparated 不应存图")
    expect(
        all(memory.get_state(conn, "keys", e["instance"])["action_visual"] == "unseparated"
            for e in unsep),
        "unseparated 应写进 object_states",
    )
    states = memory.get_states(conn, "keys")
    expect(len({s["instance_id"] for s in states}) >= 2, "分记应留下多行实例")
    idle(lane, 20)

    # 6) 分开后回到 placed（新轨迹，编号不复用）。
    before = len(lane.events)
    for _ in range(16):
        lane.step(
            frame_with_box(200),
            [("keys", 200, 240, 0.88, 71), ("keys", 500, 240, 0.66, 72)],
        )
        lane.advance(1)
    placed = [e for e in lane.events[before:] if e["action"] == "placed"]
    expect(len(placed) == 2, f"分开后应各报 placed，实际 {len(placed)}")
    idle(lane, 20)

    # 7) 逐渐移走：removed，存图。
    before = len(lane.events)
    for i in range(12):
        x = 200 + i * 25
        lane.step(frame_with_box(x), [("keys", x, 240, 0.90, 41)])
        lane.advance(1)
    for _ in range(25):
        lane.step(empty_frame(), [])
        lane.advance(1)
    removed = [e for e in lane.events[before:] if e["action"] == "removed"]
    expect(len(removed) == 1, f"移走应产生 1 条 removed，实际 {len(removed)} 条")
    expect(removed and removed[0]["evidence"], "removed 应存图")
    idle(lane, 20)

    # 8) 挡住（检测消失）：occluded，不存图。
    before = len(lane.events)
    for _ in range(16):
        lane.step(frame_with_box(300), [("keys", 300, 240, 0.93, 51)])
        lane.advance(1)
    for _ in range(25):
        lane.step(empty_frame(), [])
        lane.advance(1)
    occluded = [e for e in lane.events[before:] if e["action"] == "occluded"]
    expect(occluded, "检测消失应报 occluded")
    expect(all(e["evidence"] == "" for e in occluded), "occluded 不应存图")
    idle(lane, 20)

    # 9) 低分：placed 但置信度低，问答让看照片。
    before = len(lane.events)
    for _ in range(16):
        lane.step(frame_with_box(500), [("keys", 500, 240, 0.20, 61)])
        lane.advance(1)
    low = [e for e in lane.events[before:] if e["action"] == "placed"]
    expect(low and low[-1]["score"] < 0.40, "低分 placed 的分数应保留")
    return lane


def db_checks(conn, evidence_dir: Path, lane: Lane) -> None:
    rows = conn.execute(
        "SELECT object_id, instance_id, action_visual, ts_visual, evidence_path "
        "FROM object_states ORDER BY object_id, instance_id"
    ).fetchall()
    expect(rows, "object_states 不应为空")
    event_count = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
    expect(event_count == len(lane.events), f"事件数 {event_count} 应等于线束记录 {len(lane.events)}")
    expect(all(row["instance_id"] >= 1 for row in rows), "instance_id 应从 1 起")
    expect(all(row["ts_visual"] for row in rows if row["action_visual"]), "视觉行应有时间")

    for row in conn.execute(
        "SELECT action, evidence_path FROM events WHERE source='visual'"
    ).fetchall():
        if row["action"] in ("occluded", "unseparated"):
            expect(row["evidence_path"] == "", f"{row['action']} 事件的 evidence_path 应为空")

    jpgs = sorted(p.name for p in evidence_dir.glob("*.jpg"))
    expect(len(jpgs) == len(lane.writes), f"磁盘图片 {len(jpgs)} 应等于写入记录 {len(lane.writes)}")
    for name in jpgs:
        parts = name[:-4].rsplit("_", 4)
        expect(len(parts) == 5, f"证据文件名应为五段：{name}")
        if len(parts) == 5:
            expect(parts[2].isdigit() and int(parts[2]) >= 1, f"instance 段应为正整数：{name}")
            expect(parts[3] in ("placed", "removed"), f"只允许 placed/removed 存图：{name}")


    listed = conn.execute("SELECT COUNT(*) AS n FROM events WHERE evidence_path <> ''").fetchone()["n"]
    expect(listed == len(jpgs), "库里图片路径数应等于磁盘图片数")

    # 位置文件↔库对照（真实配置只读，只写隔离库）。
    import positions

    positions.sync_from_file(conn)
    diffs = positions.compare(conn)
    expect(diffs == [], f"位置文件与库应一致：{diffs[:2]}")

    # 计划：只走 memory，不调用写死真实库的 remind.py。
    due_before = memory.due_plans(conn, "2026-11-18T09:00:00")
    expect(due_before == [], "没有计划时 due 应为空")
    plan_id = memory.add_plan(conn, "看到钥匙放回玄关", "2026-11-18T09:00:00")
    due = memory.due_plans(conn, "2026-11-18T09:00:01")
    expect(any(p["id"] == plan_id for p in due), "到点计划应列入 due")
    memory.confirm_plan(conn, plan_id, "2026-11-18T09:05:00")
    expect(memory.due_plans(conn, "2026-11-18T09:06:00") == [], "确认后不再 due")
    done = conn.execute("SELECT done_source FROM plans WHERE id=?", (plan_id,)).fetchone()
    expect(done and done["done_source"] == "self_report", "确认来源应为 self_report")


def ask_checks(db: Path) -> None:
    reply = subprocess.run(
        [sys.executable, "qa/ask.py", "钥匙", "在哪", "--db", str(db), "--acceptance"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    expect(reply.returncode == 0, f"ask.py 应退出 0，实际 {reply.returncode}：{reply.stderr[-300:]}")
    expect(reply.stdout.strip().startswith(("摄像头看到钥匙", "钥匙最后出现", "我不能确定", "我没有钥匙")),
           f"ask.py 回答不合模板：{reply.stdout.strip()}")
    expect("路径：" in reply.stderr, "ask.py 应打印命中路径")

    timed = subprocess.run(
        [sys.executable, "qa/ask.py", "钥匙", "今天", "在哪", "--db", str(db), "--acceptance"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    expect(timed.returncode == 0, f"带时间词的 ask 应退出 0：{timed.stderr[-300:]}")

    # 使用中的真实库必须被 ask 拒绝。
    refused = subprocess.run(
        [sys.executable, "qa/ask.py", "钥匙", "在哪", "--db", str(isolation.REAL_DB), "--acceptance"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    expect(refused.returncode == 2, f"ask 对真实库应返回 2，实际 {refused.returncode}")
    expect("拒绝" in (refused.stdout + refused.stderr), "ask 拒绝时应说明原因")


def real_fingerprint() -> dict[str, str]:
    import hashlib

    result: dict[str, str] = {}
    if isolation.REAL_DB.exists():
        result["data/memory.db"] = hashlib.sha256(isolation.REAL_DB.read_bytes()).hexdigest()
    for path in sorted(isolation.REAL_EVIDENCE.rglob("*")):
        if path.is_file():
            rel = path.relative_to(isolation.ROOT).as_posix()
            result[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v2 线束自检（不打开摄像头）")
    parser.add_argument("--db", help="隔离库路径；默认 data/acceptance/harness-<时间>/memory.db")
    parser.add_argument("--evidence", help="隔离证据目录；默认与库同一个本轮目录")
    parser.add_argument("--skip-real-check", action="store_true", help="跳过真实库/证据前后校验")
    args = parser.parse_args(argv)

    before = real_fingerprint()
    db_arg = guard("库", args.db)
    ev_arg = guard("证据目录", args.evidence)
    db, ev = isolation.prepare_run("harness", db=db_arg, evidence=ev_arg)
    print(f"库：{db}")
    print(f"证据：{ev}")
    print(f"真实库：{isolation.REAL_DB}（只读，不打开）")
    print(f"真实证据：{isolation.REAL_EVIDENCE}（只读，不写入）")

    conn = memory.connect(db)
    try:
        lane = run_lane(conn, ev)
        db_checks(conn, ev, lane)
        ask_checks(db)
    finally:
        conn.close()

    after = real_fingerprint()
    if not args.skip_real_check:
        expect(before == after, "真实库或真实证据目录在运行中被改动了")
        if before == after:
            print("真实库与真实证据目录前后指纹一致：未被触碰。")

    print("\n事件：")
    for row in event_rows(db):
        print(f"  {row['ts']} {row['cam']} {row['object']} #{row['instance']} "
              f"{row['action']} {row['score']} {row['evidence']}")
    print("\n状态：")
    conn = memory.connect(db)
    try:
        object_ids = sorted({r["object_id"] for r in conn.execute(
            "SELECT DISTINCT object_id FROM object_states")})
        for object_id in object_ids:
            for state in memory.get_states(conn, object_id):
                print(f"  {object_id} #{state['instance_id']} "
                      f"{state['action_visual']} {state['ts_visual']} "
                      f"{state['evidence_path']}")
    finally:
        conn.close()

    if FAILURES:
        print("\n线束失败：")
        for message in FAILURES:
            print(f"  - {message}")
        return 1
    print(PASS_SENTENCE)
    print("说明：本线束使用合成前景与自造检测框，没有开摄像头，不是真机结果；"
          "实拍有效像素、夜间、24 小时连续（A3–A5）本轮未执行，不得写成通过。")
    return 0


def event_rows(db: Path):
    conn = memory.connect(db)
    try:
        for row in conn.execute(
            "SELECT ts, cam_id, object_id, instance_id, action, confidence, evidence_path "
            "FROM events ORDER BY id"
        ):
            yield {
                "ts": row["ts"], "cam": row["cam_id"], "object": row["object_id"],
                "instance": row["instance_id"], "action": row["action"],
                "score": row["confidence"], "evidence": row["evidence_path"],
            }
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
