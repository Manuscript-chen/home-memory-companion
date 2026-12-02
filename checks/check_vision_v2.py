"""验证 v2 视觉侧软件语义（本文件不打开任何真实摄像头）。

覆盖：
  1) 状态机：同类两框分不开时每条轨迹各发一次 unseparated（4 元组、带 track_id），
     不关闭、不丢件、同一次不重复写；框分开后按 placed 判定；第三个框不被忽略；
     编号相同（无法稳定分成两条）也记 unseparated；没有编号时用负数临时编号。
  2) 实例分记：InstanceMap 按 (cls, track_id) 从 1 起稳定分配，release 后不复用。
  3) 证据：五段文件名、`-02` 后缀、独占写不覆盖、返回仓库相对 POSIX 路径、
     编码/写盘失败返回空串、occluded/unseparated/unknown 拒绝调用。
  4) 记忆库集成：两行 unseparated 不同 instance 且只一次；分开后 placed；
     occluded 不存图；写盘失败事件仍入库、路径为空。
  5) 双码流窗口：尾巴 3.0 秒、首帧起至少 4.0 秒、冷却 2.0 秒。
  6) bytetrack.yaml：fuse_score False、track_buffer 8、阈值 .25/.1/.25、match .8。
  7) run_camera 闸门：占位账号、phase 2 不通过都直接退出，且在打开摄像头之前。
  8) 真实 data/memory.db 与 data/evidence 指纹前后一致（本检查不碰真实数据）。

临时库和证据都建在 data/acceptance/ 下，结束即删除。
退出码：0 全部自检通过；1 有自检失败。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import hashlib
import inspect
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

import cv2
import yaml

ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import check_config  # noqa: E402
import evidence  # noqa: E402
import instances  # noqa: E402
import isolation  # noqa: E402
import memory  # noqa: E402
import run_camera  # noqa: E402
import state_machine  # noqa: E402
import streams  # noqa: E402

RESULTS = []
W, H = 800, 450


def record(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    mark = "通过" if ok else "失败"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""))


def load_yaml(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def fingerprint_real_data():
    """真实库哈希 + 真实证据目录的文件名/大小指纹；只读，不写。"""
    db = isolation.REAL_DB
    digest = None
    if db.exists():
        digest = hashlib.sha256(db.read_bytes()).hexdigest()
    files = []
    evidence_dir = isolation.REAL_EVIDENCE
    if evidence_dir.exists():
        for item in sorted(evidence_dir.rglob("*")):
            if item.is_file():
                stat = item.stat()
                files.append((item.relative_to(evidence_dir).as_posix(), stat.st_size, stat.st_mtime_ns))
    return {"db_sha256": digest, "evidence_files": files}


def feed(tracks, detections, now):
    return state_machine.update_tracks(tracks, detections, now, W, H)


def box(x, y=200.0):
    return x, y


def test_state_machine():
    # 两个同类框中心相距 30 px，远小于 0.20 × 800，分不开。
    tracks = []
    first = feed(tracks, [("keys", 200, 200, 0.9, 11), ("keys", 230, 200, 0.9, 12)], 0.0)
    record(
        "状态机：两框分不开时两条轨迹各发一次 unseparated（4 元组、带 track_id）",
        len(first) == 2
        and sorted(event[3] for event in first) == [11, 12]
        and all(event[1] == "unseparated" for event in first)
        and all(len(event) == 4 for event in first),
        f"{first}",
    )
    record(
        "状态机：分不开时不关闭轨迹、也不丢件",
        len(tracks) == 2 and not any(track.closed for track in tracks),
        f"tracks={[(track.track_id, track.closed) for track in tracks]}",
    )

    repeats = []
    for step in range(1, 6):
        repeats.extend(feed(tracks, [("keys", 200, 200, 0.9, 11), ("keys", 230, 200, 0.9, 12)], step * 0.2))
    record(
        "状态机：同一次分不开不逐帧重复写",
        repeats == [],
        f"后续 5 帧事件 {repeats}",
    )

    # 框分开：两件离得远了（400 px > 0.20 × 800），各自续轨迹、静置后各自 placed。
    separated = []
    for step in range(6, 31):
        separated.extend(feed(tracks, [("keys", 100, 200, 0.9, 11), ("keys", 500, 200, 0.9, 12)], step * 0.2))
    placed = [event for event in separated if event[1] == "placed"]
    record(
        "状态机：分开后各自 placed，编号不变",
        sorted(event[3] for event in placed) == [11, 12]
        and len(placed) == 2
        and not any(event[1] == "unseparated" for event in separated),
        f"{separated}",
    )

    # 三个同类框：1/2 分不开，3 与它们分得开；3 不能被丢掉。
    three = []
    tracks3 = []
    for step in range(0, 14):
        three.extend(
            feed(
                tracks3,
                [
                    ("keys", 200, 200, 0.9, 11),
                    ("keys", 230, 200, 0.9, 12),
                    ("keys", 650, 200, 0.9, 13),
                ],
                step * 0.2,
            )
        )
    record(
        "状态机：三个同类框时分得开的第三件自成一条、不被丢掉",
        len(tracks3) == 3
        and any(event[1] == "placed" and event[3] == 13 for event in three)
        and sum(1 for event in three if event[1] == "unseparated") == 2
        and not any(event[1] == "placed" and event[3] in (11, 12) for event in three),
        f"tracks={len(tracks3)} events={three}",
    )

    # 两条框共用一个编号：编号无法稳定分成两条 → unseparated。
    same_id = []
    tracks_same = []
    same_id = feed(
        tracks_same,
        [("keys", 200, 200, 0.9, 7), ("keys", 600, 200, 0.9, 7)],
        0.0,
    )
    record(
        "状态机：编号相同（无法稳定分成两条）记 unseparated",
        len(same_id) == 1 and same_id[0][1] == "unseparated" and same_id[0][3] == 7,
        f"{same_id}",
    )

    # 没有编号（最近邻备用路径）：用负数临时编号，仍能分出两件。
    no_id = feed([], [("keys", 200, 200, 0.9), ("keys", 230, 200, 0.9)], 0.0)
    record(
        "状态机：没有 track_id 时仍给两件不同临时编号",
        len(no_id) == 2 and len({event[3] for event in no_id}) == 2
        and all(isinstance(event[3], int) and event[3] < 0 for event in no_id),
        f"{no_id}",
    )

    # 编号稳定：同一条轨迹跨帧保持同一个 track_id，placed 只写一次。
    stable = []
    tracks_stable = []
    for step in range(0, 21):
        stable.extend(feed(tracks_stable, [("keys", 300, 220, 0.9, 7)], step * 0.2))
    record(
        "状态机：track_id 跨帧稳定，placed 不重复",
        len(tracks_stable) == 1
        and [event[3] for event in stable] == [7]
        and [event[1] for event in stable] == ["placed"],
        f"{stable}",
    )
    record(
        "状态机：分不开判定与 P 值门槛共用 0.20（两框 30px 分不开、400px 分得开）",
        state_machine.MATCH_DIST == 0.20 and state_machine.find_conflict(
            [("keys", 200, 200, 0.9, 11), ("keys", 230, 200, 0.9, 12)], W, H
        ) and state_machine.find_conflict(
            [("keys", 100, 200, 0.9, 11), ("keys", 500, 200, 0.9, 12)], W, H
        ) == [],
        "MATCH_DIST=0.20",
    )


def test_instances():
    mapping = instances.InstanceMap()
    values = [
        mapping.get("keys", 11),
        mapping.get("keys", 12),
        mapping.get("keys", 11),
        mapping.get("glasses_case", 11),
    ]
    released = mapping.get("keys", 11)
    mapping.release("keys", 11)
    reused = mapping.get("keys", 11)
    fresh = mapping.get("keys", 13)
    record(
        "分记：按 (cls, track_id) 从 1 起稳定分配，release 后不复用",
        values == [1, 2, 1, 1] and released == 1 and reused == 3 and fresh == 4 and len(mapping) == 4,
        f"values={values} reused={reused} fresh={fresh}",
    )


def test_evidence(run_dir):
    evidence_dir = run_dir / "evidence"
    dt = datetime(2026, 11, 29, 2, 56, 0)
    name = evidence.build_name("cam_entry", "keys", 3, "placed", dt)
    record(
        "证据：五段文件名、instance 无前导零",
        name == "cam_entry_keys_3_placed_20261129T025600.jpg",
        name,
    )

    for action in ("occluded", "unseparated", "unknown", "conflict"):
        try:
            evidence.save_frame(np.zeros((H, W, 3), dtype=np.uint8), evidence_dir, "cam_entry", "keys", 1, action, dt)
            raised = False
        except ValueError:
            raised = True
        record(f"证据：{action} 不存图（拒绝调用）", raised)

    before = {item.name for item in evidence_dir.glob("*.jpg")}
    frame1 = np.zeros((H, W, 3), dtype=np.uint8)
    frame2 = np.full((H, W, 3), 128, dtype=np.uint8)
    path1 = evidence.save_frame(frame1, evidence_dir, "cam_entry", "keys", 1, "placed", dt)
    path2 = evidence.save_frame(frame2, evidence_dir, "cam_entry", "keys", 1, "placed", dt)
    after = {item.name for item in evidence_dir.glob("*.jpg")}
    encoded1 = cv2.imencode(".jpg", frame1)[1].tobytes()
    record(
        "证据：同一秒同名从 -02 起后缀，且不覆盖已有文件",
        path1.endswith("cam_entry_keys_1_placed_20261129T025600.jpg")
        and path2.endswith("cam_entry_keys_1_placed_20261129T025600-02.jpg")
        and (ROOT / path1).read_bytes() == encoded1
        and len(after - before) == 2,
        f"{path1} / {path2}",
    )
    record(
        "证据：返回仓库相对 POSIX 路径",
        not Path(path1).is_absolute()
        and "\\" not in path1
        and path1.startswith("data/acceptance/")
        and (ROOT / path1).exists(),
        path1,
    )

    blocked = run_dir / "blocked.jpg"
    blocked.write_bytes(b"not a directory")
    failed = evidence.save_frame(frame1, blocked, "cam_entry", "keys", 1, "placed", dt)
    encoded_failed = evidence.save_frame(None, evidence_dir, "cam_entry", "keys", 1, "placed", dt)
    record(
        "证据：写盘/编码失败返回空串，不抛异常",
        failed == "" and encoded_failed == "",
        f"write={failed!r} encode={encoded_failed!r}",
    )


def test_memory_integration(db, evidence_dir):
    conn = memory.connect(db)
    tracks = []
    mapping = instances.InstanceMap()
    ts = "2026-11-29T02:56:00"
    slots = {"keys": "slot_left", "glasses_case": "slot_glass"}
    try:
        # 两件分不开：两行 unseparated，不同 instance，且只写一次。
        for step in range(0, 6):
            for object_id, action, score, track_id in feed(
                tracks, [("keys", 200, 200, 0.9, 11), ("keys", 230, 200, 0.9, 12)], step * 0.2
            ):
                instance_id = mapping.get(object_id, track_id)
                memory.apply_event(
                    conn, ts, object_id, slots[object_id], action, score, "cam_entry", "",
                    source="visual", instance_id=instance_id,
                )
        states = memory.get_states(conn, "keys")
        unseparated_events = conn.execute(
            "SELECT * FROM events WHERE action = 'unseparated' ORDER BY id"
        ).fetchall()
        record(
            "集成：两件分不开写两行 unseparated、不同 instance，且只一次",
            len(states) == 2
            and [row["instance_id"] for row in states] == [1, 2]
            and all(row["action_visual"] == "unseparated" for row in states)
            and all(not row["evidence_path"] for row in states)
            and len(unseparated_events) == 2
            and [row["instance_id"] for row in unseparated_events] == [1, 2],
            f"states={[(row['instance_id'], row['action_visual']) for row in states]}",
        )

        # 分开、静置：两件各自 placed，各自一张照片，文件名带各自的 instance_id。
        placed_paths = []
        for step in range(6, 31):
            for object_id, action, score, track_id in feed(
                tracks, [("keys", 100, 200, 0.9, 11), ("keys", 500, 200, 0.9, 12)], step * 0.2
            ):
                instance_id = mapping.get(object_id, track_id)
                path = ""
                if action in evidence.PHOTO_ACTIONS:
                    path = evidence.save_frame(
                        np.zeros((H, W, 3), dtype=np.uint8), evidence_dir, "cam_entry",
                        object_id, instance_id, action, datetime(2026, 11, 29, 2, 56, 0),
                    )
                    placed_paths.append((instance_id, path))
                memory.apply_event(
                    conn, ts, object_id, slots[object_id], action, score, "cam_entry", path,
                    source="visual", instance_id=instance_id,
                )
        placed_states = memory.get_states(conn, "keys")
        record(
            "集成：分开后各自 placed，证据路径按 instance 分开",
            all(row["action_visual"] == "placed" for row in placed_states)
            and all(row["evidence_path"] for row in placed_states)
            and len({row["evidence_path"] for row in placed_states}) == 2
            and all((ROOT / row["evidence_path"]).exists() for row in placed_states),
            f"{[(row['instance_id'], row['evidence_path']) for row in placed_states]}",
        )

        # 两行 placed 事件、两行 unseparated 事件，没有 conflict。
        counts = dict(
            conn.execute("SELECT action, COUNT(*) FROM events GROUP BY action").fetchall()
        )
        record(
            "集成：事件里没有 conflict，只有 unseparated 与 placed",
            counts.get("unseparated") == 2 and counts.get("placed") == 2 and "conflict" not in counts,
            f"{counts}",
        )

        # occluded 不存图；传路径被拒。
        occluded_id = mapping.get("glasses_case", 5)
        memory.apply_event(
            conn, ts, "glasses_case", slots["glasses_case"], "occluded", 0.8, "cam_entry", "",
            source="visual", instance_id=occluded_id,
        )
        occluded_state = memory.get_state(conn, "glasses_case", occluded_id)
        rejected = False
        try:
            memory.apply_event(
                conn, ts, "glasses_case", slots["glasses_case"], "occluded", 0.8, "cam_entry",
                "data/evidence/x.jpg", source="visual", instance_id=occluded_id,
            )
        except ValueError:
            rejected = True
        record(
            "集成：occluded 不存图，状态证据路径为空且拒绝带路径",
            occluded_state is not None
            and occluded_state["action_visual"] == "occluded"
            and not occluded_state["evidence_path"]
            and rejected,
            f"{occluded_state and occluded_state['action_visual']} {occluded_state and occluded_state['evidence_path']!r}",
        )

        # 写盘失败：事件仍入库，路径留空。
        before_files = len(list(evidence_dir.glob("*.jpg")))
        memory.apply_event(
            conn, ts, "keys", slots["keys"], "placed", 0.9, "cam_entry", "",
            source="visual", instance_id=9,
        )
        row = conn.execute(
            "SELECT * FROM events WHERE object_id='keys' AND instance_id=9 ORDER BY id DESC"
        ).fetchone()
        after_files = len(list(evidence_dir.glob("*.jpg")))
        record(
            "集成：写盘失败（空路径）事件仍入库、证据路径为空",
            row is not None and row["evidence_path"] == "" and before_files == after_files,
            f"event={row['id']} path={row['evidence_path']!r}",
        )
    finally:
        conn.close()


def test_remember(run_dir):
    """remember 用 started（now 参数）对齐时间戳，并把 instance_id 传进库。"""
    evidence_dir = run_dir / "remember-evidence"
    calls = []
    original = run_camera.apply_event

    def fake_apply(*args, **kwargs):
        calls.append((args, kwargs))
        return 42

    run_camera.apply_event = fake_apply
    try:
        mapping = instances.InstanceMap()
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        events = [("keys", "unseparated", 0.8, 11), ("keys", "placed", 0.9, 12)]
        run_camera.remember(
            object(), evidence_dir, "cam_entry", "slot_entry", frame, events, 0.0, mapping
        )
    finally:
        run_camera.apply_event = original

    files = sorted(item.name for item in evidence_dir.glob("*.jpg"))
    first_args, first_kwargs = calls[0]
    second_args, second_kwargs = calls[1]
    record(
        "run_camera：事件时间用 started、分记传入 instance_id、unseparated 不写图",
        len(calls) == 2
        and first_args[1] == "1970-01-01T08:00:00"
        and second_args[1] == "1970-01-01T08:00:00"
        and first_args[7] == ""
        and first_kwargs.get("instance_id") == 1
        and second_args[7].endswith("cam_entry_keys_2_placed_19700101T080000.jpg")
        and second_kwargs.get("instance_id") == 2
        and files == ["cam_entry_keys_2_placed_19700101T080000.jpg"],
        f"ts={first_args[1]} files={files}",
    )


def test_streams():
    record(
        "双码流：常量 尾巴 3.0 / 最短 4.0 / 冷却 2.0",
        (streams.TAIL_S, streams.MIN_WINDOW_S, streams.COOLDOWN_S) == (3.0, 4.0, 2.0)
        and streams.TAIL_S > state_machine.LOST_S
        and streams.COOLDOWN_S < streams.TAIL_S,
        f"{streams.TAIL_S}/{streams.MIN_WINDOW_S}/{streams.COOLDOWN_S}",
    )
    window = streams.MainWindow()
    first = window.step(0.0, True)
    window.note_first_main(0.8)
    # 0.9 触发变假：尾巴到 3.9，first_main+4.0=4.8，窗口在 4.9 关掉。
    still_open = window.step(0.9, False)
    kept_to_end = window.step(4.8, False)
    closed = window.step(4.9, False)
    record(
        "双码流：窗口从第一帧成功读到主码流的时刻起至少 4.0 秒才关",
        first == (True, True)
        and still_open == (True, False)
        and kept_to_end == (True, False)
        and closed == (False, False)
        and window.closed_at == 4.9,
        f"{first} {still_open} {kept_to_end} {closed} closed_at={window.closed_at}",
    )
    blocked = window.step(6.8, True)
    reopened = window.step(6.9, True)
    record(
        "双码流：关在 4.9 时，6.8 仍在冷却内，6.9 可以重开",
        blocked == (False, False) and reopened == (True, True),
        f"{blocked} {reopened}",
    )

    tail = streams.MainWindow()
    tail.step(0.0, True)
    tail.note_first_main(0.0)
    tail.step(1.0, True)
    tail.step(2.0, False)  # 触发刚变假：tail_until = 5.0，first_main+4.0=4.0，取较大的 5.0
    kept = tail.step(4.9, False)
    closed_tail = tail.step(5.1, False)
    record(
        "双码流：尾巴 3.0 秒从触发变假后开始算，并与 first_main+4.0 取较大值",
        kept == (True, False) and closed_tail == (False, False),
        f"{kept} {closed_tail}",
    )

    no_main = streams.MainWindow()
    no_main.step(0.0, True)
    held = no_main.step(20.0, True)
    record(
        "双码流：触发仍为真时，即使还没有 first_main 也继续读，不提前关窗",
        held == (True, False) and no_main.first_main is None and no_main.open is True,
        f"{held} first_main={no_main.first_main}",
    )
    # 触发变假且从未 note_first_main：只按尾巴 e+3.0 关，不会一直开着。
    never = streams.MainWindow()
    never.step(1.0, True)
    never.step(2.0, False)  # tail_until = 5.0
    kept_tail = never.step(5.0, False)
    closed_only_tail = never.step(5.1, False)
    record(
        "双码流：触发已关且从未读到主码流时，窗口在尾巴 e+3.0 关掉，不会一直开着",
        kept_tail == (True, False)
        and closed_only_tail == (False, False)
        and never.first_main is None,
        f"{kept_tail} {closed_only_tail} first_main={never.first_main}",
    )


def test_tracker_config():
    cfg = load_yaml(ROOT / "config" / "bytetrack.yaml")
    sites = load_yaml(ROOT / "config" / "sites.yaml")
    fps = sites["cameras"][0]["fps"]
    record(
        "跟踪：bytetrack.yaml 关 fuse_score、track_buffer=round(1.5×fps)、阈值与 match",
        cfg["fuse_score"] is False
        and cfg["track_buffer"] == round(1.5 * fps)
        and cfg["track_high_thresh"] == 0.25
        and cfg["track_low_thresh"] == 0.1
        and cfg["new_track_thresh"] == 0.25
        and cfg["match_thresh"] == 0.8,
        f"{cfg}（这一路 {fps} fps）",
    )


def test_run_camera_gates():
    record(
        "时间：事件时间取 Asia/Shanghai 墙上时钟、到秒",
        run_camera.wall_clock(0).utcoffset() == timedelta(hours=8)
        and run_camera.event_ts(0) == "1970-01-01T08:00:00",
        f"tz={run_camera.TIMEZONE} ts={run_camera.event_ts(0)}",
    )
    record(
        "run_camera 骨架：只对 placed/removed 存图、没有 purge_evidence、有 --single-stream",
        "save_frame" in inspect.getsource(run_camera)
        and "purge_evidence" not in inspect.getsource(run_camera)
        and "--single-stream" in inspect.getsource(run_camera)
        and "instances" in inspect.signature(run_camera.remember).parameters,
        "源码静态检查",
    )

    video_calls = []

    class NoCamera:
        def __init__(self, *args, **kwargs):
            video_calls.append((args, kwargs))
            raise AssertionError("闸门没拦住，竟然要打开摄像头")

    old_capture = cv2.VideoCapture
    old_load = run_camera.load
    old_errors = run_camera.errors_in_config
    old_argv = sys.argv
    cv2.VideoCapture = NoCamera
    try:
        # 占位账号：不打开摄像头。
        fake_cam = {
            "id": "cam_entry", "slot_id": "slot_entry", "fps": 5, "imgsz": 640,
            "objects": ["keys"],
            "rtsp_sub": "rtsp://USER:PASS@192.168.1.21:554/stream2",
            "rtsp_main": "rtsp://USER:PASS@192.168.1.21:554/stream1",
        }
        fake_sites = {"cameras": [fake_cam]}
        fake_vocab = {"objects": [{"id": "keys", "prompt": "keys"}]}
        fake_tracker = {"track_buffer": 8}

        def fake_load(name):
            return {
                "sites.yaml": fake_sites,
                "vocab.yaml": fake_vocab,
                "bytetrack.yaml": fake_tracker,
            }[name]

        run_camera.load = fake_load
        run_camera.errors_in_config = lambda *args, **kwargs: []
        sys.argv = ["run_camera.py", "cam_entry"]
        placeholder_exit = None
        try:
            run_camera.main()
        except SystemExit as exc:
            placeholder_exit = exc
        record(
            "run_camera：占位账号直接退出，不打开摄像头",
            placeholder_exit is not None
            and "占位账号" in str(placeholder_exit)
            and video_calls == [],
            f"{placeholder_exit} video_calls={len(video_calls)}",
        )

        # phase 2 不通过：在打开摄像头之前退出。
        fake_cam["rtsp_sub"] = "rtsp://admin:real@192.168.1.21:554/stream2"
        fake_cam["rtsp_main"] = "rtsp://admin:real@192.168.1.21:554/stream1"
        gate_calls = []

        def failing_phase2(*args, **kwargs):
            gate_calls.append((args, kwargs))
            return ["MEASURED_MISSING cam_entry/keys：缺实拍有效像素"]

        run_camera.errors_in_config = failing_phase2
        phase2_exit = None
        try:
            run_camera.main()
        except SystemExit as exc:
            phase2_exit = exc
        record(
            "run_camera：phase 2 不通过直接退出，不打开摄像头",
            phase2_exit is not None
            and "phase 2" in str(phase2_exit)
            and len(gate_calls) == 1
            and gate_calls[0][1].get("phase") == 2
            and video_calls == [],
            f"{phase2_exit} gate={gate_calls} video_calls={len(video_calls)}",
        )
    finally:
        cv2.VideoCapture = old_capture
        run_camera.load = old_load
        run_camera.errors_in_config = old_errors
        sys.argv = old_argv

    # 真实配置跑一次 CLI：占位账号/phase 2 任一拦住就退出，不打开摄像头。
    # 配置将来补成“可上真机”后不再启动子进程，避免验收脚本自己把摄像头打开。
    with (ROOT / "config" / "sites.yaml").open(encoding="utf-8") as handle:
        real_sites = yaml.safe_load(handle)
    real_placeholder = any(
        check_config.PLACEHOLDER in str(cam.get(field) or "")
        for cam in real_sites.get("cameras", [])
        for field in ("rtsp_sub", "rtsp_main")
    )
    real_phase2 = check_config.errors_in_config(ROOT, phase=2)
    if real_placeholder or real_phase2:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        completed = subprocess.run(
            [sys.executable, str(ROOT / "demo" / "run_camera.py"), "cam_entry"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
        )
        output = (completed.stdout or "") + (completed.stderr or "")
        record(
            "run_camera：真实配置下开摄像头之前退出（占位账号或 phase 2）",
            completed.returncode != 0
            and ("占位账号" in output or "phase 2" in output or "有效像素" in output)
            and "主码流窗口开始" not in output,
            f"exit={completed.returncode} out={output.strip().splitlines()[-1] if output.strip() else ''}",
        )
    else:
        record(
            "run_camera：真实配置下开摄像头之前退出（占位账号或 phase 2）",
            True,
            "配置已具真机条件，跳过子进程，避免验收脚本打开真实摄像头",
        )


def main():
    before = fingerprint_real_data()
    run_dir = None
    try:
        print("视觉 v2 自检：不打开真实摄像头，不写真实记忆库与证据目录。")
        test_state_machine()
        test_instances()
        db, evidence_dir = isolation.prepare_run("vision-check")
        run_dir = db.parent
        test_evidence(run_dir)
        test_remember(run_dir)
        test_streams()
        test_tracker_config()
        test_run_camera_gates()
        # 记忆库集成单独用一个隔离库，避免和证据测试互相影响。
        integration_db, integration_evidence = isolation.prepare_run("vision-memory")
        try:
            test_memory_integration(integration_db, integration_evidence)
        finally:
            shutil.rmtree(integration_db.parent, ignore_errors=True)
    finally:
        if run_dir is not None:
            shutil.rmtree(run_dir, ignore_errors=True)
        after = fingerprint_real_data()
        record(
            "隔离：真实 data/memory.db 与 data/evidence 指纹前后一致",
            before == after,
            "真实库与真实证据未被触碰",
        )

    failed = [item for item in RESULTS if not item["ok"]]
    print()
    print(f"自检结果：{len(RESULTS) - len(failed)}/{len(RESULTS)} 通过")
    if failed:
        for item in failed:
            print(f"  失败：{item['name']} — {item['detail']}")
        return 1
    print("本轮只验证软件语义与仿真断言；真机、夜间、实拍有效像素未验证。")
    return 0


if __name__ == "__main__":
    sys.exit(main())