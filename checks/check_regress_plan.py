"""计划书第 14 章回归检查表（表 19 / 表 20 软件项）全量隔离自检。

覆盖本轮补齐的全部锁定软件能力（均在隔离库/隔离目录运行，绝不触碰真实
data/memory.db、data/evidence/、config/vocab.yaml、config/sites.yaml）：

1. L-22-sim          ：移动段 0.30 分拿走（fuse_score=False）保持单一编号并记为 removed；
2. L-23-sim          ：10 fps 竖直移动钥匙（>=0.25）保持单一编号；
3. L-23-fallback-sim ：编号断开且同类速度 >=0.15 时触发类别级兜底输出 removed；编号连续时不触发；
4. L-24-sim          ：约 0.5 s 手停留 + MainWindow 最短 4.0 s 产生一次 placed；
5. L-25-sim          ：同类三个框两两比较，1/2 重叠记 unseparated，3 分得开独立 placed；
6. L-27              ：resolve_evidence 核对照片存在与事件回退；缺图/删图绝不说“该时刻”或失效路径；
7. four-class-dialog ：第 10 章四类入口（问位置只读 / 陈述复述确认 / 叫法学习与撤回 / 用药追问）；
8. event-deletions   ：指定删除（user_specified，命中当前状态须二次确认）与隔离库自动遗忘（auto_forget）；
9. G-08              ：清除后推进 clear_epoch，清掉照片与临时音频，旧批事件写回被 StaleBatchError 拒绝；
10. isolation-guard  ：当 TEMP 退回仓库根时，仍拒绝 ROOT/foo.db，仅放行 data/acceptance/ 与 tmp*；
11. run_camera-fixes ：model.track 使用 track_low_conf（不传 conf=0.25 杀掉二阶段）、支持 --main-always、
                       H2 开关为关时不预载嵌入模型；
12. privacy-audit    ：demo/privacy_audit.py 可检出隔离目录中的合成 .mp4 且干净目录通过；
13. time-yoloe-gate  ：experiments/time_yoloe_imgsz.py 在 CPU torch/缺 mobileclip 时如实阻塞退出 2；
14. real-data-clean  ：真实 data/memory.db、data/evidence/、config/vocab.yaml、config/sites.yaml 指纹不变。

口径：本脚本仅构成 A1/A2 软件与仿真回归证据，不代替 A3–A5 真机/真人/伦理验收。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import copy
import hashlib
import inspect
import json
import shutil
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

HERE = Path(__file__).resolve().parent
ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import answer
import ask
import associate
import dialog
import evidence
import isolation
import memory
import run_camera
import state_machine
import streams
import vec_memory
from demo import privacy_audit

TS1 = "2026-11-29T08:00:00"
TS2 = "2026-11-29T09:00:00"
TS3 = "2026-11-29T10:00:00"
TS_OLD = "2026-01-01T08:00:00"
BASE_DT = datetime(2026, 11, 29, 8, 0, 0)

VOCAB_PATH = ROOT / "config" / "vocab.yaml"
SITES_PATH = ROOT / "config" / "sites.yaml"
BYTETRACK_PATH = ROOT / "config" / "bytetrack.yaml"

with VOCAB_PATH.open(encoding="utf-8") as _f:
    BASE_VOCAB = yaml.safe_load(_f)

CASES = []
_META = {}


def case(fn):
    CASES.append(fn)
    return fn


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fingerprint():
    db = _sha256(isolation.REAL_DB) if isolation.REAL_DB.exists() else None
    ev = []
    if isolation.REAL_EVIDENCE.exists():
        for p in sorted(isolation.REAL_EVIDENCE.iterdir()):
            if p.is_file():
                ev.append((p.name, p.stat().st_size, _sha256(p)))
    return db, ev, _sha256(VOCAB_PATH), _sha256(SITES_PATH)


@case
def case_L22_moving_030_removal_single_id():
    """L-22-sim：移动过程中分数为 0.30 的拿走（fuse_score=False）记为同一编号的 removed。"""
    settings = associate.load_settings(BYTETRACK_PATH)
    assert settings["fuse_score"] is False, settings
    tracker = associate.SimByteTrack(settings)
    tracks = []
    w, h = 640, 360
    all_events = []

    # 静止放稳 3.2 秒（5 fps，16 帧）
    t = 0.0
    for _ in range(16):
        alive = tracker.update([("keys", 320.0, 180.0, 60.0, 40.0, 0.85)])
        dets = [(cls, cx, cy, score, tid) for tid, cls, cx, cy, score in alive]
        all_events.extend(state_machine.update_tracks(tracks, dets, t, w, h))
        t += 0.2

    placed = [e for e in all_events if e[1] == "placed"]
    assert len(placed) == 1, f"应恰好 1 次 placed，实际：{all_events}"
    placed_tid = placed[0][3]

    # 以中等分数 0.30 快速移出画面（每帧移动 28 px = 140 px/s ≈ 0.219 W/s >= MOVING 0.15，框宽 60 仍有 IoU > 0.3）
    cx = 320.0
    for _ in range(11):
        cx += 28.0
        alive = tracker.update([("keys", cx, 180.0, 60.0, 40.0, 0.30)])
        dets = [(cls, x, y, sc, tid) for tid, cls, x, y, sc in alive]
        assert len(dets) == 1 and dets[0][4] == placed_tid, f"0.30 分移动中不应断号：{dets}"
        all_events.extend(state_machine.update_tracks(tracks, dets, t, w, h))
        t += 0.2

    # 离场后补空帧超过 LOST_S
    for _ in range(10):
        tracker.update([])
        all_events.extend(state_machine.update_tracks(tracks, [], t, w, h))
        t += 0.2

    removed = [e for e in all_events if e[1] == "removed"]
    occluded = [e for e in all_events if e[1] == "occluded"]
    assert len(removed) == 1 and removed[0][3] == placed_tid, f"应为同编号 removed：{all_events}"
    assert not occluded, f"不得误判为 occluded：{all_events}"
    assert len([e for e in all_events if e[1] == "placed"]) == 1, f"不得写成两次 placed：{all_events}"


@case
def case_L23_10fps_vertical_keys_single_id():
    """L-23-sim：10 fps 下竖直移动钥匙（分数 >= 0.25）保持同一编号。"""
    settings = associate.load_settings(BYTETRACK_PATH)
    settings["track_buffer"] = round(1.5 * 10)  # 10 fps -> 15
    tracker = associate.SimByteTrack(settings)
    cy = 80.0
    tids = set()
    for _ in range(20):
        alive = tracker.update([("keys", 320.0, cy, 48.0, 64.0, 0.28)])
        assert len(alive) == 1, alive
        tids.add(alive[0][0])
        cy += 12.0  # 120 px/s，10 fps 下每帧 12 px，与 64 px 框高重叠充分
    assert len(tids) == 1, f"10 fps 竖直移动应保持单一编号，实际：{tids}"


@case
def case_L23_fallback_broken_id_vs_continuous():
    """L-23-fallback-sim：编号断开且同类速度 >= 0.15 时记为 removed；编号连续时不触发。"""
    w, h = 640, 360

    # 1) 编号断开 + 同类高速移动（>= 0.15 W/s）→ 原轨迹记 removed，而不是 occluded
    tracks = []
    events = []
    t = 0.0
    for _ in range(16):
        events.extend(
            state_machine.update_tracks(
                tracks, [("keys", 320.0, 180.0, 0.90, 1)], t, w, h, category_fallback=True
            )
        )
        t += 0.2
    assert any(e[1] == "placed" and e[3] == 1 for e in events), events

    # 编号 1 突然断开，换号为编号 2 且以 0.25 W/s（每 0.2s 移 32px）移动
    cx = 330.0
    for _ in range(10):
        cx += 32.0
        events.extend(
            state_machine.update_tracks(
                tracks, [("keys", cx, 180.0, 0.60, 2)], t, w, h, category_fallback=True
            )
        )
        t += 0.2
    removed = [e for e in events if e[1] == "removed" and e[3] == 1]
    occluded = [e for e in events if e[1] == "occluded" and e[3] == 1]
    assert len(removed) == 1 and not occluded, f"断号高速移动应触发兜底输出 removed：{events}"

    # 2) 编号连续时，即使旁边有另一条高速移动轨迹，也不得对连续轨迹触发兜底
    tracks2 = []
    events2 = []
    t = 0.0
    for _ in range(16):
        events2.extend(
            state_machine.update_tracks(
                tracks2, [("keys", 160.0, 180.0, 0.90, 10)], t, w, h, category_fallback=True
            )
        )
        t += 0.2
    cx2 = 420.0
    for _ in range(6):
        cx2 += 32.0
        events2.extend(
            state_machine.update_tracks(
                tracks2,
                [("keys", 160.0, 180.0, 0.90, 10), ("keys", cx2, 180.0, 0.70, 20)],
                t, w, h, category_fallback=True,
            )
        )
        t += 0.2
    assert not any(e[1] == "removed" and e[3] == 10 for e in events2), (
        f"编号连续时兜底绝不得触发：{events2}"
    )


@case
def case_L24_short_hand_dwell_produces_placed():
    """L-24-sim：约 0.5 s 手停留后停止运动，靠主窗口最短 4.0 s（自 first_main 起）仍能等到一次 placed。"""
    window = streams.MainWindow()
    tracks = []
    w, h = 640, 360
    events = []
    t = 0.0
    main_open_start = None
    main_close_at = None

    # 0.0–0.6s 触发为真（约 0.5s 手停留）；0.2s 读到首帧主码流；之后触发变假，物体静置在台面
    for step in range(30):  # 0.0 到 5.8s，每步 0.2s
        trigger_on = t <= 0.6 + 1e-9
        read_main, _ = window.step(t, trigger_on)
        if read_main:
            if t >= 0.2 - 1e-9:
                window.note_first_main(t)
                if main_open_start is None:
                    main_open_start = t
                events.extend(
                    state_machine.update_tracks(tracks, [("keys", 320.0, 180.0, 0.91, 1)], t, w, h)
                )
        elif main_open_start is not None and main_close_at is None:
            main_close_at = t
        t = round(t + 0.2, 4)

    assert main_open_start == 0.2 and main_close_at is not None
    assert main_close_at - main_open_start >= 4.0 - 1e-9, (main_open_start, main_close_at)
    assert [e[1] for e in events] == ["placed"], f"0.5s 手停留 + 4.0s 窗口应等到一次 placed：{events}"


@case
def case_L25_three_same_class_boxes():
    """L-25-sim：三个同类框两两比较，1/2 重叠记 unseparated，3 超距独立 placed。"""
    w, h = 640, 360
    tracks = []
    events = []
    t = 0.0
    for _ in range(16):
        dets = [
            ("keys", 140.0, 180.0, 0.90, 1),
            ("keys", 165.0, 180.0, 0.88, 2),  # 与 1 距离 25 <= 128 (0.20*640) -> 分不开
            ("keys", 480.0, 180.0, 0.92, 3),  # 与 1/2 距离 > 315 > 128 -> 分得开
        ]
        events.extend(state_machine.update_tracks(tracks, dets, t, w, h))
        t += 0.2
    unsep_ids = sorted(e[3] for e in events if e[1] == "unseparated")
    placed_ids = sorted(e[3] for e in events if e[1] == "placed")
    assert unsep_ids == [1, 2], f"1/2 应各发一次 unseparated：{events}"
    assert placed_ids == [3], f"3 应独立 placed：{events}"


@case
def case_L27_resolve_evidence_and_no_stale_photo():
    """L-27：resolve_evidence 查盘、回退更早仍在的放下照片、删图后不说“该时刻”也不出失效路径。"""
    db_path, ev_dir = isolation.prepare_run("regress-l27")
    conn = memory.connect(db_path)
    try:
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        p1 = evidence.save_frame(frame, ev_dir, "cam_entry", "keys", 1, "placed", datetime(2026, 11, 29, 8, 10, 0))
        p2 = evidence.save_frame(frame, ev_dir, "cam_entry", "keys", 1, "placed", datetime(2026, 11, 29, 9, 20, 0))
        assert p1 and p2

        memory.apply_event(conn, "2026-11-29T08:10:00", "keys", "entry.cabinet.top", "placed", 0.90, "cam_entry", p1)
        memory.apply_event(conn, "2026-11-29T09:20:00", "keys", "entry.cabinet.top", "placed", 0.30, "cam_entry", p2)

        # 1) 当前照片存在：返回当前路径和 09:20 事件时间，句中不含“该时刻”
        st = memory.get_state(conn, "keys", 1)
        res1 = answer.resolve_evidence("keys", st, conn=conn)
        assert res1.path == p2 and res1.event_ts == "2026-11-29T09:20:00" and not res1.used_fallback, res1
        reply1, _, _ = ask.ask_once(conn, BASE_VOCAB, "钥匙在哪", None)
        assert "该时刻" not in reply1 and "11月29日 09:20" in reply1, reply1

        # 2) 删除当前照片 p2，保留更早的 p1：应回退到 p1，时间用 p1 自己的 08:10（绝不沿用 09:20！）
        (ROOT / p2).unlink()
        res2 = answer.resolve_evidence("keys", st, conn=conn)
        assert res2.path == p1 and res2.event_ts == "2026-11-29T08:10:00" and res2.used_fallback, res2
        reply2, _, _ = ask.ask_once(conn, BASE_VOCAB, "钥匙在哪", None)
        assert "该时刻" not in reply2 and "11月29日 08:10" in reply2 and "09:20" not in reply2, reply2

        # 3) 被挡住时仅当找到仍在的照片才补“最后一次照片是 ... 的”
        memory.apply_event(conn, "2026-11-29T10:05:00", "keys", "entry.cabinet.top", "occluded", 0.85, "cam_entry", "")
        reply_occ_with_photo, _, _ = ask.ask_once(conn, BASE_VOCAB, "钥匙在哪", None)
        assert "后来被挡住了" in reply_occ_with_photo and "最后一次照片是 11月29日 08:10 的。" in reply_occ_with_photo, reply_occ_with_photo

        # 4) 把 p1 也删掉：两步都找不到 -> 不说“该时刻”、不提失效路径、不附旧时间
        (ROOT / p1).unlink()
        res3 = answer.resolve_evidence("keys", memory.get_state(conn, "keys", 1), conn=conn)
        assert res3.path is None and res3.event_ts is None, res3
        reply_occ_no_photo, _, _ = ask.ask_once(conn, BASE_VOCAB, "钥匙在哪", None)
        assert reply_occ_no_photo == "钥匙最后出现在玄关柜，后来被挡住了，我不能确定还在不在。", reply_occ_no_photo
        assert "该时刻" not in reply_occ_no_photo and ".jpg" not in reply_occ_no_photo

        # 低分且完全无照片 -> 临时中性句，无“该时刻”
        memory.apply_event(conn, "2026-11-29T10:30:00", "medicine_box", "dining.table.top", "placed", 0.25, "cam_dining", "")
        reply_low, _, _ = ask.ask_once(conn, BASE_VOCAB, "药盒在哪", None)
        assert reply_low == answer.NO_PHOTO_TEMP and "该时刻" not in reply_low, reply_low

        # 5) 路径逃逸（绝对路径 / ..）必须被拒绝
        bad = answer.resolve_evidence("keys", {"evidence_path": "../config/sites.yaml", "instance_id": 1}, conn=None)
        assert bad.path is None and bad.reason == "unsafe_path", bad
    finally:
        conn.close()
        shutil.rmtree(db_path.parent, ignore_errors=True)


@case
def case_four_class_dialog_router():
    """第 10 章四类对话入口：问位置只读 / 陈述确认写述列 / 叫法学习撤回 / 用药追问。"""
    db_path, _ = isolation.prepare_run("regress-dialog")
    tmp_vocab_path = db_path.parent / "vocab.yaml"
    tmp_vocab_path.write_text(VOCAB_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    vocab = copy.deepcopy(BASE_VOCAB)
    conn = memory.connect(db_path)
    sess = dialog.DialogSession()
    try:
        memory.apply_event(
            conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", "data/acceptance/vis.jpg"
        )
        # 1) 问位置只读：events 行数、述列、medication_watchlist 均不变
        r1, last1, p1 = ask.ask_once(conn, vocab, "钥匙在哪", None, dialog=sess, vocab_path=tmp_vocab_path)
        assert "玄关柜" in r1 and last1 == "keys" and p1 == "精确命中", (r1, last1, p1)
        r_box, _, p_box = ask.ask_once(conn, vocab, "药盒在哪", last1, dialog=sess, vocab_path=tmp_vocab_path)
        assert p_box == "精确命中" and memory.list_medications(conn) == [], (r_box, p_box)
        assert len(memory.snapshot(conn)["events"]) == 1

        # 2) 待确认陈述：未同意前不入库；说不是写 speech_confirms(agreed=0) 不写事件；同意后只改述列不动视觉与证据路径
        r_st, _, p_st = ask.ask_once(conn, vocab, "我把钥匙放在茶几垫了", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_st == "待确认陈述" and "是不是这样" in r_st and "已经记下" not in r_st, (r_st, p_st)
        assert len(memory.snapshot(conn)["events"]) == 1
        assert memory.get_state(conn, "keys", 1)["action_speech"] is None

        r_no, _, _ = ask.ask_once(conn, vocab, "不是", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert "没有记下来" in r_no and len(memory.snapshot(conn)["events"]) == 1
        assert memory.get_state(conn, "keys", 1)["action_speech"] is None

        # 再次陈述并明确同意
        ask.ask_once(conn, vocab, "我把钥匙拿走了", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        r_yes, _, p_yes = ask.ask_once(conn, vocab, "是的", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_yes == "口述确认", (r_yes, p_yes)
        st = memory.get_state(conn, "keys", 1)
        assert st["slot_id_visual"] == "entry.cabinet.top" and st["action_visual"] == "placed"
        assert st["evidence_path"] == "data/acceptance/vis.jpg", "口述不得改证据路径"
        assert st["action_speech"] == "removed", st

        # 未确认陈述被取消/新问题打断时不入库
        ask.ask_once(conn, vocab, "我把眼镜盒放在餐桌垫了", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS3)
        assert sess.pending is not None
        ask.ask_once(conn, vocab, "钥匙在哪", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS3)
        assert sess.pending is None and memory.get_state(conn, "glasses_case", 1) is None

        # 词表外物品与未裁定口述动作（occluded）均被拒绝不写库
        ev_before = len(memory.snapshot(conn)["events"])
        r_unk, _, p_unk = ask.ask_once(conn, vocab, "我把雨伞放在玄关柜了", last1, dialog=sess, vocab_path=tmp_vocab_path)
        assert p_unk == "陈述拒绝" and len(memory.snapshot(conn)["events"]) == ev_before, r_unk
        r_occ, _, p_occ = ask.ask_once(conn, vocab, "钥匙被挡住了", last1, dialog=sess, vocab_path=tmp_vocab_path)
        assert p_occ == "陈述拒绝" and "Q-MEM-3" in r_occ and len(memory.snapshot(conn)["events"]) == ev_before, r_occ

        # 3) 叫法学习与撤回：未确认前不匹配不入库；确认后可匹配，标准名与 sites.yaml 不变；撤回后不再匹配
        r_a1, _, p_a1 = ask.ask_once(conn, vocab, "给钥匙加个叫法叫大门扣", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_a1 == "叫法待确认" and "大门扣" in r_a1, (r_a1, p_a1)
        assert "大门扣" not in tmp_vocab_path.read_text(encoding="utf-8")
        r_a2, _, p_a2 = ask.ask_once(conn, vocab, "可以", last1, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_a2 == "叫法学习" and "大门扣" in tmp_vocab_path.read_text(encoding="utf-8"), (r_a2, p_a2)
        r_match, hit_id, p_match = ask.ask_once(conn, vocab, "大门扣在哪", None, dialog=sess, vocab_path=tmp_vocab_path)
        assert hit_id == "keys" and p_match == "精确命中" and "钥匙" in r_match, (r_match, hit_id, p_match)

        ask.ask_once(conn, vocab, "撤回钥匙的叫法大门扣", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS3)
        r_w2, _, p_w2 = ask.ask_once(conn, vocab, "确认" if False else "好的", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS3)
        assert p_w2 == "叫法撤回" and "大门扣" not in tmp_vocab_path.read_text(encoding="utf-8"), (r_w2, p_w2)
        assert answer.find_object("大门扣在哪", vocab, None)[0] is None, "撤回后闭集不得再匹配"

        # 4) 用药追问：缺项不入库，三项齐全并确认才入库，已服只认 self_report
        r_m1, _, p_m1 = ask.ask_once(conn, vocab, "我今天有没有吃降压药", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_m1 == "用药追问" and "不能直接说" in r_m1 and memory.list_medications(conn) == [], (r_m1, p_m1)
        r_m2, _, p_m2 = ask.ask_once(conn, vocab, "每天一次，每次一片", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_m2 == "用药追问" and "什么时间点吃" in r_m2 and memory.list_medications(conn) == [], (r_m2, p_m2)
        r_m3, _, p_m3 = ask.ask_once(conn, vocab, "早上8点", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_m3 == "用药待确认" and "是不是这样" in r_m3 and memory.list_medications(conn) == [], (r_m3, p_m3)
        r_m4, _, p_m4 = ask.ask_once(conn, vocab, "是的", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS2)
        assert p_m4 == "用药登记" and len(memory.list_medications(conn)) == 1, (r_m4, p_m4)

        # 已登记后再问：尚未确认已服；本人说吃过并确认后才置 self_report
        r_m5, _, _ = ask.ask_once(conn, vocab, "我有没有吃降压药", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS3)
        assert "还没有您亲自确认已服" in r_m5, r_m5
        ask.ask_once(conn, vocab, "我吃了降压药", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS3)
        r_m6, _, p_m6 = ask.ask_once(conn, vocab, "是的", None, dialog=sess, vocab_path=tmp_vocab_path, now=TS3)
        assert p_m6 == "用药确认", (r_m6, p_m6)
        med = memory.list_medications(conn)[0]
        assert med["taken"] == 1 and med["taken_source"] == "self_report", med
    finally:
        conn.close()
        shutil.rmtree(db_path.parent, ignore_errors=True)


@case
def case_event_deletions_user_and_autoforget():
    """指定删除（user_specified）与自动遗忘（auto_forget）在隔离库上留下审计记录。"""
    db_path, _ = isolation.prepare_run("regress-deletions")
    conn = memory.connect(db_path)
    try:
        ev1 = memory.apply_event(conn, TS_OLD, "keys", "entry.cabinet.top", "placed", 0.90, "cam_entry", "")
        ev2 = memory.apply_event(conn, TS1, "keys", "living.coffee.top", "placed", 0.92, "cam_coffee", "")
        ev3 = memory.apply_event(conn, TS_OLD, "glasses_case", "living.coffee.top", "placed", 0.88, "cam_coffee", "")
        memory.add_medication(
            conn,
            medicine_name="降压药",
            prescription_text="每天一次",
            dose_time="08:00",
            confirmed_at=TS1,
            confirmed_by="女儿",
        )

        # 未确认自动遗忘规则时拒绝执行
        try:
            memory.auto_forget_events(conn, max_age_days=30, confirmed_policy=False, now=TS3)
        except ValueError:
            pass
        else:
            raise AssertionError("confirmed_policy=False 必须拒绝执行自动遗忘")

        # 确认后在隔离库演练自动遗忘：只删非当前状态的过期事件 ev1；ev3 是当前状态应保留；用药清单保留
        dids = memory.auto_forget_events(conn, max_age_days=30, confirmed_policy=True, now=TS3)
        assert len(dids) == 1, dids
        remaining_ids = [r["id"] for r in memory.snapshot(conn)["events"]]
        assert ev1 not in remaining_ids and ev2 in remaining_ids and ev3 in remaining_ids, remaining_ids
        assert len(memory.list_medications(conn)) == 1

        # 指定删除当前状态事件 ev2：未二次确认拒绝，且当前状态不变
        try:
            memory.delete_event_user_specified(conn, ev2, confirm_current_state=False, deleted_at=TS3)
        except memory.CurrentStateConfirmationRequired:
            pass
        else:
            raise AssertionError("删除当前状态事件未确认时必须拒绝")
        assert memory.get_state(conn, "keys", 1)["slot_id_visual"] == "living.coffee.top"

        # 二次确认后只删 ev2，不影响 glasses_case；event_deletions 留下 user_specified 审计行
        del_id = memory.delete_event_user_specified(conn, ev2, confirm_current_state=True, deleted_at=TS3)
        assert isinstance(del_id, int)
        assert memory.get_state(conn, "keys", 1) is None
        assert memory.get_state(conn, "glasses_case", 1)["slot_id_visual"] == "living.coffee.top"

        reasons = [
            r["reason"]
            for r in conn.execute("SELECT reason FROM event_deletions ORDER BY deletion_id").fetchall()
        ]
        assert reasons == ["auto_forget", "user_specified"], reasons
    finally:
        conn.close()
        shutil.rmtree(db_path.parent, ignore_errors=True)


@case
def case_G08_clear_epoch_rejects_stale_batch():
    """G-08：清除后旧批事件被拒绝写回，隔离目录不残留照片、wav 或 voice_roundtrip.db。"""
    db_path, ev_dir = isolation.prepare_run("regress-g08")
    conn = memory.connect(db_path)
    try:
        epoch_before = memory.get_clear_epoch(conn)
        memory.apply_event(
            conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", "",
            batch_epoch=epoch_before,
        )
        (ev_dir / "cam_entry_keys_1_placed_20261129T080000.jpg").write_bytes(b"fakejpg")
        (db_path.parent / "reply.wav").write_bytes(b"fakewav")
        (db_path.parent / "voice_roundtrip.db").write_bytes(b"fakedb")

        memory.clear_all_for_tests(conn, ev_dir)
        assert memory.get_clear_epoch(conn) == epoch_before + 1
        assert memory.snapshot(conn)["events"] == []
        assert memory.snapshot(conn)["session"] == []
        assert list(ev_dir.glob("*.jpg")) == []
        assert not (db_path.parent / "reply.wav").exists()
        assert not (db_path.parent / "voice_roundtrip.db").exists()

        # 随后送来的旧批事件（epoch_before）必须被拒绝，库行数仍为 0
        try:
            memory.apply_event(
                conn, TS2, "keys", "entry.cabinet.top", "placed", 0.90, "cam_entry", "",
                batch_epoch=epoch_before,
            )
        except memory.StaleBatchError:
            pass
        else:
            raise AssertionError("清除后旧批事件必须抛 StaleBatchError")
        assert memory.snapshot(conn)["events"] == []
    finally:
        conn.close()
        shutil.rmtree(db_path.parent, ignore_errors=True)


@case
def case_isolation_temp_root_hardening():
    """isolation.py：即使 _TEMP_ROOT 退回仓库根，也不把 ROOT/foo.db 当作隔离路径。"""
    orig_temp = isolation._TEMP_ROOT
    try:
        isolation._TEMP_ROOT = ROOT
        assert isolation.is_isolated(ROOT / "foo.db") is False
        assert isolation.is_isolated(ROOT / "config" / "sites.yaml") is False
        assert isolation.is_isolated(isolation.REAL_DB) is False
        assert isolation.is_isolated(isolation.ACCEPTANCE_ROOT / "ok" / "m.db") is True
        assert isolation.is_isolated(ROOT / "tmpabc123" / "m.db") is True
    finally:
        isolation._TEMP_ROOT = orig_temp


@case
def case_run_camera_conf_and_h2_gate():
    """run_camera.py：model.track 使用低阈值放行二阶段跟踪、支持 --main-always、H2 开关控制预载。"""
    src = inspect.getsource(run_camera.main)
    assert "conf=track_low_conf" in src, "model.track 应传 track_low_conf 放行 ByteTrack 二阶段"
    assert "--main-always" in src, "应支持计划书第 14 章的 --main-always 别名"
    assert "vec_memory.recall_enabled()" in src, "采集进程应按 recall.yaml 总开关决定是否加载嵌入模型"


@case
def case_privacy_audit_and_yoloe_gate():
    """demo/privacy_audit.py 与 experiments/time_yoloe_imgsz.py 离线自检。"""
    db_path, _ = isolation.prepare_run("regress-audit")
    scan_dir = db_path.parent / "clean_scan"
    scan_dir.mkdir()
    try:
        rep_clean = privacy_audit.run_audit(scan_roots=[scan_dir], skip_network=True, include_acceptance=True)
        assert rep_clean["video_check_pass"] is True and rep_clean["video_count"] == 0, rep_clean

        (scan_dir / "leak.mp4").write_bytes(b"0000")
        rep_dirty = privacy_audit.run_audit(scan_roots=[scan_dir], skip_network=True, include_acceptance=True)
        assert rep_dirty["video_check_pass"] is False and rep_dirty["video_count"] == 1, rep_dirty
    finally:
        shutil.rmtree(db_path.parent, ignore_errors=True)

    # time_yoloe_imgsz.py 在当前无 CUDA / 缺 mobileclip2_b.ts 环境下应如实返回退出码 2
    res = subprocess.run(
        [sys.executable, str(ROOT / "experiments" / "time_yoloe_imgsz.py"), "--json"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    data = json.loads(res.stdout)
    assert data["schema"] == "yoloe-timing/1"
    if not data["cuda"].get("cuda_available") or not data["weights"].get("mobileclip2_exists"):
        assert res.returncode == 2 and data["status"] == "blocked", (res.returncode, data)


@case
def case_real_data_untouched():
    after = _fingerprint()
    assert _META["before"] == after, f"真实数据被意外改动：{_META['before']} -> {after}"


def main() -> int:
    _META["before"] = _fingerprint()
    orig_enabled = vec_memory.RECALL.get("enabled")
    # 回归测试期间关闭事件自动向量编码以免加载嵌入模型拖慢；H2 由 run_h2.py 与 check_qa_v2.py 专项验证。
    vec_memory.RECALL["enabled"] = False
    failures = []
    try:
        for fn in CASES:
            try:
                fn()
            except Exception:
                failures.append(fn.__name__)
                print(f"[FAIL] {fn.__name__}")
                traceback.print_exc()
            else:
                print(f"[PASS] {fn.__name__}")
    finally:
        vec_memory.RECALL["enabled"] = orig_enabled

    print()
    if failures:
        print(f"计划书回归自检失败：{len(failures)}/{len(CASES)}（{'、'.join(failures)}）")
        return 1
    print(f"计划书回归自检：全部 {len(CASES)}/{len(CASES)} 项通过（隔离库软件/仿真证据，真实数据未动）。")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
