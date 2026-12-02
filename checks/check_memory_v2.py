"""t1 自检：v2 数据模型、旧库迁移、隔离守卫、位置表。

只写隔离路径（系统临时目录 / data/acceptance/），绝不动真实
data/memory.db 与 data/evidence/。

运行：.venv\\Scripts\\python.exe checks\\check_memory_v2.py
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
import sqlite3
import sys
import tempfile
import traceback
from datetime import datetime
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
TS6 = "2026-11-29T09:25:06"

V1_SCHEMA = """
CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  object_id TEXT NOT NULL,
  slot_id TEXT NOT NULL,
  action TEXT NOT NULL,
  source TEXT NOT NULL,
  confidence REAL,
  cam_id TEXT,
  evidence_path TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE object_states (
  object_id TEXT PRIMARY KEY,
  visual_slot_id TEXT,
  visual_action TEXT,
  visual_ts TEXT,
  visual_confidence REAL,
  evidence_path TEXT,
  speech_slot_id TEXT,
  speech_action TEXT,
  speech_ts TEXT,
  speech_note TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE plans (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  due_ts TEXT,
  done INTEGER NOT NULL DEFAULT 0,
  done_source TEXT,
  confirm_ts TEXT
);
CREATE TABLE session (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE recall_log (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  question TEXT NOT NULL,
  path TEXT NOT NULL,
  object_id TEXT
);
"""

V0_SCHEMA = """
CREATE TABLE object_states (
  object_id TEXT PRIMARY KEY,
  status TEXT,
  slot_id TEXT,
  last_seen_ts TEXT,
  confidence REAL,
  updated_at TEXT NOT NULL
);
"""

POSITIONS_FIXTURE = """# 位置登记（自检用临时文件，不是 config/positions.yaml）
positions:
  - slot_id: entry.cabinet.top   # 玄关柜顶
    cam_id: cam_entry
    area_name: 玄关
    install_corner: 左上
    install_height_m: 1.2
    tilt_deg: 15
    coverage_note: 覆盖门口
    install_photo_path: data/evidence/install_entry.jpg
    answer_place_name: 玄关柜上
    fine_location_text: ""
    fine_location_confirmed_at: ""
    fine_location_confirmed_by: ""
  - slot_id: living.coffee.top
    cam_id: cam_living
    area_name: 客厅
    install_corner: 右下
    install_height_m: null
    tilt_deg: null
    coverage_note: 覆盖茶几
    install_photo_path: ""
    answer_place_name: 茶几上
    fine_location_text: ""
    fine_location_confirmed_at: ""
    fine_location_confirmed_by: ""
"""

CASES = []
_META = {}


def case(fn):
    CASES.append(fn)
    return fn


def _table_exists(conn, name) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def _columns(conn, name):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({name})")]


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


@case
def case_isolation_guards():
    assert isolation.ROOT == ROOT
    assert isolation.REAL_DB == ROOT / "data" / "memory.db"
    assert isolation.REAL_EVIDENCE == ROOT / "data" / "evidence"

    assert not isolation.is_isolated(isolation.REAL_DB)
    assert not isolation.is_isolated(isolation.REAL_EVIDENCE)
    assert not isolation.is_isolated(isolation.REAL_DB.parent / "memory.db-wal")
    assert not isolation.is_isolated(
        isolation.REAL_EVIDENCE / "cam_entry_keys_1_placed_20261129T090001.jpg"
    )
    assert not isolation.is_isolated(ROOT / "data" / "acceptance-mistake" / "memory.db")
    assert isolation.is_isolated(isolation.ACCEPTANCE_ROOT / "run" / "memory.db")
    assert isolation.is_isolated(isolation.ACCEPTANCE_ROOT)

    with tempfile.TemporaryDirectory() as tmp:
        assert isolation.is_isolated(Path(tmp) / "memory.db")
        resolved = isolation.assert_isolated(Path(tmp) / "memory.db")
        assert resolved.is_absolute()

    _expect_error(lambda: isolation.assert_isolated(isolation.REAL_DB), isolation.IsolationError)
    _expect_error(
        lambda: isolation.assert_isolated(isolation.REAL_EVIDENCE),
        isolation.IsolationError,
    )
    _expect_error(
        lambda: isolation.assert_isolated(ROOT / "data" / "elsewhere" / "memory.db"),
        isolation.IsolationError,
    )


@case
def case_prepare_run():
    made = []
    try:
        db, evidence = isolation.prepare_run("t1check")
        made.append(db.parent)
        assert db.name == "memory.db"
        assert evidence == db.parent / "evidence"
        assert db.parent.parent == isolation.ACCEPTANCE_ROOT
        assert db.parent.name.startswith("t1check-")
        assert db.parent.exists() and evidence.exists()
        assert isolation.is_isolated(db) and isolation.is_isolated(evidence)

        db2, evidence2 = isolation.prepare_run("t1check")
        made.append(db2.parent)
        assert db2.parent != db.parent, "同名 tag 复跑不能复用/覆盖上一轮目录"
        assert evidence2 == db2.parent / "evidence"

        # 给了路径就必须在隔离区，且只创建这一轮的目录
        custom_db, custom_evidence = isolation.prepare_run(
            "t1custom", db=db2.parent / "custom.db"
        )
        assert custom_db == db2.parent / "custom.db"
        assert custom_evidence == db2.parent / "evidence"

        _expect_error(
            lambda: isolation.prepare_run("bad", db=isolation.REAL_DB),
            isolation.IsolationError,
        )
        _expect_error(
            lambda: isolation.prepare_run("bad", evidence=isolation.REAL_EVIDENCE),
            isolation.IsolationError,
        )
    finally:
        for path in made:
            if not path.exists():
                continue
            for child in sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if child.is_file():
                    child.unlink()
                elif child.is_dir():
                    child.rmdir()
            path.rmdir()


@case
def case_v1_migration():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "memory.db"
        raw = sqlite3.connect(db)
        raw.executescript(V1_SCHEMA)
        raw.execute(
            """INSERT INTO events
               (ts, object_id, slot_id, action, source, confidence, cam_id,
                evidence_path, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                TS1,
                "keys",
                "entry.cabinet.top",
                "placed",
                "visual",
                0.82,
                "cam_entry",
                "data/evidence/cam_entry_keys_1_placed_20261129T090001.jpg",
                TS1,
            ),
        )
        raw.execute(
            """INSERT INTO object_states VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "keys",
                "entry.cabinet.top",
                "placed",
                TS1,
                0.82,
                "data/evidence/cam_entry_keys_1_placed_20261129T090001.jpg",
                "entry.cabinet.top",
                "removed",
                "2026-11-29T09:12",
                "钥匙已经拿走了",
                TS1,
            ),
        )
        raw.execute(
            """INSERT INTO object_states VALUES
               (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "medicine_box",
                "living.coffee.top",
                "placed",
                TS2,
                0.71,
                "",
                None,
                None,
                None,
                None,
                TS2,
            ),
        )
        raw.commit()
        raw.close()

        conn = memory.connect(db)
        try:
            assert "instance_id" in _columns(conn, "events")
            event = conn.execute("SELECT * FROM events").fetchone()
            assert event["instance_id"] == 1

            columns = _columns(conn, "object_states")
            assert tuple(columns) == memory.STATE_COLUMNS, columns
            assert _table_exists(conn, "object_states_legacy")

            keys = dict(
                conn.execute(
                    "SELECT * FROM object_states WHERE object_id = 'keys'"
                ).fetchone()
            )
            assert keys["instance_id"] == 1
            assert keys["slot_id_visual"] == "entry.cabinet.top"
            assert keys["action_visual"] == "placed"
            assert keys["ts_visual"] == TS1
            assert keys["confidence_visual"] == 0.82
            assert keys["evidence_path"].endswith(".jpg")
            assert keys["slot_id_speech"] == "entry.cabinet.top"
            assert keys["action_speech"] == "removed"
            assert keys["ts_speech"] == "2026-11-29T09:12"
            assert keys["utterance"] == "钥匙已经拿走了"

            box = dict(
                conn.execute(
                    "SELECT * FROM object_states WHERE object_id = 'medicine_box'"
                ).fetchone()
            )
            assert box["action_visual"] == "placed"
            assert box["action_speech"] is None
            assert box["utterance"] is None

            legacy = conn.execute(
                "SELECT * FROM object_states_legacy ORDER BY object_id"
            ).fetchall()
            assert len(legacy) == 2
        finally:
            conn.close()

        # 幂等：再连一次不重复搬、不再改名
        conn = memory.connect(db)
        try:
            assert _count(conn, "SELECT COUNT(*) FROM object_states") == 2
            assert _count(conn, "SELECT COUNT(*) FROM object_states_legacy") == 2
            legacy_tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                    " AND name LIKE 'object_states_legacy%'"
                )
            ]
            assert legacy_tables == ["object_states_legacy"], legacy_tables
            assert _count(conn, "SELECT COUNT(*) FROM events") == 1
        finally:
            conn.close()


@case
def case_v0_status_migration():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "memory.db"
        raw = sqlite3.connect(db)
        raw.executescript(V0_SCHEMA)
        raw.execute(
            "INSERT INTO object_states VALUES (?, ?, ?, ?, ?, ?)",
            ("keys", "placed", "entry.cabinet.top", TS1, 0.66, TS1),
        )
        raw.execute(
            "INSERT INTO object_states VALUES (?, ?, ?, ?, ?, ?)",
            ("medicine_box", "conflict", "living.coffee.top", TS2, 0.31, TS2),
        )
        raw.commit()
        raw.close()

        conn = memory.connect(db)
        try:
            keys = memory.get_state(conn, "keys")
            assert keys["action_visual"] == "placed"
            assert keys["slot_id_visual"] == "entry.cabinet.top"
            assert keys["ts_visual"] == TS1
            assert keys["confidence_visual"] == 0.66
            assert keys["action_speech"] is None
            assert keys["utterance"] is None
            box = memory.get_state(conn, "medicine_box")
            assert box["action_visual"] == "unseparated", box["action_visual"]
            legacy = conn.execute("SELECT * FROM object_states_legacy").fetchall()
            assert len(legacy) == 2
        finally:
            conn.close()


@case
def case_migration_rollback():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "memory.db"
        raw = sqlite3.connect(db)
        raw.executescript(V1_SCHEMA)
        # object_id 为空的行会让迁移写入失败（复合主键 NOT NULL），用来验证回滚。
        raw.execute(
            "INSERT INTO object_states (object_id, visual_slot_id, updated_at)"
            " VALUES (NULL, 'entry.cabinet.top', ?)",
            (TS1,),
        )
        raw.commit()
        raw.close()

        _expect_error(lambda: memory.connect(db), memory.MigrationError, "迁移应失败")

        raw = sqlite3.connect(db)
        try:
            assert "instance_id" not in _columns(raw, "object_states")
            assert "instance_id" not in _columns(raw, "events")
            assert not _table_exists(raw, "object_states_legacy")
            assert not _table_exists(raw, "speech_confirms")
            assert not _table_exists(raw, "positions")
            row = raw.execute("SELECT object_id FROM object_states").fetchone()
            assert row is not None and row[0] is None, "旧库保持迁移前的样子"
        finally:
            raw.close()


@case
def case_schema_shape():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            assert tuple(_columns(conn, "object_states")) == memory.STATE_COLUMNS
            primary_key = [
                name
                for _, name in sorted(
                    (row[5], row[1])
                    for row in conn.execute("PRAGMA table_info(object_states)")
                    if row[5]
                )
            ]
            assert primary_key == ["object_id", "instance_id"], primary_key

            event_info = {
                row[1]: row for row in conn.execute("PRAGMA table_info(events)")
            }
            assert "instance_id" in event_info
            assert event_info["instance_id"][3] == 1  # NOT NULL
            assert event_info["instance_id"][4] == "1"  # DEFAULT 1
            assert "created_at" in event_info

            expected = {
                "speech_confirms": [
                    "confirm_id",
                    "object_id",
                    "instance_id",
                    "utterance",
                    "restatement_text",
                    "agreed",
                    "confirmed_at",
                    "event_id",
                ],
                "alias_changes": [
                    "change_id",
                    "object_id",
                    "alias_text",
                    "action",
                    "confirmed_at",
                    "confirmed_by",
                    "withdrawn",
                    "source_change_id",
                ],
                "medication_watchlist": [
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
                ],
                "event_deletions": [
                    "deletion_id",
                    "event_id",
                    "object_id",
                    "instance_id",
                    "event_ts",
                    "reason",
                    "deleted_at",
                ],
                "recall_vectors": [
                    "vector_id",
                    "kind",
                    "event_id",
                    "object_id",
                    "instance_id",
                    "source_text",
                    "embedding",
                    "created_at",
                ],
                "positions": list(positions.FIELDS),
            }
            for table, columns in expected.items():
                found = _columns(conn, table)
                assert found == columns, f"{table}: {found}"
            # 表 41 明确没有 confirmed_by 列
            assert "confirmed_by" not in _columns(conn, "speech_confirms")
            info = {
                row[1]: row for row in conn.execute("PRAGMA table_info(alias_changes)")
            }
            assert info["withdrawn"][4] == "0"
            med = {
                row[1]: row
                for row in conn.execute("PRAGMA table_info(medication_watchlist)")
            }
            assert med["taken"][4] == "0"
        finally:
            conn.close()


def _seed_visual(conn, ts=TS1, evidence="data/evidence/e1.jpg"):
    return memory.apply_event(
        conn,
        ts,
        "keys",
        "entry.cabinet.top",
        "placed",
        0.91,
        "cam_entry",
        evidence,
    )


@case
def case_apply_event_separation():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            event_id = _seed_visual(conn)
            assert isinstance(event_id, int) and event_id > 0
            state = memory.get_state(conn, "keys")
            assert state["instance_id"] == 1
            assert state["slot_id_visual"] == "entry.cabinet.top"
            assert state["action_visual"] == "placed"
            assert state["confidence_visual"] == 0.91
            assert state["evidence_path"] == "data/evidence/e1.jpg"
            assert state["action_speech"] is None

            # 视觉再写：换位置、换照片
            memory.apply_event(
                conn,
                TS2,
                "keys",
                "living.coffee.top",
                "placed",
                0.8,
                "cam_living",
                "data/evidence/e2.jpg",
            )
            state = memory.get_state(conn, "keys")
            assert state["slot_id_visual"] == "living.coffee.top"
            assert state["evidence_path"] == "data/evidence/e2.jpg"
            assert state["updated_at"] == TS2

            # occluded / unseparated：不存图，保留上一张
            memory.apply_event(
                conn, TS3, "keys", "living.coffee.top", "occluded", None, "cam_living", ""
            )
            state = memory.get_state(conn, "keys")
            assert state["action_visual"] == "occluded"
            assert state["evidence_path"] == "data/evidence/e2.jpg"

            memory.apply_event(
                conn, TS4, "keys", "", "unseparated", 0.4, "cam_living", ""
            )
            state = memory.get_state(conn, "keys")
            assert state["action_visual"] == "unseparated"
            assert state["evidence_path"] == "data/evidence/e2.jpg"

            # 口述：只写口述列，视觉列和 evidence_path 一列不动
            speech_id = memory.apply_event(
                conn,
                TS5,
                "keys",
                "entry.cabinet.top",
                "removed",
                None,
                None,
                "",
                source="user_speech",
                speech_note="钥匙拿回房间了",
            )
            row = conn.execute(
                "SELECT * FROM events WHERE id = ?", (speech_id,)
            ).fetchone()
            assert row["source"] == "user_speech"
            assert row["action"] == "removed"
            assert row["confidence"] is None
            assert row["cam_id"] is None
            assert row["evidence_path"] == ""
            assert row["instance_id"] == 1

            state = memory.get_state(conn, "keys")
            assert state["action_visual"] == "unseparated", "口述不得覆盖视觉动作"
            assert state["evidence_path"] == "data/evidence/e2.jpg"
            assert state["slot_id_speech"] == "entry.cabinet.top"
            assert state["action_speech"] == "removed"
            assert state["ts_speech"] == "2026-11-29T09:20", "口述时间只到分"
            assert state["utterance"] == "钥匙拿回房间了"
            assert state["updated_at"] == TS5

            # 多分记：同物品第 2 件单独一行
            memory.apply_event(
                conn,
                TS6,
                "keys",
                "entry.cabinet.top",
                "placed",
                0.7,
                "cam_entry",
                "data/evidence/e3.jpg",
                instance_id=2,
            )
            states = memory.get_states(conn, "keys")
            assert [item["instance_id"] for item in states] == [1, 2]
            assert states[1]["action_visual"] == "placed"
            assert memory.get_state(conn, "keys", 3) is None
            _expect_error(
                lambda: memory.apply_event(
                    conn, TS6, "keys", "x", "placed", 0.5, "cam", "", instance_id=0
                ),
                ValueError,
                "instance_id 从 1 起",
            )

            # 非法动作 / 非法组合
            before = _count(conn, "SELECT COUNT(*) FROM events")
            _expect_error(
                lambda: memory.apply_event(
                    conn, TS6, "keys", "x", "conflict", 0.5, "cam", ""
                ),
                ValueError,
                "conflict 不再允许",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn, TS6, "keys", "x", "forgotten", 0.5, "cam", ""
                ),
                ValueError,
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn, TS6, "keys", "x", "occluded", 0.5, "cam", "a.jpg"
                ),
                ValueError,
                "occluded 不存图",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn, TS6, "keys", "x", "unseparated", 0.5, "cam", "a.jpg"
                ),
                ValueError,
                "unseparated 不存图",
            )
            for action in ("occluded", "unseparated"):
                _expect_error(
                    lambda action=action: memory.apply_event(
                        conn,
                        TS6,
                        "keys",
                        "x",
                        action,
                        None,
                        None,
                        "",
                        source="user_speech",
                    ),
                    ValueError,
                    f"口述不接受 {action}",
                )
            _expect_error(
                lambda: memory.apply_event(
                    conn,
                    TS6,
                    "keys",
                    "x",
                    "placed",
                    None,
                    "cam_entry",
                    "",
                    source="user_speech",
                ),
                ValueError,
                "口述不写 cam_id",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn,
                    TS6,
                    "keys",
                    "x",
                    "placed",
                    0.5,
                    None,
                    "",
                    source="user_speech",
                ),
                ValueError,
                "口述不写 confidence",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn,
                    TS6,
                    "keys",
                    "x",
                    "placed",
                    None,
                    None,
                    "a.jpg",
                    source="user_speech",
                ),
                ValueError,
                "口述不写 evidence_path",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn, "2026-11-29T09:00", "keys", "x", "placed", 0.5, "cam", ""
                ),
                ValueError,
                "ts 必须到秒",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn,
                    "2026-11-29T09:00:01.123",
                    "keys",
                    "x",
                    "placed",
                    0.5,
                    "cam",
                    "",
                ),
                ValueError,
                "ts 不带毫秒",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn, TS1, "keys", "x", "placed", 0.5, "cam", "", source="diary"
                ),
                ValueError,
                "source 只能是两种",
            )
            _expect_error(
                lambda: memory.apply_event(
                    conn, TS1, "", "x", "placed", 0.5, "cam", ""
                ),
                ValueError,
                "object_id 必填",
            )
            assert _count(conn, "SELECT COUNT(*) FROM events") == before
        finally:
            conn.close()


@case
def case_confirm_speech():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            _seed_visual(conn)
            events_before = _count(conn, "SELECT COUNT(*) FROM events")

            # 没同意：只记确认单，事件表与状态表都不动
            result = memory.confirm_speech(
                conn,
                ts=TS2,
                object_id="glasses_case",
                instance_id=1,
                utterance="眼镜盒在电视柜",
                restatement_text="您是说眼镜盒放在电视柜上？",
                agreed=0,
                confirmed_at=TS2,
                slot_id="living.tv.cabinet",
                action="placed",
                confirmed_by="ui",
            )
            assert result is None
            assert _count(conn, "SELECT COUNT(*) FROM events") == events_before
            assert memory.get_state(conn, "glasses_case") is None
            confirm = conn.execute("SELECT * FROM speech_confirms").fetchone()
            assert confirm["agreed"] == 0
            assert confirm["event_id"] is None
            assert confirm["utterance"] == "眼镜盒在电视柜"
            assert confirm["instance_id"] == 1

            # 同意：写事件 + 述列，并回填 event_id
            event_id = memory.confirm_speech(
                conn,
                ts=TS3,
                object_id="glasses_case",
                instance_id=1,
                utterance="眼镜盒在电视柜",
                restatement_text="您是说眼镜盒放在电视柜上？",
                agreed=1,
                confirmed_at=TS3,
                slot_id="living.tv.cabinet",
                action="placed",
                confirmed_by="ui",
            )
            assert isinstance(event_id, int)
            event = conn.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            assert event["source"] == "user_speech"
            assert event["action"] == "placed"
            assert event["slot_id"] == "living.tv.cabinet"
            assert event["confidence"] is None
            assert event["cam_id"] is None
            assert event["evidence_path"] == ""
            state = memory.get_state(conn, "glasses_case")
            assert state["slot_id_speech"] == "living.tv.cabinet"
            assert state["action_speech"] == "placed"
            assert state["ts_speech"] == "2026-11-29T09:10"
            assert state["utterance"] == "眼镜盒在电视柜"
            assert state["action_visual"] is None
            latest = conn.execute(
                "SELECT * FROM speech_confirms ORDER BY confirm_id DESC LIMIT 1"
            ).fetchone()
            assert latest["agreed"] == 1
            assert latest["event_id"] == event_id

            # 非法：未定动作、agreed 非 0/1、时间精度不够，都不写库
            confirms_before = _count(conn, "SELECT COUNT(*) FROM speech_confirms")
            events_before = _count(conn, "SELECT COUNT(*) FROM events")
            _expect_error(
                lambda: memory.confirm_speech(
                    conn,
                    ts=TS4,
                    object_id="glasses_case",
                    instance_id=1,
                    utterance="眼镜盒被挡住了",
                    restatement_text="您是说眼镜盒被挡住了？",
                    agreed=1,
                    confirmed_at=TS4,
                    slot_id="living.tv.cabinet",
                    action="occluded",
                ),
                ValueError,
                "Q-MEM-3 未定前口述不接受 occluded",
            )
            _expect_error(
                lambda: memory.confirm_speech(
                    conn,
                    ts=TS4,
                    object_id="glasses_case",
                    instance_id=1,
                    utterance="眼镜盒在电视柜",
                    restatement_text="？",
                    agreed=2,
                    confirmed_at=TS4,
                    slot_id="living.tv.cabinet",
                    action="placed",
                ),
                ValueError,
                "agreed 只能是 0/1",
            )
            _expect_error(
                lambda: memory.confirm_speech(
                    conn,
                    ts="2026-11-29T09:10",
                    object_id="glasses_case",
                    instance_id=1,
                    utterance="眼镜盒在电视柜",
                    restatement_text="？",
                    agreed=1,
                    confirmed_at=TS4,
                    slot_id="living.tv.cabinet",
                    action="placed",
                ),
                ValueError,
                "事件 ts 必须到秒",
            )
            _expect_error(
                lambda: memory.confirm_speech(
                    conn,
                    ts=TS4,
                    object_id="glasses_case",
                    instance_id=1,
                    utterance="",
                    restatement_text="？",
                    agreed=0,
                    confirmed_at=TS4,
                    slot_id="",
                    action="placed",
                ),
                ValueError,
                "原话必填",
            )
            assert _count(conn, "SELECT COUNT(*) FROM speech_confirms") == confirms_before
            assert _count(conn, "SELECT COUNT(*) FROM events") == events_before
        finally:
            conn.close()


@case
def case_alias_changes():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            add_id = memory.record_alias_change(
                conn,
                object_id="keys",
                alias_text="门钥匙",
                action="add",
                confirmed_at=TS1,
                confirmed_by="owner",
            )
            assert isinstance(add_id, int)
            row = conn.execute(
                "SELECT * FROM alias_changes WHERE change_id = ?", (add_id,)
            ).fetchone()
            assert row["action"] == "add"
            assert row["withdrawn"] == 0
            assert row["source_change_id"] is None
            assert row["alias_text"] == "门钥匙"
            assert row["confirmed_by"] == "owner"

            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="keys",
                    alias_text="门钥匙",
                    action="add",
                    confirmed_at=TS2,
                    confirmed_by="owner",
                ),
                ValueError,
                "重复添加先撤回",
            )
            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="keys",
                    alias_text="",
                    action="add",
                    confirmed_at=TS2,
                    confirmed_by="owner",
                ),
                ValueError,
                "alias_text 必填",
            )
            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="keys",
                    alias_text="大门钥匙",
                    action="add",
                    confirmed_at=TS2,
                    confirmed_by="",
                ),
                ValueError,
                "confirmed_by 必填",
            )
            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="keys",
                    alias_text="大门钥匙",
                    action="delete",
                    confirmed_at=TS2,
                    confirmed_by="owner",
                ),
                ValueError,
                "action 只 add/withdraw",
            )
            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="keys",
                    alias_text="门钥匙",
                    action="withdraw",
                    confirmed_at=TS2,
                    confirmed_by="owner",
                ),
                ValueError,
                "撤回必须指向原添加",
            )
            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="glasses_case",
                    alias_text="门钥匙",
                    action="withdraw",
                    confirmed_at=TS2,
                    confirmed_by="owner",
                    source_change_id=add_id,
                ),
                ValueError,
                "撤回物品必须与添加一致",
            )
            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="keys",
                    alias_text="门钥匙",
                    action="withdraw",
                    confirmed_at=TS2,
                    confirmed_by="owner",
                    source_change_id=9999,
                ),
                ValueError,
                "撤回指向不存在的行",
            )

            withdraw_id = memory.record_alias_change(
                conn,
                object_id="keys",
                alias_text="门钥匙",
                action="withdraw",
                confirmed_at=TS2,
                confirmed_by="owner",
                source_change_id=add_id,
            )
            assert isinstance(withdraw_id, int) and withdraw_id != add_id
            add_row = conn.execute(
                "SELECT * FROM alias_changes WHERE change_id = ?", (add_id,)
            ).fetchone()
            withdraw_row = conn.execute(
                "SELECT * FROM alias_changes WHERE change_id = ?", (withdraw_id,)
            ).fetchone()
            assert add_row["withdrawn"] == 1
            assert withdraw_row["action"] == "withdraw"
            assert withdraw_row["withdrawn"] == 1
            assert withdraw_row["source_change_id"] == add_id
            _expect_error(
                lambda: memory.record_alias_change(
                    conn,
                    object_id="keys",
                    alias_text="门钥匙",
                    action="withdraw",
                    confirmed_at=TS3,
                    confirmed_by="owner",
                    source_change_id=add_id,
                ),
                ValueError,
                "同一行不能撤回两次",
            )
            # 撤回后可以重新添加
            again = memory.record_alias_change(
                conn,
                object_id="keys",
                alias_text="门钥匙",
                action="add",
                confirmed_at=TS3,
                confirmed_by="owner",
            )
            assert again > withdraw_id
        finally:
            conn.close()


@case
def case_medication():
    with tempfile.TemporaryDirectory() as tmp:
        conn = memory.connect(Path(tmp) / "memory.db")
        try:
            for kwargs, label in (
                (
                    {"medicine_name": "", "prescription_text": "每日一次", "dose_time": "08:00"},
                    "缺药名",
                ),
                (
                    {"medicine_name": "降压药", "prescription_text": "", "dose_time": "08:00"},
                    "缺处方",
                ),
                (
                    {"medicine_name": "降压药", "prescription_text": "每日一次", "dose_time": ""},
                    "缺服药时间",
                ),
            ):
                _expect_error(
                    lambda kwargs=kwargs: memory.add_medication(
                        conn,
                        confirmed_at=TS1,
                        confirmed_by="owner",
                        **kwargs,
                    ),
                    ValueError,
                    label,
                )
            assert memory.list_medications(conn) == []

            watch_id = memory.add_medication(
                conn,
                medicine_name="降压药",
                prescription_text="每日一次，每次一片",
                dose_time="08:00",
                confirmed_at="2026-11-29T10:00:00",
                confirmed_by="owner",
            )
            assert isinstance(watch_id, int)
            rows = memory.list_medications(conn)
            assert len(rows) == 1
            row = rows[0]
            assert row["watch_id"] == watch_id
            assert row["medicine_name"] == "降压药"
            assert row["taken"] == 0
            assert row["taken_source"] is None
            assert row["last_review_at"] is None
            assert row["next_review_at"] == "2026-12-06T10:00:00"
            # 清单里没有任何“按摄像头/开合自动标已吃”的入口
            assert row["taken_source"] is None
        finally:
            conn.close()


def _write_positions_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(POSITIONS_FIXTURE, encoding="utf-8")


@case
def case_positions_sync_and_fine_location():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        path = tmp / "config" / "positions.yaml"
        _write_positions_file(path)
        db = tmp / "memory.db"
        conn = memory.connect(db)
        try:
            rows = positions.load_file(path)
            assert [row["slot_id"] for row in rows] == [
                "entry.cabinet.top",
                "living.coffee.top",
            ]
            assert rows[0]["install_height_m"] == 1.2
            assert rows[1]["install_height_m"] is None
            assert rows[0]["answer_place_name"] == "玄关柜上"

            _expect_error(
                lambda: positions.load_file(tmp / "missing.yaml"),
                FileNotFoundError,
                "文件不存在要报错",
            )

            problems = positions.compare(conn, path)
            assert len(problems) == 2, problems
            assert positions.sync_from_file(conn, path) == 2
            assert positions.compare(conn, path) == []
            assert _count(conn, "SELECT COUNT(*) FROM positions") == 2
            assert positions.sync_from_file(conn, path) == 0

            # 文件改了、库没改：compare 必须报出来，不能静默
            text = path.read_text(encoding="utf-8")
            path.write_text(
                text.replace("area_name: 玄关", "area_name: 玄关区"), encoding="utf-8"
            )
            problems = positions.compare(conn, path)
            assert any("area_name" in item for item in problems), problems
            positions.sync_from_file(conn, path)
            assert positions.compare(conn, path) == []
            assert (
                conn.execute(
                    "SELECT area_name FROM positions WHERE slot_id = 'entry.cabinet.top'"
                ).fetchone()[0]
                == "玄关区"
            )

            # 细位置：三项一起写，库与文件同时更新
            positions.update_fine_location(
                conn,
                "entry.cabinet.top",
                "玄关柜第二层",
                "2026-11-29T10:12:00",
                "owner",
                path=path,
            )
            saved = conn.execute(
                "SELECT * FROM positions WHERE slot_id = 'entry.cabinet.top'"
            ).fetchone()
            assert saved["fine_location_text"] == "玄关柜第二层"
            assert saved["fine_location_confirmed_at"] == "2026-11-29T10:12:00"
            assert saved["fine_location_confirmed_by"] == "owner"
            reread = {row["slot_id"]: row for row in positions.load_file(path)}
            assert reread["entry.cabinet.top"]["fine_location_text"] == "玄关柜第二层"
            text = path.read_text(encoding="utf-8")
            assert "# 位置登记" in text, "回写不能重排或丢掉注释"
            assert positions.compare(conn, path) == []

            # 缺一项就拒绝，库与文件都不动
            _expect_error(
                lambda: positions.update_fine_location(
                    conn,
                    "entry.cabinet.top",
                    "玄关柜第三层",
                    "2026-11-29T10:20:00",
                    "",
                    path=path,
                ),
                ValueError,
                "确认人缺失",
            )
            saved = conn.execute(
                "SELECT fine_location_text FROM positions WHERE slot_id = 'entry.cabinet.top'"
            ).fetchone()
            assert saved[0] == "玄关柜第二层"
            assert (
                positions.load_file(path)[0]["fine_location_text"] == "玄关柜第二层"
            )
            _expect_error(
                lambda: positions.update_fine_location(
                    conn,
                    "garage.shelf",
                    "车库架",
                    "2026-11-29T10:20:00",
                    "owner",
                    path=path,
                ),
                ValueError,
                "文件里没有的位置不写",
            )

            # 库多出来的行：compare 报出来，sync 不删
            conn.execute(
                "INSERT INTO positions (slot_id, cam_id) VALUES ('garage.shelf', 'cam_garage')"
            )
            conn.commit()
            problems = positions.compare(conn, path)
            assert any("garage.shelf" in item for item in problems), problems
            positions.sync_from_file(conn, path)
            assert any(
                "garage.shelf" in item for item in positions.compare(conn, path)
            ), "文件为准也不能删掉库中多余行"
            conn.execute("DELETE FROM positions WHERE slot_id = 'garage.shelf'")
            conn.commit()
            assert positions.compare(conn, path) == []

            # 文件里细位置留空：sync 不能抹掉库中已确认的值
            _write_positions_file(path)
            assert positions.compare(conn, path) != []
            positions.sync_from_file(conn, path)
            saved = conn.execute(
                "SELECT fine_location_text FROM positions WHERE slot_id = 'entry.cabinet.top'"
            ).fetchone()
            assert saved[0] == "玄关柜第二层", "文件留空不能覆盖已确认的细位置"
            assert positions.compare(conn, path) != []
            positions.update_fine_location(
                conn,
                "entry.cabinet.top",
                "玄关柜第二层",
                "2026-11-29T10:12:00",
                "owner",
                path=path,
            )
            assert positions.compare(conn, path) == []
        finally:
            conn.close()


@case
def case_clear_all_guards():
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
            memory.add_medication(
                conn,
                medicine_name="降压药",
                prescription_text="每日一次",
                dose_time="08:00",
                confirmed_at=TS1,
                confirmed_by="owner",
            )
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
            assert len(data["medication_watchlist"]) == 1, "用药清单不并入清除"
            assert len(data["positions"]) == 1, "位置表是配置，不清"
            assert not photo.exists()
            assert keep.exists(), "只清这一轮证据目录里的照片"

            # evidence_dir=None 时只清库
            memory.delete_all(conn, None)
            assert memory.snapshot(conn)["events"] == []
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