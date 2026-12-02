"""v2 回放：把说明书里的三个历史场景写进隔离库和隔离证据目录。

只用于演示“同一份数据可以重放/追问”，不是真机采集。所有写入都在
isolation.prepare_run("replay") 新建的 data/acceptance/ 目录下；
--db/--evidence 指到真实库或真实证据目录时直接拒绝；--reset 只清隔离库。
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

import cv2
import numpy as np
import yaml

import evidence
import instances
import isolation
import memory
import state_machine

ROOT = _REPO_ROOT
W, H = 640, 480
PASS_SENTENCE = "回放通过。历史场景已写入隔离库与隔离证据目录，追问可复现。"
FAILURES: list[str] = []


def expect(cond: bool, message: str) -> None:
    if not cond:
        FAILURES.append(message)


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


def load_sites() -> list[dict]:
    data = yaml.safe_load((ROOT / "config" / "sites.yaml").read_text(encoding="utf-8"))
    return data["cameras"]


def locate(cameras: list[dict], object_id: str) -> tuple[str, str]:
    for cam in cameras:
        if object_id in (cam.get("objects") or []):
            return cam["id"], cam["slot_id"]
    raise AssertionError(f"配置里没有物品 {object_id}")


# 三个场景与说明书第 12 章一致；时间戳是回放用的固定历史时间。
SCENES = [
    {"object": "keys", "final": "placed", "score": 0.91, "ts": "2026-11-17T08:12:00"},
    {"object": "glasses_case", "final": "occluded", "score": 0.80, "ts": "2026-11-17T09:05:00"},
    {"object": "medicine_box", "final": "removed", "score": 0.80, "ts": "2026-11-17T12:30:00"},
]


def frame_with_box(x: float, y: float = 240.0):
    frame = np.zeros((H, W, 3), dtype=np.uint8)
    frame[:, :] = 40
    x0 = max(0, int(x) - 40)
    x1 = min(W, int(x) + 40)
    frame[int(y) - 30 : int(y) + 30, x0:x1] = 230
    return frame


def play_scene(scene: dict) -> list[tuple[str, float, float]]:
    """用状态机跑出 (action, score, 秒偏移)；返回本场景发出的全部事件。"""
    tracks: list = []
    emitted: list[tuple[str, float]] = []
    t = 0.0
    final = scene["final"]
    if final == "placed":
        for _ in range(16):
            emitted += [(a, s) for _c, a, s, _i in
                        state_machine.update_tracks(tracks, [(scene["object"], 320, 240,
                                                             scene["score"], 7)], t, W, H)]
            t += 0.2
    elif final == "occluded":
        for _ in range(16):
            emitted += [(a, s) for _c, a, s, _i in
                        state_machine.update_tracks(tracks, [(scene["object"], 320, 240,
                                                             scene["score"], 8)], t, W, H)]
            t += 0.2
        for _ in range(12):
            emitted += [(a, s) for _c, a, s, _i in
                        state_machine.update_tracks(tracks, [], t, W, H)]
            t += 0.2
    elif final == "removed":
        for i in range(12):
            emitted += [(a, s) for _c, a, s, _i in
                        state_machine.update_tracks(tracks, [(scene["object"], 200 + i * 25,
                                                             240, scene["score"], 9)], t, W, H)]
            t += 0.2
        for _ in range(12):
            emitted += [(a, s) for _c, a, s, _i in
                        state_machine.update_tracks(tracks, [], t, W, H)]
            t += 0.2
    else:
        raise AssertionError(final)
    return emitted, t


def earlier(ts: str, seconds: int) -> str:
    when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S") - timedelta(seconds=seconds)
    return when.strftime("%Y-%m-%dT%H:%M:%S")


def write_scene(conn, evidence_dir: Path, cameras: list[dict], scene: dict) -> list[dict]:
    object_id = scene["object"]
    cam_id, slot_id = locate(cameras, object_id)
    emitted, total = play_scene(scene)
    actions = [action for action, _score in emitted]
    expect(actions and actions[-1] == scene["final"],
           f"{object_id} 最后动作应为 {scene['final']}，实际 {actions[-1] if actions else None}")

    written: list[dict] = []
    for index, (action, score) in enumerate(emitted):
        if index == len(emitted) - 1:
            when = scene["ts"]
        else:
            when = earlier(scene["ts"], (len(emitted) - index) * 60)
        path = ""
        if action in evidence.PHOTO_ACTIONS:
            frame = frame_with_box(320 if action == "placed" else 200 + index * 25)
            path = evidence.save_frame(
                frame,
                evidence_dir,
                cam_id,
                object_id,
                1,
                action,
                datetime.strptime(when, "%Y-%m-%dT%H:%M:%S"),
            )
            expect(bool(path), f"{object_id} {action} 应写成证据图片")
        memory.apply_event(
            conn,
            when,
            object_id,
            slot_id,
            action,
            round(float(score), 4),
            cam_id,
            path,
            instance_id=1,
        )
        written.append({"object": object_id, "action": action, "ts": when,
                        "score": round(float(score), 4), "evidence": path})
    return written


def ask(db: Path, question: list[str]) -> str:
    result = subprocess.run(
        [sys.executable, "qa/ask.py", *question, "--db", str(db), "--acceptance"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    expect(result.returncode == 0,
           f"回放后的追问应退出 0（{question}）：{result.stderr[-300:]}")
    return result.stdout.strip()


def real_fingerprint() -> dict[str, str]:
    import hashlib

    result: dict[str, str] = {}
    if isolation.REAL_DB.exists():
        result["data/memory.db"] = hashlib.sha256(isolation.REAL_DB.read_bytes()).hexdigest()
    for path in sorted(isolation.REAL_EVIDENCE.rglob("*")):
        if path.is_file():
            result[path.relative_to(isolation.ROOT).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v2 历史场景回放（写入隔离目录）")
    parser.add_argument("--db", help="隔离库路径；默认 data/acceptance/replay-<时间>/memory.db")
    parser.add_argument("--evidence", help="隔离证据目录；默认与库同一个本轮目录")
    parser.add_argument("--reset", action="store_true", help="先清空本轮隔离库与隔离证据图片")
    parser.add_argument("--skip-real-check", action="store_true", help="跳过真实库/证据前后校验")
    args = parser.parse_args(argv)

    before = real_fingerprint()
    db_arg = guard("库", args.db)
    ev_arg = guard("证据目录", args.evidence)
    db, ev = isolation.prepare_run("replay", db=db_arg, evidence=ev_arg)
    print(f"库：{db}")
    print(f"证据：{ev}")
    print(f"真实库：{isolation.REAL_DB}（只读，不打开）")
    print(f"真实证据：{isolation.REAL_EVIDENCE}（只读，不写入）")

    conn = memory.connect(db)
    try:
        if args.reset:
            memory.clear_all_for_tests(conn, ev)
            print("已清空本轮隔离库与隔离证据图片（真实目录不受影响）")
        else:
            existing = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
            expect(existing == 0, f"非 --reset 时应写入空库，实际已有 {existing} 条事件")

        cameras = load_sites()
        all_rows: list[dict] = []
        for scene in SCENES:
            all_rows += write_scene(conn, ev, cameras, scene)

        print("\n回放事件：")
        for row in all_rows:
            print(f"  {row['ts']} {row['object']} {row['action']} "
                  f"{row['score']} {row['evidence']}")

        print("\n状态：")
        for scene in SCENES:
            for state in memory.get_states(conn, scene["object"]):
                print(f"  {scene['object']} #{state['instance_id']} "
                      f"{state['action_visual']} {state['ts_visual']} "
                      f"{state['evidence_path']}")

        # 追问示例：位置来自词表/细位置，证据路径来自本轮隔离目录。
        print("\n追问示例：")
        for question in (["钥匙", "在哪"], ["眼镜盒", "在哪"], ["药盒", "在哪"]):
            print(f"  {' '.join(question)} → {ask(db, question)}")

        # 证据文件必须是五段名，且 placed/removed 有图、occluded 无图。
        jpgs = sorted(ev.glob("*.jpg"))
        expect(jpgs, "回放应写出证据图片")
        for path in jpgs:
            parts = path.stem.rsplit("_", 4)
            expect(len(parts) == 5, f"证据文件名应为五段：{path.name}")
            expect(parts[3] in ("placed", "removed"), f"只有 placed/removed 存图：{path.name}")
        occluded = conn.execute(
            "SELECT evidence_path FROM events WHERE action='occluded'"
        ).fetchall()
        expect(all(row["evidence_path"] == "" for row in occluded), "occluded 事件的路径应为空")

        # 问使用中的真实库必须被拒绝。
        refused = subprocess.run(
            [sys.executable, "qa/ask.py", "钥匙", "在哪", "--db", str(isolation.REAL_DB),
             "--acceptance"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        )
        expect(refused.returncode == 2, "ask 对真实库应返回 2")
    finally:
        conn.close()

    after = real_fingerprint()
    if not args.skip_real_check:
        expect(before == after, "真实库或真实证据目录在回放中被改动了")
        if before == after:
            print("真实库与真实证据目录前后指纹一致：未被触碰。")

    if FAILURES:
        print("\n回放失败：")
        for message in FAILURES:
            print(f"  - {message}")
        return 1
    print(PASS_SENTENCE)
    print("说明：回放的是固定历史场景，不是真机采集；A3–A5 未执行，不得写成通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())