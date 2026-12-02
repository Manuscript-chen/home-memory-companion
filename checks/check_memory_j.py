"""t12 自检：J 节点记忆层（用药待梳理清单、磁簧开合校验、清除保留用药）。

只写系统临时目录下的隔离库与隔离证据目录，绝不动真实
data/memory.db 与 data/evidence/（开始与结束各取一次指纹对比）。

运行：.venv\\Scripts\\python.exe checks\\check_memory_j.py
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import hashlib
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import isolation
import memory
import positions

TS1 = "2026-11-29T09:00:01"
TS2 = "2026-11-29T09:05:02"
TS3 = "2026-11-29T09:10:03"
TS4 = "2026-11-29T09:15:04"
TS5 = "2026-11-29T09:20:05"

CASES = []
_META = {}


def case(fn):
    CASES.append(fn)
    return fn


def _count(conn, sql, args=()):
    return int(conn.execute(sql, args).fetchone()[0])


def _expect_error(fn, error_cls=ValueError, label=""):
    try:
        fn()
    except error_cls:
        return
    raise AssertionError(f"本应抛 {error_cls.__name__}：{label}")


def _fingerprint():
    """真实库与真实证据的指纹；验收开始与结束各取一次，必须一致。"""
    if not isolation.REAL_DB.exists():
        return None
    digest = hashlib.sha256(isolation.REAL_DB.read_bytes()).hexdigest()
    evidence = []
    if isolation.REAL_EVIDENCE.exists():
        for path in sorted(isolation.REAL_EVIDENCE.iterdir()):
            if path.is_file():
                evidence.append((path.name, path.stat().st_size))
    return digest, evidence


def _seed_visual(conn, evidence="data/evidence/e1.jpg"):
    return memory.apply_event(
        conn,
        TS1,
        "keys",
        "entry.cabinet.top",
        "placed",
        0.91,
        "cam_entry",
        evidence,
    )


def _medicine(**overrides):
    kwargs = dict(
        medicine_name="二甲双胍",
        prescription_text="随餐一片",
        dose_time="08:00",
        confirmed_at=TS1,
        confirmed_by="owner",
    )
    kwargs.update(overrides)
    return kwargs


@case
def case_medication_add_list_due():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            assert memory.list_medications(conn) == []
            assert memory.medications_due(conn, TS1) == []

            # 药名、医嘱、时间点缺一都不入库，且一行都不写。
            for field in ("medicine_name", "prescription_text", "dose_time"):
                kwargs = _medicine()
                kwargs[field] = "   "
                _expect_error(
                    lambda kw=kwargs: memory.add_medication(conn, **kw),
                    ValueError,
                    f"{field} 为空",
                )
                assert memory.list_medications(conn) == [], f"{field} 为空也写行了"

            first = memory.add_medication(conn, **_medicine())
            second = memory.add_medication(
                conn,
                **_medicine(
                    medicine_name="维生素D",
                    prescription_text="每天一粒",
                    dose_time="09:00",
                    next_review_at="2026-12-02T09:00",
                ),
            )
            rows = memory.list_medications(conn)
            assert [row["watch_id"] for row in rows] == [first, second], rows
            assert rows[0]["next_review_at"] == "2026-12-06T09:00:01", rows[0]
            assert rows[1]["next_review_at"] == "2026-12-02T09:00", rows[1]
            for row in rows:
                assert row["last_review_at"] is None
                assert row["taken"] == 0
                assert row["taken_source"] is None
                assert row["taken_at"] is None

            # 到期按 next_review_at <= now，早到期的排前面。
            assert memory.medications_due(conn, "2026-12-02T08:59") == []
            due = memory.medications_due(conn, "2026-12-02T09:00")
            assert [row["watch_id"] for row in due] == [second], due
            due = memory.medications_due(conn, "2026-12-06T09:00:01")
            assert [row["watch_id"] for row in due] == [second, first], due

            # 梳理只改梳理时间，不动 taken。
            memory.mark_medication_review(
                conn, first, "2026-12-06T10:00", "2026-12-13T10:00"
            )
            row = memory.list_medications(conn)[0]
            assert row["last_review_at"] == "2026-12-06T10:00", row
            assert row["next_review_at"] == "2026-12-13T10:00", row
            assert row["taken"] == 0 and row["taken_source"] is None
            _expect_error(
                lambda: memory.mark_medication_review(
                    conn, 999, "2026-12-06T10:00", "2026-12-13T10:00"
                ),
                ValueError,
                "梳理不存在的用药记录",
            )
        finally:
            conn.close()


@case
def case_taken_only_self_report():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            watch_id = memory.add_medication(
                conn, **_medicine(medicine_name="降压药")
            )
            for source in ("visual", "camera", "reed", "plan", "self-report", ""):
                _expect_error(
                    lambda src=source: memory.mark_medication_taken(
                        conn, watch_id, src, TS2
                    ),
                    ValueError,
                    f"来源 {source!r} 不得置已服",
                )
                row = memory.list_medications(conn)[0]
                assert row["taken"] == 0, f"{source!r} 把 taken 置 1 了"
                assert row["taken_source"] is None
                assert row["taken_at"] is None

            _expect_error(
                lambda: memory.mark_medication_taken(conn, 999, "self_report", TS2),
                ValueError,
                "不存在的用药记录",
            )

            memory.mark_medication_taken(conn, watch_id, "self_report", TS2)
            row = memory.list_medications(conn)[0]
            assert row["taken"] == 1
            assert row["taken_source"] == "self_report"
            assert row["taken_at"] == TS2
        finally:
            conn.close()


@case
def case_other_channels_do_not_mark_taken():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            watch_id = memory.add_medication(conn, **_medicine())

            # 摄像头事件（含放到药盒旁）不得置已服。
            _seed_visual(conn, evidence="data/evidence/keys.jpg")
            memory.apply_event(
                conn, TS2, "medicine_box", "living.coffee.top", "placed",
                0.88, "cam_living", "data/evidence/box.jpg",
            )
            # 口述确认事件也不得置已服。
            memory.confirm_speech(
                conn,
                ts=TS2,
                object_id="keys",
                instance_id=1,
                utterance="钥匙在玄关柜上",
                restatement_text="你说钥匙在玄关柜上，对吗？",
                agreed=1,
                confirmed_at=TS2,
                slot_id="entry.cabinet.top",
                action="placed",
                confirmed_by="owner",
            )
            # 磁簧开合不得置已服。
            memory.accept_reed(conn, "home/bedroom/medicine_cabinet/open", 1, "open", TS2)
            # 计划完成不得置已服。
            plan_id = memory.add_plan(conn, "吃降压药", "2026-11-29T20:00:00")
            memory.confirm_plan(conn, plan_id, TS3)
            # 梳理也不得置已服。
            memory.mark_medication_review(conn, watch_id, TS3, "2026-12-06T09:00:01")

            row = memory.list_medications(conn)[0]
            assert row["taken"] == 0, row
            assert row["taken_source"] is None, row
            assert row["taken_at"] is None, row
        finally:
            conn.close()


@case
def case_delete_all_keeps_medication():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        evidence = tmp / "evidence"
        evidence.mkdir()
        photo = evidence / "cam_entry_keys_1_placed_20261129T090001.jpg"
        photo.write_bytes(b"jpg")
        keep = evidence / "notes.txt"
        keep.write_text("keep", encoding="utf-8")

        conn = memory.connect(tmp / "memory.db")
        try:
            event_id = _seed_visual(conn, evidence=str(photo))
            memory.add_plan(conn, "吃降压药", "2026-11-29T20:00:00")
            memory.set_value(conn, "greet", "done")
            memory.log_recall(conn, "钥匙在哪", "exact", "keys", ts=TS1)
            memory.record_alias_change(
                conn,
                object_id="keys",
                alias_text="门钥匙",
                action="add",
                confirmed_at=TS1,
                confirmed_by="owner",
            )
            memory.confirm_speech(
                conn,
                ts=TS2,
                object_id="glasses_case",
                instance_id=1,
                utterance="眼镜盒在茶几上",
                restatement_text="你说眼镜盒在茶几上，对吗？",
                agreed=1,
                confirmed_at=TS2,
                slot_id="living.coffee.top",
                action="placed",
                confirmed_by="owner",
            )
            watch_id = memory.add_medication(conn, **_medicine())
            memory.mark_medication_taken(conn, watch_id, "self_report", TS3)
            memory.accept_reed(conn, "home/bedroom/door_reed/closed", 1, "closed", TS3)
            conn.execute(
                """INSERT INTO recall_vectors
                   (kind, event_id, object_id, instance_id, source_text, embedding, created_at)
                   VALUES ('event', ?, 'keys', 1, '规范句', NULL, ?)""",
                (event_id, TS1),
            )
            positions.ensure_table(conn)
            conn.execute(
                "INSERT INTO positions (slot_id, cam_id) VALUES ('entry.cabinet.top', 'cam_entry')"
            )
            conn.commit()

            events_before = _count(conn, "SELECT COUNT(*) FROM events")

            # 真实证据目录必须拒绝，且什么都不动。
            _expect_error(
                lambda: memory.clear_all_for_tests(conn, isolation.REAL_EVIDENCE),
                isolation.IsolationError,
                "真实证据目录必须拒绝",
            )
            assert _count(conn, "SELECT COUNT(*) FROM events") == events_before
            assert photo.exists()

            memory.delete_all(conn, evidence)
            data = memory.snapshot(conn)
            for table in (
                "events",
                "object_states",
                "plans",
                "session",
                "recall_log",
                "speech_confirms",
                "alias_changes",
                "recall_vectors",
            ):
                assert data[table] == [], f"{table} 没清干净：{data[table]}"
            meds = data["medication_watchlist"]
            assert len(meds) == 1, f"用药清单不并入清除：{meds}"
            assert meds[0]["watch_id"] == watch_id
            assert meds[0]["taken"] == 1 and meds[0]["taken_source"] == "self_report"
            assert len(data["positions"]) == 1, "位置表是配置，不动"
            assert not photo.exists()
            assert keep.exists(), "只清这一轮证据目录里的照片"

            # 磁簧记录是否随清除删除仍 Q10 未定：本自检既不断言删、也不断言留，
            # 只确认 snapshot 能读到这张表、delete_all 不因它报错。
            assert isinstance(data["open_close_events"], list)
        finally:
            conn.close()


@case
def case_accept_reed_valid_and_append_only():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            plan_id = memory.add_plan(conn, "吃降压药", "2026-11-29T20:00:00")
            before = memory.snapshot(conn)

            first = memory.accept_reed(
                conn, "home/bedroom/door_reed/open", 1, "open", TS2
            )
            row_one = memory.snapshot(conn)["open_close_events"][0]
            # 同一条消息重传不去重：两行，行数是消息条数。
            second = memory.accept_reed(
                conn, "home/bedroom/door_reed/open", 1, "open", TS2
            )
            assert isinstance(first, int) and isinstance(second, int)
            assert second > first

            rows = memory.snapshot(conn)["open_close_events"]
            assert len(rows) == 2, rows
            assert rows[0]["id"] == first and rows[1]["id"] == second
            assert row_one == {
                "id": first,
                "ts": TS2,
                "room": "bedroom",
                "device": "door_reed",
                "state": "open",
                "topic": "home/bedroom/door_reed/open",
            }, row_one
            assert rows[0] == row_one, "只追加：第 1 行内容不随后续写入变化"

            after = memory.snapshot(conn)
            for key in before:
                if key == "open_close_events":
                    continue
                assert after[key] == before[key], f"{key} 被磁簧开合改动了"

            # 不写视觉/述列、不建物品状态、不参与位置回答。
            assert memory.get_state(conn, "keys") is None
            assert memory.get_state(conn, "medicine_box") is None
            assert memory.list_plans(conn)[0]["done"] == 0
            assert memory.snapshot(conn)["recall_log"] == []
        finally:
            conn.close()


@case
def case_accept_reed_rejects():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            topic = "home/living/reed1/open"
            bad_topics = [
                ("home/living/reed1", "只有三段"),
                ("home/living/reed1/open/extra", "五段"),
                ("office/living/reed1/open", "第一段不是 home"),
                ("home//reed1/open", "room 为空"),
                ("home/living//open", "device 为空"),
                ("home/living/reed1/", "state 为空"),
                ("home/ living/reed1/open", "room 带首尾空白"),
                ("home/living/reed1/ajar", "state 不是 open/closed"),
            ]
            for bad, label in bad_topics:
                _expect_error(
                    lambda t=bad: memory.accept_reed(conn, t, 1, "open", TS2),
                    ValueError,
                    label,
                )
                assert _count(conn, "SELECT COUNT(*) FROM open_close_events") == 0

            for bad in (None, 123, b"home/living/reed1/open"):
                _expect_error(
                    lambda t=bad: memory.accept_reed(conn, t, 1, "open", TS2),
                    ValueError,
                    f"topic 类型 {bad!r}",
                )

            for bad_qos in (0, 2, True, 1.0, "1", None):
                _expect_error(
                    lambda q=bad_qos: memory.accept_reed(conn, topic, q, "open", TS2),
                    ValueError,
                    f"qos={bad_qos!r}",
                )

            for bad_payload in ("closed", "", None, b"open", 1):
                _expect_error(
                    lambda p=bad_payload: memory.accept_reed(conn, topic, 1, p, TS2),
                    ValueError,
                    f"payload={bad_payload!r}",
                )

            for bad_ts in ("2026-11-29 09:05:02", "2026-11-29T09:05", "not-a-time"):
                _expect_error(
                    lambda t=bad_ts: memory.accept_reed(conn, topic, 1, "open", t),
                    ValueError,
                    f"ts={bad_ts!r}",
                )

            assert _count(conn, "SELECT COUNT(*) FROM open_close_events") == 0, "非法消息写行了"
            # 非法之后合法消息照常可写，说明校验没有把连接搞坏。
            assert memory.accept_reed(conn, topic, 1, "open", TS2) == 1
        finally:
            conn.close()


@case
def case_schema_and_clear_semantics():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            columns = [
                row[1]
                for row in conn.execute("PRAGMA table_info(open_close_events)")
            ]
            assert columns == ["id", "ts", "room", "device", "state", "topic"], columns
            med_columns = [
                row[1]
                for row in conn.execute("PRAGMA table_info(medication_watchlist)")
            ]
            assert med_columns == [
                "watch_id",
                "medicine_name",
                "prescription_text",
                "dose_time",
                "confirmed_at",
                "confirmed_by",
                "last_review_at",
                "next_review_at",
                "taken",
                "taken_source",
                "taken_at",
            ], med_columns
            assert "medication_watchlist" not in memory.CLEAR_TABLES
            assert "open_close_events" not in memory.CLEAR_TABLES
            assert "positions" not in memory.CLEAR_TABLES

            data = memory.snapshot(conn)
            for key in (
                "events",
                "object_states",
                "plans",
                "session",
                "recall_log",
                "speech_confirms",
                "alias_changes",
                "medication_watchlist",
                "recall_vectors",
                "positions",
                "open_close_events",
            ):
                assert key in data, f"snapshot 少键：{key}"
                assert isinstance(data[key], list), key
        finally:
            conn.close()


@case
def case_real_data_untouched():
    before = _META.get("real_before")
    after = _fingerprint()
    assert before == after, f"真实库或真实证据被改动了：{before} -> {after}"


def main() -> int:
    # 本自检不测向量索引（qa 的 check_qa_v2 管），跳过嵌入模型加载。
    memory._index_vector = lambda conn, event_id: None
    _META["real_before"] = _fingerprint()

    failures = []
    for fn in CASES:
        try:
            fn()
        except Exception:
            failures.append(fn.__name__)
            print(f"[FAIL] {fn.__name__}")
            traceback.print_exc()
        else:
            print(f"[PASS] {fn.__name__}")

    print()
    if failures:
        print(f"{len(failures)} 项失败：" + "、".join(failures))
        return 1
    print(f"全部 {len(CASES)} 项通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())