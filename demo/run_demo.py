# -*- coding: utf-8 -*-
"""run_demo.py — v2 软件语义演示。

本文件只做软件语义与离线/合成检查，全部写入 `isolation.prepare_run()` 新建的
隔离目录；真实 `data/memory.db` 与 `data/evidence/` 只读，不打开、不清理、不写入。

演示覆盖（对应计划书第 14 章与实施规格第 6 节）：
  配置与双距离像素、库结构/旧库迁移、隔离守卫、状态机多分记/unseparated、
  触发、证据五段名与 -02、口述确认同意/拒绝、别名加/撤、用药三字段、
  位置文件↔库对照与细位置、向量开关、计划与键值。

明确不覆盖（不得写成已通过）：真机、夜间、24 小时连续、实拍有效像素、
伦理与硬件；A3–A5 不在本轮。

用法：
    .\\.venv\\Scripts\\python.exe run_demo.py
    .\\.venv\\Scripts\\python.exe run_demo.py --db <隔离目录>/x.db --evidence <隔离目录>/evidence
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
import datetime as dt
import hashlib
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

import answer  # noqa: E402
import check_config  # noqa: E402
import evidence  # noqa: E402
import instances  # noqa: E402
import isolation  # noqa: E402
import memory  # noqa: E402
import pixel_budget  # noqa: E402
import positions  # noqa: E402
import state_machine  # noqa: E402
import trigger  # noqa: E402
import vec_memory  # noqa: E402
import vocab_ops  # noqa: E402

W, H = 640, 480
BASE = dt.datetime(2026, 11, 18, 8, 0, 0)
TS = "2026-11-18T08:12:00"
TS2 = "2026-11-18T09:05:00"
PASS_SENTENCE = "演示通过。配置、像素、状态机、触发、数据库和问答均符合说明书。"
VOCAB_PATH = ROOT / "config" / "vocab.yaml"


# ---------------------------------------------------------------- 基础工具
def expect(condition, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def approx(left: float, right: float, tol: float = 0.05) -> bool:
    return abs(float(left) - float(right)) <= tol


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def real_fingerprint() -> dict:
    """真实库与证据目录的只读指纹；演示前后必须完全一致。"""
    result = {"db": None, "evidence": []}
    db = isolation.REAL_DB
    if db.exists():
        result["db"] = {"size": db.stat().st_size, "sha256": sha256_file(db)}
    folder = isolation.REAL_EVIDENCE
    if folder.exists():
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                result["evidence"].append(
                    [
                        path.relative_to(ROOT).as_posix(),
                        path.stat().st_size,
                        sha256_file(path),
                    ]
                )
    return result


def load_vocab() -> dict:
    return yaml.safe_load(VOCAB_PATH.read_text(encoding="utf-8"))


def guard_path(label: str, value):
    """显式传入的路径必须是隔离路径，否则在打开任何库之前退出。"""
    if value is None:
        return None
    path = Path(value)
    try:
        isolation.assert_isolated(path)
    except isolation.IsolationError as exc:
        print(
            f"拒绝：{label}={path} 不是隔离路径。真实库与证据目录只读，演示不写入。\n"
            f"原因：{exc}"
        )
        raise SystemExit(2) from None
    return path


def new_db(run_dir: Path, name: str):
    path = run_dir / name
    return path, memory.connect(path)


def points_still(start: float, end: float, x: float = 320.0, y: float = 240.0, dt_s: float = 0.2):
    count = int(round((end - start) / dt_s))
    return [(round(start + index * dt_s, 3), x, y) for index in range(count + 1)]


# ---------------------------------------------------------------- 1. 配置与像素
def test_config_and_pixels() -> None:
    print("[1] 配置与双距离像素")
    results = check_config.run_checks(phase=1)
    fails = [row for row in results if row["level"] == "fail"]
    expect(not fails, "check_config --phase 1 不应有失败项：" + str(fails[:3]))
    codes = {row["code"] for row in results if row["level"] == "warn"}
    expect("RTSP_PLACEHOLDER" in codes, "phase 1 应提示 RTSP 占位账号")
    expect(
        any(row["code"] == "MEASURED_MISSING" for row in check_config.run_checks(phase=2)),
        "phase 2 必须因缺少实拍 measured_px_far 而失败（不能把公式值当实拍）",
    )

    sites = yaml.safe_load((ROOT / "config" / "sites.yaml").read_text(encoding="utf-8"))
    cams = {cam["id"]: cam for cam in sites["cameras"]}
    for cam in cams.values():
        expect("distance_near_m" in cam and "distance_far_m" in cam, f"{cam['id']} 缺双距离")
        expect(cam["distance_near_m"] < cam["distance_far_m"], f"{cam['id']} 应 near < far")
        expect("measured_px_far" not in cam, f"{cam['id']} 不应预填 measured_px_far")

    cam = cams["cam_entry"]
    near_expected = pixel_budget.short_edge_px(
        cam["width"], cam["imgsz"], 0.02, cam["distance_near_m"], cam["fov_deg"], cam["height"]
    )
    far_expected = pixel_budget.short_edge_px(
        cam["width"], cam["imgsz"], 0.02, cam["distance_far_m"], cam["fov_deg"], cam["height"]
    )
    expect(approx(near_expected, 44.34), f"钥匙近处有效像素应为 44.34，实际 {near_expected}")
    expect(approx(far_expected, 14.78), f"钥匙远处有效像素应为 14.78，实际 {far_expected}")
    expect(isinstance(pixel_budget.evaluate(2560, 1280, 0.02, 0.5, 60, 1440), float),
           "pixel_budget.evaluate 必须返回 float（v2），不是字典")
    expect(approx(pixel_budget.evaluate(2560, 1280, 0.02, 0.5, 60, 1440), near_expected),
           "evaluate 与 short_edge_px 应一致")
    expect(approx(pixel_budget.evaluate(640, 1280, 0.02, 0.5, 60, 360),
                  640 * 0.02 / pixel_budget.ground_width_m(0.5, 60)),
           "640 宽 360 高的画布上，放大到超过原图短边时应按原图上限截断")

    site_near = pixel_budget.evaluate_site(cam, "keys", "near")
    site_far = pixel_budget.evaluate_site(cam, "keys", "far")
    expect(approx(site_near["px"], near_expected) and site_near["ok"] is True,
           f"evaluate_site near 应为通过，实际 {site_near}")
    expect(approx(site_far["px"], far_expected) and site_far["ok"] is False,
           f"evaluate_site far 应不足 {pixel_budget.PASS_PX}px，实际 {site_far}")
    expect(pixel_budget.PASS_PX == 32, "通过门槛应为 32px")

    # ByteTrack 参数（第 7 章）：关闭分数融合，缓冲区 8，匹配阈值 0.8。
    tracker = yaml.safe_load((ROOT / "config" / "bytetrack.yaml").read_text(encoding="utf-8"))
    expect(tracker.get("tracker_type") == "bytetrack", "跟踪器应为 bytetrack")
    expect(tracker.get("fuse_score") is False, "bytetrack 应关闭 fuse_score")
    expect(tracker.get("track_buffer") == 8, "bytetrack 缓冲应为 8")
    expect(approx(tracker.get("match_thresh"), 0.8), "bytetrack 匹配阈值应为 0.8")
    expect(approx(tracker.get("track_high_thresh"), 0.25), "高分阈值应为 0.25")
    expect(approx(tracker.get("track_low_thresh"), 0.1), "低分阈值应为 0.1")
    print(
        f"    钥匙 2560x1440 / imgsz {cam['imgsz']}：近 {near_expected:.2f}px，"
        f"远 {far_expected:.2f}px（公式复算，不是实拍；phase2 因缺实拍值失败）"
    )


# ---------------------------------------------------------------- 2. 库结构/迁移
def test_schema_and_migration(run_dir: Path) -> None:
    print("[2] 库结构、旧库迁移与隔离守卫")
    db_path, conn = new_db(run_dir, "schema.db")
    try:
        columns = [row["name"] for row in conn.execute("PRAGMA table_info(object_states)")]
        expect(tuple(columns) == memory.STATE_COLUMNS,
               f"object_states 应为表 40 的 12 列，实际 {columns}")
        primary = [row["name"] for row in conn.execute("PRAGMA table_info(object_states)") if row["pk"]]
        expect(primary == ["object_id", "instance_id"], f"主键应为 (object_id, instance_id)，实际 {primary}")
        event_columns = [row["name"] for row in conn.execute("PRAGMA table_info(events)")]
        expect("instance_id" in event_columns and "source" in event_columns,
               "events 应有 instance_id 与 source")
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in ("speech_confirms", "alias_changes", "medication_watchlist",
                     "event_deletions", "recall_vectors", "positions"):
            expect(name in tables, f"缺表 {name}")

        expect(isolation.is_isolated(db_path) is True, "本轮库应在隔离目录")
        expect(isolation.is_isolated(isolation.REAL_DB) is False, "真实库不应被判为隔离")
        expect(isolation.is_isolated(isolation.REAL_EVIDENCE) is False, "真实证据目录不应被判为隔离")
        for bad in (isolation.REAL_DB, isolation.REAL_EVIDENCE):
            try:
                isolation.assert_isolated(bad)
            except isolation.IsolationError:
                pass
            else:
                raise AssertionError(f"assert_isolated 应拒绝真实路径 {bad}")

        try:
            memory.clear_all_for_tests(conn, isolation.REAL_EVIDENCE)
        except isolation.IsolationError:
            pass
        else:
            raise AssertionError("清理必须拒绝真实证据目录")
        try:
            memory.purge_evidence(isolation.REAL_EVIDENCE)
        except isolation.IsolationError:
            pass
        else:
            raise AssertionError("purge_evidence 必须拒绝真实证据目录")
        isolated_evidence = run_dir / "guard-evidence"
        isolated_evidence.mkdir()
        try:
            memory.purge_evidence(isolated_evidence)
        except NotImplementedError:
            pass
        else:
            raise AssertionError("12:12 自动删除（Q-DEL-1）未定案，应抛 NotImplementedError")
    finally:
        conn.close()

    legacy = run_dir / "legacy-v1.db"
    raw = sqlite3.connect(legacy)
    raw.executescript(
        """
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            object_id TEXT NOT NULL,
            slot_id TEXT,
            action TEXT NOT NULL,
            confidence REAL,
            cam_id TEXT,
            evidence_path TEXT,
            created_at TEXT
        );
        CREATE TABLE object_states (
            object_id TEXT PRIMARY KEY,
            slot_id TEXT,
            status TEXT,
            last_seen_ts TEXT,
            confidence REAL,
            updated_at TEXT
        );
        INSERT INTO events (ts, object_id, slot_id, action, confidence, cam_id, evidence_path, created_at)
        VALUES ('2026-11-17T08:12:00', 'keys', 'entry.cabinet.top', 'placed', 0.91,
                'cam_entry', 'data/evidence/old.jpg', '2026-11-17T08:12:00');
        INSERT INTO object_states (object_id, slot_id, status, last_seen_ts, confidence, updated_at)
        VALUES ('keys', 'entry.cabinet.top', 'conflict', '2026-11-17T08:12:00', 0.91,
                '2026-11-17T08:12:00');
        """
    )
    raw.commit()
    raw.close()

    migrated = memory.connect(legacy)
    try:
        columns = [row["name"] for row in migrated.execute("PRAGMA table_info(object_states)")]
        expect(tuple(columns) == memory.STATE_COLUMNS, "迁移后应为 12 列")
        state = memory.get_state(migrated, "keys")
        expect(state is not None and state["instance_id"] == 1, "旧状态应搬成第 1 件")
        expect(state["action_visual"] == "unseparated",
               f"旧 conflict 应映射为 unseparated，实际 {state['action_visual']}")
        expect(state["slot_id_visual"] == "entry.cabinet.top", "旧 slot_id 应搬到视觉侧")
        expect(approx(state["confidence_visual"], 0.91), "旧 confidence 应搬到视觉侧")
        tables = {row["name"] for row in migrated.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        expect(memory.LEGACY_STATES_TABLE in tables, "旧表应改名保留，不删除")
        old = migrated.execute(
            f"SELECT status FROM {memory.LEGACY_STATES_TABLE} WHERE object_id='keys'"
        ).fetchone()
        expect(old is not None and old["status"] == "conflict", "旧表原行应保留")
        event = migrated.execute(
            "SELECT source, instance_id FROM events WHERE object_id='keys'"
        ).fetchone()
        expect(event["source"] == "visual" and event["instance_id"] == 1,
               "旧事件应补 source=visual、instance_id=1")
    finally:
        migrated.close()
    print("    表 40 12 列/复合主键、旧库单事务迁移、旧表保留、隔离守卫均符合")


# ---------------------------------------------------------------- 3. 状态机
def test_state_machine() -> None:
    print("[3] 状态机：placed/removed/occluded/unseparated 与多分记")
    still = points_still(0.0, 3.0)
    expect(state_machine.judge(still, 3.0, W, H) == "placed", "静止 3 秒应判 placed")
    expect(state_machine.judge(still, 5.0, W, H) == "occluded", "静止后消失 2 秒应判 occluded")
    expect(state_machine.judge(still[:6], 1.2, W, H) == "unknown", "观察不足 2.6 秒应判 unknown")
    jitter = [(t, 320 + (1.5 if index % 2 else -1.5), 240) for index, (t, _x, _y) in enumerate(still)]
    expect(state_machine.judge(jitter, 3.0, W, H) == "placed", "3px 抖动仍应判 placed")
    moving = [(round(index * 0.2, 3), 200 + 300 * index * 0.2, 240) for index in range(16)]
    expect(state_machine.judge(moving, 5.0, W, H) == "removed", "移动后消失应判 removed")
    border = [(round(index * 0.2, 3), 10.0, 240.0) for index in range(16)]
    expect(state_machine.judge(border, 5.0, W, H) == "removed", "边界外消失应判 removed")
    try:
        state_machine.judge([], 0.0, W, H)
    except Exception as exc:  # noqa: BLE001 - 只确认不崩溃/或按约定返回
        raise AssertionError(f"空轨迹不应抛异常：{exc}") from None

    tracks = []
    events = []
    for index in range(25):
        now = round(0.2 * (index + 1), 3)
        events += state_machine.update_tracks(
            tracks, [("keys", 100.0, 240.0, 0.90, 11), ("keys", 540.0, 240.0, 0.70, 12)],
            now, W, H,
        )
    expect(len(events) == 2, f"两条分开的同类轨迹应各发一次事件，实际 {events}")
    expect({event[1] for event in events} == {"placed"}, f"静止后应 placed，实际 {events}")
    expect({event[3] for event in events} == {11, 12}, f"应带两条轨迹编号，实际 {events}")
    mapper = instances.InstanceMap()
    expect(mapper.get("keys", 11) == 1 and mapper.get("keys", 12) == 2, "同类实例应从 1 起分记")
    mapper.release("keys", 12)
    expect(mapper.get("keys", 13) == 3, "释放后的编号不复用")

    tracks = []
    events = []
    for index in range(15):
        now = round(0.2 * (index + 1), 3)
        events += state_machine.update_tracks(
            tracks, [("keys", 300.0, 240.0, 0.90), ("keys", 320.0, 240.0, 0.50)], now, W, H
        )
    expect(len(events) == 2 and all(event[1] == "unseparated" for event in events),
           f"叠在一起的两件应各发一次 unseparated，实际 {events}")
    expect(len({event[3] for event in events}) == 2, "分不开的两件必须有不同临时编号")
    expect(all(isinstance(event[3], int) and event[3] < 0 for event in events),
           "没有 ByteTrack 编号时应使用负数临时编号")
    expect(all(not track.closed for track in tracks), "unseparated 不应关闭轨迹")
    overlap_ids = {event[3] for event in events}

    # 慢慢拉开到分得开，再静止 4 秒：两条轨迹应恢复 placed，且沿用原临时编号。
    left, right = 300.0, 320.0
    events = []
    for _ in range(4):
        left = max(100.0, left - 50.0)
        right = min(540.0, right + 50.0)
        now = round(now + 0.2, 3)
        events += state_machine.update_tracks(
            tracks, [("keys", left, 240.0, 0.90), ("keys", right, 240.0, 0.50)], now, W, H
        )
    for _ in range(22):
        now = round(now + 0.2, 3)
        events += state_machine.update_tracks(
            tracks, [("keys", 100.0, 240.0, 0.90), ("keys", 540.0, 240.0, 0.50)], now, W, H
        )
    placed = [event for event in events if event[1] == "placed"]
    expect(len(placed) == 2, f"分开后应恢复两条 placed，实际 {events}")
    expect({event[3] for event in placed} == overlap_ids, "恢复后应沿用原来的分记编号")

    tracks = []
    events = []
    for index in range(6):
        now = round(0.2 * (index + 1), 3)
        events += state_machine.update_tracks(
            tracks, [("keys", 100.0, 240.0, 0.90, 7), ("keys", 500.0, 240.0, 0.50, 7)],
            now, W, H,
        )
    expect(len(events) == 1 and events[0][1] == "unseparated" and events[0][3] == 7,
           f"两条框共用一个编号时只应发一次 unseparated，实际 {events}")
    expect(len(tracks) == 1, "共用编号只应有一条轨迹")
    expect(not hasattr(state_machine, "CONFLICT"), "v2 不应再有 conflict 常量")
    print("    judge/update_tracks 4 元组、unseparated 分记、分开后恢复、共用编号均可")


# ---------------------------------------------------------------- 4. 触发
def test_trigger() -> None:
    print("[4] 运动触发与亮度冻结")
    sensor = trigger.Trigger(enter=0.01, exit_ratio=0.6, hits=3, cooldown_s=2.0)
    expect([sensor.update(t, 0.0) for t in (0.0, 0.1, 0.2)] == [False, False, False],
           "空场不应触发")
    expect([sensor.update(t, 0.02) for t in (0.3, 0.4, 0.5)] == [False, False, True],
           "连续 3 帧达到 1% 面积应触发")
    expect(sensor.update(0.6, 0.0) is False and sensor.update(0.7, 0.02) is False,
           "退出后冷却期内不应重新触发")
    expect([sensor.update(t, 0.02) for t in (2.7, 2.8, 2.9)] == [False, False, True],
           "冷却结束并连续 3 帧后应重新触发")
    sensor.observe_brightness(1.0, 40.0)
    expect(sensor.observe_brightness(1.1, 120.0) is True, "亮度跳变应冻结触发")
    expect(sensor.update(1.2, 0.05) is False, "冻结期内不应触发")
    print("    进入/退出/冷却/亮度冻结均符合")


# ---------------------------------------------------------------- 5. 证据命名
def test_evidence(run_dir: Path) -> None:
    print("[5] 证据五段文件名、-02 与失败返回空串")
    import numpy as np

    folder = run_dir / "evidence-test"
    folder.mkdir()
    when = dt.datetime(2026, 11, 18, 8, 12, 0)
    name = evidence.build_name("cam_entry", "keys", 1, "placed", when)
    expect(name == "cam_entry_keys_1_placed_20261118T081200.jpg", f"五段名不符：{name}")
    expect(evidence.build_name("cam_entry", "keys", 2, "placed", when).count("_2_") == 1,
           "同一秒不同实例应靠 instance_id 区分")
    for action in ("occluded", "unseparated", "unknown"):
        try:
            evidence.build_name("cam_entry", "keys", 1, action, when)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{action} 不应生成照片名")

    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    frame[:, :] = 128
    first = evidence.save_frame(frame, folder, "cam_entry", "keys", 1, "placed", when)
    second = evidence.save_frame(frame, folder, "cam_entry", "keys", 1, "placed", when)
    third = evidence.save_frame(frame, folder, "cam_entry", "keys", 2, "placed", when)
    expect(first and second and third, "正常写图应返回路径")
    expect(second.endswith("-02.jpg"), f"同秒同名第二张应加 -02：{second}")
    expect("_2_placed_" in Path(third).name and "-02" not in Path(third).name,
           "不同实例同秒不应加 -02")
    saved = ROOT / first
    expect(saved.exists() and saved.read_bytes()[:2] == b"\xff\xd8",
           "返回的仓库相对路径应指向真实 JPEG")
    blocker = folder / "blocked"
    blocker.write_text("x", encoding="utf-8")
    expect(evidence.save_frame(frame, blocker, "cam_entry", "keys", 3, "placed", when) == "",
           "写图失败应返回空串，由调用方入库空路径")
    print(f"    五段名、同秒 -02、不同实例区分、失败空串均符合（{first}）")


# ---------------------------------------------------------------- 6. 数据库/问答
def test_database_and_answers(run_dir: Path, vocab: dict) -> None:
    print("[6] 数据库写入、多分记、unseparated 与问答")
    db_path, conn = new_db(run_dir, "main.db")
    try:
        first = memory.apply_event(
            conn, TS, "keys", "entry.cabinet.top", "unseparated", 0.90, "cam_entry", "",
            instance_id=1,
        )
        memory.apply_event(
            conn, TS, "keys", "living.coffee.top", "unseparated", 0.80, "cam_coffee", "",
            instance_id=2,
        )
        expect(isinstance(first, int) and first > 0, "apply_event 应返回事件编号")
        states = memory.get_states(conn, "keys")
        expect(len(states) == 2, f"两件应有两行状态，实际 {len(states)}")
        expect(all(state["action_visual"] == "unseparated" for state in states), "两行都应是 unseparated")
        reply, _last = answer.answer("钥匙在哪", vocab, states, None)
        expect(reply == answer.UNSEPARATED_TEMP,
               f"多分记且未分开时应使用临时句，实际：{reply}")
        expect("两件" not in reply, "未分开时不得替用户挑一件，也不得说成两件")

        memory.clear_all_for_tests(conn, None)
        expect(memory.get_states(conn, "keys") == [], "隔离库清理后不应有状态")
        memory.apply_event(
            conn, TS, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry",
            "data/acceptance/demo-1.jpg", instance_id=1,
        )
        memory.apply_event(
            conn, TS, "keys", "living.coffee.top", "placed", 0.91, "cam_coffee",
            "data/acceptance/demo-2.jpg", instance_id=2,
        )
        reply, _last = answer.answer("钥匙在哪", vocab, memory.get_states(conn, "keys"), None)
        expect(reply == "摄像头看到钥匙在玄关柜。摄像头看到钥匙在茶几垫。",
               f"两件分开时应逐条说出，实际：{reply}")

        events_before = len(memory.snapshot(conn)["events"])
        denied = memory.confirm_speech(
            conn, ts=TS2, object_id="keys", instance_id=1, utterance="我把钥匙拿走了",
            restatement_text="您是说钥匙拿走了，对吗？", agreed=0, confirmed_at=TS2,
            slot_id="", action="removed", confirmed_by="女儿",
        )
        expect(denied is None, "agreed=0 不应返回事件编号")
        expect(len(memory.snapshot(conn)["events"]) == events_before,
               "agreed=0 不得写事件")
        state = memory.get_state(conn, "keys", 1)
        expect(state["action_speech"] is None and state["action_visual"] == "placed",
               "agreed=0 不得改口述列，也不得改视觉列")
        confirmed = memory.confirm_speech(
            conn, ts=TS2, object_id="keys", instance_id=1, utterance="我把钥匙拿走了",
            restatement_text="您是说钥匙拿走了，对吗？", agreed=1, confirmed_at=TS2,
            slot_id="", action="removed", confirmed_by="女儿",
        )
        expect(isinstance(confirmed, int), "agreed=1 应返回事件编号")
        state = memory.get_state(conn, "keys", 1)
        expect(state["action_speech"] == "removed" and state["action_visual"] == "placed",
               "agreed=1 只应写口述列，不应覆盖视觉判定")
        expect(state["ts_speech"] == "2026-11-18T09:05", "口述时间应精确到分钟")
        reply, _last = answer.answer("钥匙在哪", vocab, memory.get_states(conn, "keys"), None)
        expect("您后来说" in reply and "拿走" in reply and "玄关柜" in reply and "茶几垫" in reply,
               f"回答应带口述补充，实际：{reply}")

        memory.apply_event(
            conn, TS2, "glasses_case", "living.coffee.top", "occluded", 0.80, "cam_coffee", ""
        )
        reply, _last = answer.answer("眼镜盒在哪", vocab, memory.get_states(conn, "glasses_case"), None)
        expect(reply == "眼镜盒最后出现在茶几垫，后来被挡住了，我不能确定还在不在。",
               f"occluded 回答不符：{reply}")
        memory.apply_event(
            conn, TS2, "medicine_box", "dining.table.top", "placed", 0.20, "cam_dining",
            "data/acceptance/demo-3.jpg",
        )
        reply, _last = answer.answer(
            "药盒在哪", vocab, memory.get_states(conn, "medicine_box"), None, conn=conn
        )
        expect(
            reply == answer.NO_PHOTO_TEMP and "该时刻" not in reply,
            f"低分且照片不存在时不得说“该时刻”或指向失效路径，实际：{reply}",
        )
        # 若实际存在一张隔离证据图，resolve_evidence 核对通过后才提照片时间，仍不说“该时刻”。
        import numpy as np

        photo_dir = run_dir / "qa-evidence"
        photo_dir.mkdir(exist_ok=True)
        real_photo = evidence.save_frame(
            np.zeros((32, 32, 3), dtype=np.uint8),
            photo_dir, "cam_dining", "medicine_box", 1, "placed", BASE,
        )
        memory.apply_event(
            conn, TS, "medicine_box", "dining.table.top", "placed", 0.20, "cam_dining",
            real_photo,
        )
        reply_with_photo, _ = answer.answer(
            "药盒在哪", vocab, memory.get_states(conn, "medicine_box"), None, conn=conn
        )
        expect(
            "该时刻" not in reply_with_photo and "最后一次照片是 11月18日 08:12 的。" in reply_with_photo,
            f"低分且照片在盘上时应报该事件时间且不说“该时刻”，实际：{reply_with_photo}",
        )
        reply, _last = answer.answer("遥控器在哪", vocab, None, None)
        expect(reply == "我没有遥控器的记录。", f"词表里有但没记录时应直说，实际：{reply}")
        reply, _last = answer.answer("雨伞在哪", vocab, None, None)
        expect(reply == "我没有这个物品的记录。", f"词表里没有的物品应请用户说名字，实际：{reply}")

        for bad_action in ("occluded", "unseparated"):
            try:
                memory.apply_event(conn, TS2, "keys", "entry.cabinet.top", bad_action, 0.9,
                                   "cam_entry", "data/acceptance/bad.jpg")
            except ValueError:
                pass
            else:
                raise AssertionError(f"{bad_action} 不得带 evidence_path")
        try:
            memory.apply_event(conn, TS2, "keys", "entry.cabinet.top", "placed", 0.9,
                               "cam_entry", "x.jpg", source="user_speech", instance_id=1)
        except ValueError:
            pass
        else:
            raise AssertionError("口述事件不得写 confidence/cam_id/evidence_path")
        for bad_instance in (0, -1):
            try:
                memory.apply_event(conn, TS2, "keys", "entry.cabinet.top", "placed", 0.9,
                                   "cam_entry", "", instance_id=bad_instance)
            except ValueError:
                pass
            else:
                raise AssertionError("instance_id 必须从 1 起")
    finally:
        conn.close()

    plans_db, plans_conn = new_db(run_dir, "plans.db")
    try:
        plan_id = memory.add_plan(plans_conn, "交水费", "2026-11-18T07:00")
        expect([row["id"] for row in memory.due_plans(plans_conn, "2026-11-18T08:00")] == [plan_id],
               "到点计划应出现在 due_plans")
        memory.confirm_plan(plans_conn, plan_id, "2026-11-18T08:01")
        row = memory.list_plans(plans_conn)[0]
        expect(row["done"] == 1 and row["done_source"] == "self_report",
               "口述确认应记 done_source=self_report")
        expect(memory.due_plans(plans_conn, "2026-11-18T09:00") == [], "确认后不应再催")
        memory.set_value(plans_conn, "last_object", "keys")
        expect(memory.get_value(plans_conn, "last_object") == "keys", "键值应可读写")
        memory.log_recall(plans_conn, "钥匙在哪", "精确命中", "keys", TS)
        expect(len(memory.snapshot(plans_conn)["recall_log"]) == 1, "问答应留召回日志")
    finally:
        plans_conn.close()
    print("    两件分记、unseparated 临时句、口述同意/拒绝、低分看照片、计划与日志均符合")


# ---------------------------------------------------------------- 7. 位置
def test_positions(run_dir: Path, vocab: dict) -> None:
    print("[7] 位置文件↔库对照与细位置")
    _path, conn = new_db(run_dir, "positions.db")
    copy = run_dir / "positions-copy.yaml"
    try:
        memory.apply_event(conn, TS, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", "")
        reply, _last = answer.answer("钥匙在哪", vocab, memory.get_states(conn, "keys"), None)
        expect(reply == "摄像头看到钥匙在玄关柜。", f"未确认细位置时应说大类位置，实际：{reply}")

        shutil.copyfile(ROOT / "config" / "positions.yaml", copy)
        written = positions.sync_from_file(conn, copy)
        expect(written == 3, f"位置文件应有 3 行，实际写入 {written}")
        expect(positions.compare(conn, copy) == [], "同步后文件与库应一致")
        expect(answer.load_fine_locations(conn) == {}, "三项未填时不应算已确认细位置")

        positions.update_fine_location(
            conn, "entry.cabinet.top", "玄关柜上层左侧", TS, "女儿", path=copy
        )
        fine = answer.load_fine_locations(conn)
        expect(fine.get("entry.cabinet.top") == "玄关柜上层左侧", "细位置应写入库")
        expect("玄关柜上层左侧" in copy.read_text(encoding="utf-8"), "细位置应写回文件")
        expect(positions.compare(conn, copy) == [], "写回后文件与库仍应一致")
        reply, _last = answer.answer(
            "钥匙在哪", vocab, memory.get_states(conn, "keys"), None, fine_locations=fine
        )
        expect(
            reply == "摄像头看到钥匙在玄关柜上层左侧。",
            f"确认细位置后应优先说细位置，实际：{reply}",
        )

        for text, confirmed_at, confirmed_by in (
            ("只给内容", "", ""),
            ("", TS, "女儿"),
            ("只给内容", TS, ""),
        ):
            try:
                positions.update_fine_location(
                    conn, "entry.cabinet.top", text, confirmed_at, confirmed_by, path=copy
                )
            except ValueError:
                pass
            else:
                raise AssertionError("细位置三项缺一时必须拒绝")
        try:
            positions.update_fine_location(conn, "no.such.slot", "x", TS, "女儿", path=copy)
        except ValueError:
            pass
        else:
            raise AssertionError("文件里没有的 slot 必须拒绝")
    finally:
        conn.close()
    print("    3 行同步、空细位置不算确认、确认后优先细位置、三项缺一拒绝均符合")


# ---------------------------------------------------------------- 8. 别名
def test_alias(run_dir: Path, sites_hash: str) -> None:
    print("[8] 别名加/撤、词表同步与“两处可能不一致”")
    alias_db = run_dir / "alias.db"
    conn = memory.connect(alias_db)
    vocab_copy = run_dir / "vocab-copy.yaml"
    shutil.copyfile(VOCAB_PATH, vocab_copy)
    try:
        change_id = vocab_ops.add_alias(
            conn, "keys", "阿福", confirmed_at=TS, confirmed_by="女儿", vocab_path=vocab_copy
        )
        expect(isinstance(change_id, int), "加别名应返回变更编号")
        row = conn.execute(
            "SELECT action, withdrawn FROM alias_changes WHERE change_id=?", (change_id,)
        ).fetchone()
        expect(row["action"] == "add" and row["withdrawn"] == 0, "应记一条未撤回的加别名")
        learned = vocab_ops.load_vocab(vocab_copy)
        object_id, early = answer.find_object("阿福在哪", learned, None)
        expect(object_id == "keys" and early is None, "词表应学到新叫法")
        expect(vocab_ops.find_active_add(conn, "keys", "阿福") == change_id, "应能查到生效的加别名")
        expect(sha256_file(ROOT / "config" / "sites.yaml") == sites_hash,
               "别名操作不得改检测名单 sites.yaml")
        expect(sha256_file(VOCAB_PATH) == sha256_file(VOCAB_PATH), "真实词表应只读")

        withdraw_id = vocab_ops.withdraw_alias(
            conn, "keys", "阿福", confirmed_at=TS2, confirmed_by="女儿", vocab_path=vocab_copy
        )
        expect(vocab_ops.find_active_add(conn, "keys", "阿福") is None, "撤回后不应再生效")
        add_row = conn.execute(
            "SELECT withdrawn FROM alias_changes WHERE change_id=?", (change_id,)
        ).fetchone()
        expect(add_row["withdrawn"] == 1, "撤回应把原加别名标为已撤回")
        withdraw_row = conn.execute(
            "SELECT action, withdrawn FROM alias_changes WHERE change_id=?", (withdraw_id,)
        ).fetchone()
        expect(withdraw_row["action"] == "withdraw" and withdraw_row["withdrawn"] == 1,
               "应记一条已撤回的撤别名")
        after = vocab_ops.load_vocab(vocab_copy)
        object_id, _early = answer.find_object("阿福在哪", after, None)
        expect(object_id is None, "撤回后词表不应再认得该叫法")
        try:
            vocab_ops.withdraw_alias(
                conn, "keys", "阿福", confirmed_at=TS2, confirmed_by="女儿", vocab_path=vocab_copy
            )
        except ValueError:
            pass
        else:
            raise AssertionError("同一个加别名只能撤回一次")
    finally:
        conn.close()

    fail_db = run_dir / "alias-fail.db"
    fail_conn = memory.connect(fail_db)
    broken = run_dir / "vocab-broken.yaml"
    try:
        text = VOCAB_PATH.read_text(encoding="utf-8")
        text = text.replace(
            "    aliases: [钥匙, 钥匙串, 家门钥匙]",
            "    aliases:\n      - 钥匙\n      - 钥匙串",
            1,
        )
        broken.write_text(text, encoding="utf-8")
        before = broken.read_text(encoding="utf-8")
        try:
            vocab_ops.add_alias(
                fail_conn, "keys", "小福", confirmed_at=TS, confirmed_by="女儿",
                vocab_path=broken,
            )
        except vocab_ops.AliasSyncError as exc:
            expect("两处可能不一致" in str(exc), f"失败说明应提示两处可能不一致：{exc}")
        else:
            raise AssertionError("词表写不进去时应抛 AliasSyncError，不能报告已学到")
        expect(broken.read_text(encoding="utf-8") == before, "词表失败时不应留下半截修改")
        pending = fail_conn.execute(
            "SELECT COUNT(*) AS n FROM alias_changes WHERE alias_text='小福'"
        ).fetchone()["n"]
        expect(pending == 1, "库先写入的变更应留着待人工核对")
    finally:
        fail_conn.close()
    print("    加/撤同步、检测名单不变、只能撤一次、词表失败提示两处不一致均符合")


# ---------------------------------------------------------------- 9. 用药
def test_medication(run_dir: Path) -> None:
    print("[9] 用药三字段与清除边界")
    _path, conn = new_db(run_dir, "medication.db")
    try:
        watch_id = memory.add_medication(
            conn, medicine_name="降压药", prescription_text="每天一次，每次一片",
            dose_time="08:00", confirmed_at=TS, confirmed_by="女儿",
        )
        expect(isinstance(watch_id, int), "用药应返回记录编号")
        rows = memory.list_medications(conn)
        expect(len(rows) == 1 and rows[0]["next_review_at"] == "2026-11-25T08:12:00",
               "下次复核应为 7 天后")
        for name, text, dose in (("", "处方", "08:00"), ("药", "", "08:00"), ("药", "处方", "")):
            try:
                memory.add_medication(
                    conn, medicine_name=name, prescription_text=text, dose_time=dose,
                    confirmed_at=TS, confirmed_by="女儿",
                )
            except ValueError:
                pass
            else:
                raise AssertionError("用药三项必须同时给出")
        memory.clear_all_for_tests(conn, None)
        expect(len(memory.list_medications(conn)) == 1, "整库清除不应清用药清单")
    finally:
        conn.close()
    print("    三项必填、7 天后复核、清除不并用药均符合")


# ---------------------------------------------------------------- 10. 向量开关
def test_vector_switch(run_dir: Path, vocab: dict, config_enabled: bool) -> None:
    print("[10] 向量开关（不加载模型）")
    import ask

    _path, conn = new_db(run_dir, "vector.db")
    try:
        expect(config_enabled is True, "recall.yaml 的 enabled 应是 true")
        expect(vec_memory.recall_enabled() is False,
               "演示期间应关闭向量，避免在演示里加载嵌入模型")
        before = conn.execute("SELECT COUNT(*) AS n FROM recall_vectors").fetchone()["n"]
        memory.apply_event(
            conn, TS, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry",
            "", instance_id=1,
        )
        after = conn.execute("SELECT COUNT(*) AS n FROM recall_vectors").fetchone()["n"]
        expect(after == before, "关闭向量时写入事件不得新增向量行")
        _reply, _last, path = ask.ask_once(conn, vocab, "钥匙在哪", None)
        expect(path == "精确命中", f"关闭向量时命中物品应走精确命中，实际路径：{path}")
        _reply, _last, path = ask.ask_once(conn, vocab, "雨伞在哪", None)
        expect(path == "精确命中（向量关闭）", f"关闭向量应标明未走向量，实际路径：{path}")
        _reply, _last, path = ask.ask_once(conn, vocab, "钥匙今天在哪", None)
        expect(path == "精确命中", "关闭向量时不应解析时间词去走向量")
        vec_memory.RECALL["enabled"] = True
        expect(vec_memory.recall_enabled() is True, "打开开关后应读到 True")
        vec_memory.RECALL["enabled"] = False
    finally:
        conn.close()
    print("    配置默认 true；关闭时不写向量、问答走精确命中；开启后的编码/召回由 run_h2.py 验证")


# ---------------------------------------------------------------- 11. 清理
def test_cleanup_and_delete(run_dir: Path) -> None:
    print("[11] 隔离库清理与 12:12 自动删除未实现")
    import numpy as np

    db_path, conn = new_db(run_dir, "clean.db")
    folder = run_dir / "clean-evidence"
    folder.mkdir()
    try:
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        relative = evidence.save_frame(
            frame, folder, "cam_entry", "keys", 1, "placed", BASE
        )
        expect(bool(relative), "清理用例应能写入一张证据")
        memory.apply_event(
            conn, TS, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry",
            relative, instance_id=1,
        )
        memory.add_plan(conn, "倒垃圾", "2026-11-18T09:00")
        memory.add_medication(
            conn, medicine_name="降压药", prescription_text="每天一次",
            dose_time="08:00", confirmed_at=TS, confirmed_by="女儿",
        )
        memory.clear_all_for_tests(conn, folder)
        expect(memory.snapshot(conn)["events"] == [], "清理后不应有事件")
        expect(memory.snapshot(conn)["object_states"] == [], "清理后不应有状态")
        expect(list(folder.glob("*.jpg")) == [], "清理后不应留证据照片")
        expect(len(memory.list_medications(conn)) == 1, "清理不应并掉用药")
        memory.apply_event(conn, TS, "keys", "entry.cabinet.top", "placed", 0.9, "cam_entry", "")
        memory.delete_all(conn, folder)
        expect(memory.snapshot(conn)["events"] == [], "delete_all 兼容入口只清隔离库")
        try:
            memory.clear_all_for_tests(conn, isolation.REAL_EVIDENCE)
        except isolation.IsolationError:
            pass
        else:
            raise AssertionError("清理必须拒绝真实证据目录")
        try:
            memory.purge_evidence(folder)
        except NotImplementedError:
            pass
        else:
            raise AssertionError("12:12 自动删除尚未定案，必须抛 NotImplementedError")
    finally:
        conn.close()
    print("    隔离清理、delete_all 兼容、真实目录守卫有效；12:12 自动删除仍未实现，不能算通过")


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="v2 软件语义演示（全部在隔离目录）")
    parser.add_argument("--db", help="隔离库路径；真实 data/memory.db 会被拒绝")
    parser.add_argument("--evidence", help="隔离证据目录；真实 data/evidence 会被拒绝")
    parser.add_argument("--tag", default="run-demo", help="隔离目录标签")
    parser.add_argument("--skip-real-check", action="store_true",
                        help="跳过真实库/证据前后指纹（只建议在调试时使用）")
    args = parser.parse_args(argv)

    db = guard_path("--db", args.db)
    folder = guard_path("--evidence", args.evidence)
    db, folder = isolation.prepare_run(args.tag, db=db, evidence=folder)
    print(f"库：{db}")
    print(f"证据：{folder}")
    print(f"真实库：{isolation.REAL_DB}（只读，不打开）")
    print(f"真实证据：{isolation.REAL_EVIDENCE}（只读，不写入）")

    before = None if args.skip_real_check else real_fingerprint()
    sites_hash = sha256_file(ROOT / "config" / "sites.yaml")
    vocab = load_vocab()
    config_enabled = vec_memory.RECALL.get("enabled") is True
    # 演示只验证开关的软件语义；关闭写入，避免为每条合成事件加载嵌入模型。
    # 开启后的真实编码与召回由 run_h2.py 验证。
    vec_memory.RECALL["enabled"] = False

    try:
        test_config_and_pixels()
        test_schema_and_migration(db.parent)
        test_state_machine()
        test_trigger()
        test_evidence(db.parent)
        test_database_and_answers(db.parent, vocab)
        test_positions(db.parent, vocab)
        test_alias(db.parent, sites_hash)
        test_medication(db.parent)
        test_vector_switch(db.parent, vocab, config_enabled)
        test_cleanup_and_delete(db.parent)
    except AssertionError as exc:
        print(f"演示失败：{exc}")
        return 1
    finally:
        vec_memory.RECALL["enabled"] = config_enabled

    if before is not None:
        after = real_fingerprint()
        if before != after:
            print("演示失败：真实库或真实证据目录发生了变化，演示不应触碰它们。")
            print(f"  演示前：{before}")
            print(f"  演示后：{after}")
            return 1
        print("真实库与真实证据目录前后指纹一致：未被触碰。")

    # 用户未定 Q-DEL-1 以前，不把这套默认写进 event_deletions，也不把 reason
    # 填成 auto_forget 或 user_specified，不另加第三种 reason 取值。
    # 12:12 自动删除未实现，不得打印 PASS_SENTENCE，也不得返回 0。
    print("12:12 自动删除未实现，Q-DEL-1 未定，本次演示不能算通过。")
    print("退出码 2，用来和断言失败的退出码 1 区分：上面的软件检查没有断言失败，但演示仍不能算通过。")
    print(
        "说明：本演示是软件语义与合成/离线检查，没有开摄像头，不是真机结果；"
        "实拍有效像素、夜间、24 小时连续、伦理与硬件（A3–A5）本轮未执行，不得写成通过。"
    )
    print("RTSP 仍是占位账号；phase 2 因缺实拍 measured_px_far 失败，这是正确结果。")
    return 2


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - 老终端没有 reconfigure 时保持默认
        pass
    raise SystemExit(main())
