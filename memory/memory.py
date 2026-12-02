"""SQLite 记忆库（v2）。事件只追加；视觉列和口述列分开写，互不覆盖。

表结构见《实施规格-v2》第 3 节与《计划书-锁定表》表 38–44：

- `events` 每行一个事件，`instance_id` 区分同一物品的第几件；
- `object_states` 复合主键 `(object_id, instance_id)`，视觉 7 列 + 口述 5 列；
- `speech_confirms` 记录一次口述确认（同意才写事件）；
- `alias_changes` 记录叫法的新增与撤回；
- `medication_watchlist` 用药提醒清单（整库清除不动它）；
- `open_close_events` 磁簧开合消息，只追加（默认不启用，不订阅 MQTT）；
- `event_deletions` 只建表，删除流程等 Q-DEL-1 定案后再做；
- `recall_vectors` 事件/叫法向量（真正的向量索引由 vec_memory 维护）。

时间戳统一是本机墙上时钟 `YYYY-MM-DDTHH:MM:SS`，不带时区、不带毫秒。
口述侧 `ts_speech` 只精确到分 `YYYY-MM-DDTHH:MM`。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    ASIA_SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001 - 没有 tzdata 时退回本机时区
    ASIA_SHANGHAI = None

# 视觉动作：冲突不再用 conflict，改用 unseparated（尚未分开）。
VISUAL_ACTIONS = frozenset({"placed", "removed", "occluded", "unseparated"})
# 口述动作：本版只放这两个。Q-MEM-3（口述能不能说“挡住了/还没分开”）未定，
# 定案前口述侧不接受 occluded/unseparated。
SPEECH_ACTIONS = frozenset({"placed", "removed"})
SOURCES = frozenset({"visual", "user_speech"})
# v1 兼容名。新代码请用 VISUAL_ACTIONS。
ACTIONS = VISUAL_ACTIONS

ALIAS_ACTIONS = frozenset({"add", "withdraw"})
DELETION_REASONS = frozenset({"auto_forget", "user_specified"})

# J02 磁簧开合。本轮只做消息合法性与落库校验：不订阅 MQTT、不接硬件、默认不启用。
REED_STATES = frozenset({"open", "closed"})
REED_TOPIC_PREFIX = "home"
REED_TOPIC_PARTS = 4
REED_QOS = 1

LEGACY_STATES_TABLE = "object_states_legacy"

EVENTS_SQL = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  object_id TEXT NOT NULL,
  instance_id INTEGER NOT NULL DEFAULT 1,
  slot_id TEXT NOT NULL,
  action TEXT NOT NULL,
  source TEXT NOT NULL,
  confidence REAL,
  cam_id TEXT,
  evidence_path TEXT,
  created_at TEXT NOT NULL
)
"""

STATES_SQL = """
CREATE TABLE IF NOT EXISTS object_states (
  object_id TEXT NOT NULL,
  instance_id INTEGER NOT NULL DEFAULT 1,
  slot_id_visual TEXT,
  action_visual TEXT,
  ts_visual TEXT,
  confidence_visual REAL,
  evidence_path TEXT,
  slot_id_speech TEXT,
  action_speech TEXT,
  ts_speech TEXT,
  utterance TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (object_id, instance_id)
)
"""

PLANS_SQL = """
CREATE TABLE IF NOT EXISTS plans (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  due_ts TEXT,
  done INTEGER NOT NULL DEFAULT 0,
  done_source TEXT,
  confirm_ts TEXT
)
"""

SESSION_SQL = """
CREATE TABLE IF NOT EXISTS session (
  key TEXT PRIMARY KEY,
  value TEXT
)
"""

RECALL_LOG_SQL = """
CREATE TABLE IF NOT EXISTS recall_log (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  question TEXT NOT NULL,
  path TEXT NOT NULL,
  object_id TEXT
)
"""

SPEECH_CONFIRMS_SQL = """
CREATE TABLE IF NOT EXISTS speech_confirms (
  confirm_id INTEGER PRIMARY KEY,
  object_id TEXT NOT NULL,
  instance_id INTEGER,
  utterance TEXT NOT NULL,
  restatement_text TEXT NOT NULL,
  agreed INTEGER NOT NULL,
  confirmed_at TEXT NOT NULL,
  event_id INTEGER
)
"""

ALIAS_CHANGES_SQL = """
CREATE TABLE IF NOT EXISTS alias_changes (
  change_id INTEGER PRIMARY KEY,
  object_id TEXT NOT NULL,
  alias_text TEXT NOT NULL,
  action TEXT NOT NULL,
  confirmed_at TEXT NOT NULL,
  confirmed_by TEXT NOT NULL,
  withdrawn INTEGER NOT NULL DEFAULT 0,
  source_change_id INTEGER
)
"""

MEDICATION_SQL = """
CREATE TABLE IF NOT EXISTS medication_watchlist (
  watch_id INTEGER PRIMARY KEY,
  medicine_name TEXT NOT NULL,
  prescription_text TEXT NOT NULL,
  dose_time TEXT NOT NULL,
  confirmed_at TEXT NOT NULL,
  confirmed_by TEXT NOT NULL,
  last_review_at TEXT,
  next_review_at TEXT,
  taken INTEGER NOT NULL DEFAULT 0,
  taken_source TEXT,
  taken_at TEXT
)
"""

EVENT_DELETIONS_SQL = """
CREATE TABLE IF NOT EXISTS event_deletions (
  deletion_id INTEGER PRIMARY KEY,
  event_id INTEGER NOT NULL,
  object_id TEXT NOT NULL,
  instance_id INTEGER,
  event_ts TEXT NOT NULL,
  reason TEXT NOT NULL,
  deleted_at TEXT NOT NULL
)
"""

RECALL_VECTORS_SQL = """
CREATE TABLE IF NOT EXISTS recall_vectors (
  vector_id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  event_id INTEGER,
  object_id TEXT NOT NULL,
  instance_id INTEGER,
  source_text TEXT NOT NULL,
  embedding BLOB,
  created_at TEXT NOT NULL
)
"""

OPEN_CLOSE_SQL = """
CREATE TABLE IF NOT EXISTS open_close_events (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  room TEXT NOT NULL,
  device TEXT NOT NULL,
  state TEXT NOT NULL,
  topic TEXT NOT NULL
)
"""

TABLE_DDL = (
    EVENTS_SQL,
    STATES_SQL,
    PLANS_SQL,
    SESSION_SQL,
    RECALL_LOG_SQL,
    SPEECH_CONFIRMS_SQL,
    ALIAS_CHANGES_SQL,
    MEDICATION_SQL,
    EVENT_DELETIONS_SQL,
    RECALL_VECTORS_SQL,
    OPEN_CLOSE_SQL,
)

SCHEMA = "\n".join(TABLE_DDL)

STATE_COLUMNS = (
    "object_id",
    "instance_id",
    "slot_id_visual",
    "action_visual",
    "ts_visual",
    "confidence_visual",
    "evidence_path",
    "slot_id_speech",
    "action_speech",
    "ts_speech",
    "utterance",
    "updated_at",
)

# 整库清除只清这些表：四张核心表 + 召回日志 + 口述确认/叫法/向量。
# 用药清单不并入清除（计划书第 9 章）；位置表和 event_deletions 是配置/审计，不动。
# 磁簧开合记录是否随清除删除仍 Q10 未定：本轮既不删，也不把这当成已定案的语义。
CLEAR_TABLES = (
    "events",
    "object_states",
    "plans",
    "session",
    "recall_log",
    "speech_confirms",
    "alias_changes",
    "recall_vectors",
)

TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
MINUTE_FORMAT = "%Y-%m-%dT%H:%M"


class MigrationError(RuntimeError):
    """旧库迁移失败。抛出前已经回滚，旧库保持迁移前的样子。"""


class StaleBatchError(ValueError):
    """清除之后送来的旧一批事件（batch_epoch 过期）被拒绝写入（回归表 G-08）。"""


class CurrentStateConfirmationRequired(ValueError):
    """指定删除命中当前状态所依赖的事件，未再确认不得删改当前状态（第 9 章）。"""


def now_ts() -> str:
    """本机 Asia/Shanghai 墙上时钟，精确到秒，不带时区、不带毫秒。"""
    if ASIA_SHANGHAI is not None:
        return datetime.now(ASIA_SHANGHAI).strftime(TS_FORMAT)
    return datetime.now().strftime(TS_FORMAT)


def get_clear_epoch(conn) -> int:
    """读取当前库的清除代次（使用 SQLite PRAGMA user_version，不污染表行数）。"""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


def minute_ts(ts: str) -> str:
    """把按秒的时间戳截到分；口述列只存到分。"""
    return _check_ts(ts)[:16]


def _check_ts(ts, field: str = "ts", allow_minute: bool = False) -> str:
    text = str(ts or "")
    formats = (TS_FORMAT, MINUTE_FORMAT) if allow_minute else (TS_FORMAT,)
    for fmt in formats:
        try:
            datetime.strptime(text, fmt)
            return text
        except ValueError:
            continue
    raise ValueError(
        f"{field} 必须是 "
        + ("YYYY-MM-DDTHH:MM:SS 或 YYYY-MM-DDTHH:MM" if allow_minute else "YYYY-MM-DDTHH:MM:SS")
        + f"（本机墙上时钟，不带时区和毫秒）：{ts!r}"
    )


def _require_text(value, field: str) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError(f"{field} 不能为空")
    return text


def _check_instance(instance_id) -> int:
    try:
        number = int(instance_id)
    except (TypeError, ValueError):
        raise ValueError(f"instance_id 必须是正整数：{instance_id!r}") from None
    if number < 1:
        raise ValueError(f"instance_id 从 1 起：{instance_id!r}")
    return number


@contextmanager
def _tx(conn):
    """写事务。已有事务时用 SAVEPOINT，避免替调用方提交半截工作。"""
    if conn.in_transaction:
        conn.execute("SAVEPOINT memory_write")
        try:
            yield
        except Exception:
            conn.execute("ROLLBACK TO memory_write")
            conn.execute("RELEASE memory_write")
            raise
        else:
            conn.execute("RELEASE memory_write")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


def _table_exists(conn, table: str) -> bool:
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return found is not None


def _columns(conn, table: str) -> list[str]:
    if not _table_exists(conn, table):
        return []
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _primary_key(conn, table: str) -> list[str]:
    if not _table_exists(conn, table):
        return []
    indexed = [
        (row[5], row[1])
        for row in conn.execute(f"PRAGMA table_info({table})")
        if row[5]
    ]
    return [name for _, name in sorted(indexed)]


def _cell(row, key):
    if key not in row.keys() or row[key] is None:
        return None
    return row[key]


def _pick(row, *keys):
    """按顺序取第一个非空值；用于把旧列名搬进新列名。"""
    for key in keys:
        value = _cell(row, key)
        if value is not None and value != "":
            return value
    return None


def _free_legacy_name(conn) -> str:
    name = LEGACY_STATES_TABLE
    suffix = 1
    while _table_exists(conn, name):
        suffix += 1
        name = f"{LEGACY_STATES_TABLE}_{suffix}"
    return name


def _migrate_events(conn) -> None:
    """v0/v1 的 events 补 source 与 instance_id；已有行按第 1 件记。"""
    columns = _columns(conn, "events")
    if not columns:
        return
    if "source" not in columns:
        conn.execute(
            "ALTER TABLE events ADD COLUMN source TEXT NOT NULL DEFAULT 'visual'"
        )
    if "instance_id" not in columns:
        conn.execute(
            "ALTER TABLE events ADD COLUMN instance_id INTEGER NOT NULL DEFAULT 1"
        )


def _migrate_object_states(conn) -> None:
    """把旧单行状态搬进复合主键表，旧表改名保留，绝不删除。

    旧库可能是 v1 的 visual_*/speech_* 双列，也可能是更早的 status/slot_id/
    last_seen_ts/confidence 单列。视觉列搬进视觉侧；口述列只在旧库确实有口述
    数据时才搬，缺的留空，不拿视觉值去猜口述值。
    """
    columns = _columns(conn, "object_states")
    if not columns or "instance_id" in columns:
        return

    legacy_rows = [dict(row) for row in conn.execute("SELECT * FROM object_states")]
    legacy_name = _free_legacy_name(conn)
    conn.execute(f'ALTER TABLE object_states RENAME TO "{legacy_name}"')
    conn.execute(STATES_SQL)

    for row in legacy_rows:
        visual_action = _pick(row, "action_visual", "visual_action", "status")
        if visual_action == "conflict":
            # 旧库里“两件同时出现、还没分开”记成 conflict；v2 的取值是 unseparated。
            visual_action = "unseparated"
        visual_ts = _pick(row, "ts_visual", "visual_ts", "last_seen_ts")
        updated_at = _cell(row, "updated_at") or visual_ts or ""
        conn.execute(
            """INSERT INTO object_states
               (object_id, instance_id, slot_id_visual, action_visual, ts_visual,
                confidence_visual, evidence_path, slot_id_speech, action_speech,
                ts_speech, utterance, updated_at)
               VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _cell(row, "object_id"),
                _pick(row, "slot_id_visual", "visual_slot_id", "slot_id") or "",
                visual_action,
                visual_ts,
                _pick(row, "confidence_visual", "visual_confidence", "confidence"),
                _cell(row, "evidence_path") or "",
                _pick(row, "slot_id_speech", "speech_slot_id"),
                _pick(row, "action_speech", "speech_action"),
                _pick(row, "ts_speech", "speech_ts"),
                _pick(row, "utterance", "speech_note"),
                updated_at,
            ),
        )


def _validate_schema(conn) -> None:
    columns = _columns(conn, "object_states")
    if tuple(columns) != STATE_COLUMNS:
        raise MigrationError(
            "object_states 列与表 40 不一致："
            f"期望 {list(STATE_COLUMNS)}，实际 {columns}"
        )
    primary_key = _primary_key(conn, "object_states")
    if primary_key != ["object_id", "instance_id"]:
        raise MigrationError(
            f"object_states 主键应为 (object_id, instance_id)，实际是 {primary_key}"
        )
    if "instance_id" not in _columns(conn, "events"):
        raise MigrationError("events 缺 instance_id 列")
    bad = conn.execute(
        "SELECT COUNT(*) FROM object_states WHERE instance_id IS NULL OR instance_id < 1"
    ).fetchone()[0]
    if bad:
        raise MigrationError(f"object_states 有 {bad} 行的 instance_id 不是正整数")


def _bootstrap(conn) -> None:
    """建表 + 迁移，一个事务里完成；失败整体回滚，旧库保持原样。"""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for ddl in TABLE_DDL:
            conn.execute(ddl)
        _migrate_events(conn)
        _migrate_object_states(conn)
        _validate_schema(conn)
    except Exception as exc:
        conn.rollback()
        raise MigrationError(f"记忆库迁移失败，已回滚：{exc}") from exc
    else:
        conn.commit()


def connect(path):
    """打开（必要时创建并迁移）记忆库。迁移可重复执行。"""
    text = str(path)
    if text not in (":memory:", ""):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        _bootstrap(conn)
        from positions import ensure_table as _ensure_positions

        _ensure_positions(conn)
    except Exception:
        conn.close()
        raise
    return conn


def _insert_event(
    conn,
    ts,
    object_id,
    instance_id,
    slot_id,
    action,
    source,
    confidence,
    cam_id,
    evidence_path,
) -> int:
    cur = conn.execute(
        """INSERT INTO events
           (ts, object_id, instance_id, slot_id, action, source, confidence,
            cam_id, evidence_path, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ts,
            object_id,
            instance_id,
            slot_id,
            action,
            source,
            confidence,
            cam_id,
            evidence_path or "",
            ts,
        ),
    )
    return int(cur.lastrowid)


def _touch_state(conn, object_id: str, instance_id: int, ts: str) -> None:
    conn.execute(
        """INSERT INTO object_states (object_id, instance_id, updated_at)
           VALUES (?, ?, ?)
           ON CONFLICT(object_id, instance_id) DO NOTHING""",
        (object_id, instance_id, ts),
    )


def _write_visual_state(
    conn,
    object_id: str,
    instance_id: int,
    ts: str,
    slot_id: str,
    action: str,
    confidence,
    evidence_path: str,
) -> None:
    if evidence_path:
        conn.execute(
            """UPDATE object_states SET
                 slot_id_visual = ?, action_visual = ?, ts_visual = ?,
                 confidence_visual = ?, evidence_path = ?, updated_at = ?
               WHERE object_id = ? AND instance_id = ?""",
            (slot_id, action, ts, confidence, evidence_path, ts, object_id, instance_id),
        )
    else:
        # 没有新照片（挡住、尚未分开、写盘失败）时保留上一次的 evidence_path。
        conn.execute(
            """UPDATE object_states SET
                 slot_id_visual = ?, action_visual = ?, ts_visual = ?,
                 confidence_visual = ?, updated_at = ?
               WHERE object_id = ? AND instance_id = ?""",
            (slot_id, action, ts, confidence, ts, object_id, instance_id),
        )


def _write_speech_state(
    conn,
    object_id: str,
    instance_id: int,
    ts: str,
    slot_id: str,
    action: str,
    utterance: str,
) -> None:
    conn.execute(
        """UPDATE object_states SET
             slot_id_speech = ?, action_speech = ?, ts_speech = ?,
             utterance = ?, updated_at = ?
           WHERE object_id = ? AND instance_id = ?""",
        (slot_id, action, minute_ts(ts), utterance or "", ts, object_id, instance_id),
    )


def apply_event(
    conn,
    ts,
    object_id,
    slot_id,
    action,
    confidence,
    cam_id,
    evidence_path,
    source="visual",
    speech_note="",
    instance_id=1,
    batch_epoch=None,
) -> int:
    """追加一个事件并更新当前状态，返回新事件 id。

    视觉事件只动视觉列；口述事件只动口述列，且不写 confidence/cam_id/
    evidence_path。occluded / unseparated 不存照片，传了 evidence_path 直接拒绝。
    若传入 `batch_epoch` 且小于当前库的清除代次（`get_clear_epoch(conn)`），
    直接抛 `StaleBatchError` 拒绝旧批事件写回（G-08）。
    """
    if batch_epoch is not None:
        current_epoch = get_clear_epoch(conn)
        if int(batch_epoch) < current_epoch:
            raise StaleBatchError(
                f"拒绝写回清除前的旧批事件：batch_epoch={batch_epoch} < current_epoch={current_epoch}"
            )
    ts = _check_ts(ts, "ts")
    object_id = _require_text(object_id, "object_id")
    instance_id = _check_instance(instance_id)
    if source not in SOURCES:
        raise ValueError(f"source 只能是 {sorted(SOURCES)}：{source!r}")
    slot_id = "" if slot_id is None else str(slot_id)
    evidence_path = "" if evidence_path is None else str(evidence_path)

    if source == "visual":
        if action not in VISUAL_ACTIONS:
            raise ValueError(
                f"视觉动作只能是 {sorted(VISUAL_ACTIONS)}：{action!r}"
                "（冲突请记 unseparated，不再用 conflict）"
            )
        if action in {"occluded", "unseparated"} and evidence_path:
            raise ValueError(f"{action} 不存照片，evidence_path 必须为空")
    else:
        if action not in SPEECH_ACTIONS:
            raise ValueError(
                f"口述动作只能是 {sorted(SPEECH_ACTIONS)}：{action!r}"
                "（Q-MEM-3 未定，口述侧暂不接受 occluded/unseparated）"
            )
        if confidence is not None:
            raise ValueError("口述事件不写 confidence，必须为 None")
        if cam_id:
            raise ValueError("口述事件不写 cam_id，必须为空")
        if evidence_path:
            raise ValueError("口述事件不写 evidence_path，必须为空")

    with _tx(conn):
        event_id = _insert_event(
            conn,
            ts,
            object_id,
            instance_id,
            slot_id,
            action,
            source,
            confidence,
            cam_id,
            evidence_path,
        )
        _touch_state(conn, object_id, instance_id, ts)
        if source == "visual":
            _write_visual_state(
                conn,
                object_id,
                instance_id,
                ts,
                slot_id,
                action,
                confidence,
                evidence_path,
            )
        else:
            _write_speech_state(
                conn, object_id, instance_id, ts, slot_id, action, speech_note
            )
    _index_vector(conn, event_id)
    return event_id


_VEC_WARNED = {"warned": False}


def _warn_vector(exc) -> None:
    if _VEC_WARNED["warned"]:
        return
    _VEC_WARNED["warned"] = True
    print(f"向量索引未写入（{exc}）。问答仍可用，但召回降级为精确匹配。")


def _index_vector(conn, event_id: int) -> None:
    """事务提交后再通知向量索引（节点 H2）。

    优先用 v2 的两参签名 `index_event_row(conn, event_id)`；qa 尚未切换时
    退回 v1 的旧签名，保证验收期间两边都能跑。向量不可用时只警告一次。
    """
    try:
        from vec_memory import index_event_row
    except Exception as exc:  # 依赖缺失
        _warn_vector(exc)
        return
    try:
        index_event_row(conn, event_id)
        return
    except TypeError:
        pass
    except Exception as exc:
        _warn_vector(exc)
        return
    try:
        row = conn.execute(
            "SELECT ts, object_id, slot_id, action, source FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if row is None:
            return
        index_event_row(
            conn,
            event_id,
            row["ts"],
            row["object_id"],
            row["slot_id"],
            row["action"],
            row["source"],
        )
    except Exception as exc:
        _warn_vector(exc)


def recent_slots(conn, object_id, source="visual"):
    rows = conn.execute(
        """SELECT slot_id FROM events
           WHERE object_id = ? AND source = ? AND slot_id != ''
           ORDER BY id""",
        (object_id, source),
    ).fetchall()
    return [row["slot_id"] for row in rows]


def get_states(conn, object_id) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM object_states WHERE object_id = ? ORDER BY instance_id",
        (object_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def get_state(conn, object_id, instance_id=1):
    row = conn.execute(
        "SELECT * FROM object_states WHERE object_id = ? AND instance_id = ?",
        (object_id, _check_instance(instance_id)),
    ).fetchone()
    return dict(row) if row else None


def confirm_speech(
    conn,
    *,
    ts,
    object_id,
    instance_id,
    utterance,
    restatement_text,
    agreed,
    confirmed_at,
    slot_id,
    action,
    confirmed_by="",
):
    """记录一次口述确认，返回事件 id；没同意返回 None。

    表 41 没有 confirmed_by 列，该参数只用于调用方日志，不写库。
    先写 speech_confirms（agreed 原样），只有 agreed == 1 才校验动作、写事件
    和口述列；没同意时事件表与 object_states 都不动。
    """
    ts = _check_ts(ts, "ts")
    confirmed_at = _check_ts(confirmed_at, "confirmed_at", allow_minute=True)
    object_id = _require_text(object_id, "object_id")
    instance_id = _check_instance(instance_id)
    utterance = _require_text(utterance, "utterance")
    restatement_text = "" if restatement_text is None else str(restatement_text)
    if agreed not in (0, 1):
        raise ValueError(f"agreed 只能是 0 或 1：{agreed!r}")
    if agreed == 1:
        if action not in SPEECH_ACTIONS:
            raise ValueError(
                f"同意后的口述动作只能是 {sorted(SPEECH_ACTIONS)}：{action!r}"
            )
        slot_id = "" if slot_id is None else str(slot_id)

    with _tx(conn):
        cur = conn.execute(
            """INSERT INTO speech_confirms
               (object_id, instance_id, utterance, restatement_text, agreed,
                confirmed_at, event_id)
               VALUES (?, ?, ?, ?, ?, ?, NULL)""",
            (
                object_id,
                instance_id,
                utterance,
                restatement_text,
                int(agreed),
                confirmed_at,
            ),
        )
        confirm_id = int(cur.lastrowid)
        if agreed != 1:
            return None
        event_id = _insert_event(
            conn,
            ts,
            object_id,
            instance_id,
            slot_id,
            action,
            "user_speech",
            None,
            None,
            "",
        )
        _touch_state(conn, object_id, instance_id, ts)
        _write_speech_state(
            conn, object_id, instance_id, ts, slot_id, action, utterance
        )
        conn.execute(
            "UPDATE speech_confirms SET event_id = ? WHERE confirm_id = ?",
            (event_id, confirm_id),
        )
    _index_vector(conn, event_id)
    return event_id


def record_alias_change(
    conn,
    *,
    object_id,
    alias_text,
    action,
    confirmed_at,
    confirmed_by,
    source_change_id=None,
) -> int:
    """登记一次叫法变化，返回 change_id。撤回必须指向当初那次添加。"""
    object_id = _require_text(object_id, "object_id")
    alias_text = _require_text(alias_text, "alias_text")
    confirmed_at = _check_ts(confirmed_at, "confirmed_at", allow_minute=True)
    confirmed_by = _require_text(confirmed_by, "confirmed_by")
    if action not in ALIAS_ACTIONS:
        raise ValueError(f"叫法动作只能是 {sorted(ALIAS_ACTIONS)}：{action!r}")

    with _tx(conn):
        if action == "add":
            if source_change_id is not None:
                raise ValueError("添加叫法时 source_change_id 必须为空")
            exists = conn.execute(
                """SELECT change_id FROM alias_changes
                   WHERE object_id = ? AND alias_text = ?
                     AND action = 'add' AND withdrawn = 0""",
                (object_id, alias_text),
            ).fetchone()
            if exists is not None:
                raise ValueError(f"叫法“{alias_text}”已经登记过，先撤回再重新添加")
            cur = conn.execute(
                """INSERT INTO alias_changes
                   (object_id, alias_text, action, confirmed_at, confirmed_by,
                    withdrawn, source_change_id)
                   VALUES (?, ?, 'add', ?, ?, 0, NULL)""",
                (object_id, alias_text, confirmed_at, confirmed_by),
            )
            return int(cur.lastrowid)

        if source_change_id is None:
            raise ValueError("撤回叫法必须给出 source_change_id，指向当初那次添加")
        source = conn.execute(
            "SELECT * FROM alias_changes WHERE change_id = ?", (source_change_id,)
        ).fetchone()
        if source is None:
            raise ValueError(f"找不到要撤回的叫法记录：{source_change_id!r}")
        if source["action"] != "add":
            raise ValueError("source_change_id 必须指向一次添加记录")
        if source["object_id"] != object_id:
            raise ValueError("撤回的物品与添加记录不一致")
        if source["alias_text"] != alias_text:
            raise ValueError("撤回的叫法与添加记录不一致")
        if source["withdrawn"]:
            raise ValueError("这次添加已经撤回过了")
        conn.execute(
            "UPDATE alias_changes SET withdrawn = 1 WHERE change_id = ?",
            (source_change_id,),
        )
        cur = conn.execute(
            """INSERT INTO alias_changes
               (object_id, alias_text, action, confirmed_at, confirmed_by,
                withdrawn, source_change_id)
               VALUES (?, ?, 'withdraw', ?, ?, 1, ?)""",
            (object_id, alias_text, confirmed_at, confirmed_by, source_change_id),
        )
        return int(cur.lastrowid)


def _plus_days(ts: str, days: int):
    for fmt in (TS_FORMAT, MINUTE_FORMAT):
        try:
            when = datetime.strptime(ts, fmt)
        except ValueError:
            continue
        return (when + timedelta(days=days)).strftime(fmt)
    return None


def _require_int(value, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是整数：{value!r}")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} 必须是整数：{value!r}") from None


def add_medication(
    conn,
    medicine_name,
    prescription_text,
    dose_time,
    confirmed_at,
    confirmed_by,
    next_review_at=None,
) -> int:
    """登记一条用药提醒。药名、处方、服药时间缺一不入库。

    默认下次梳理时间是确认后 7 天；调用方也可以直接给 `next_review_at`。
    这里只记清单，不判断吃没吃（taken 由 `mark_medication_taken` 单独写）。
    """
    medicine_name = _require_text(medicine_name, "medicine_name")
    prescription_text = _require_text(prescription_text, "prescription_text")
    dose_time = _require_text(dose_time, "dose_time")
    confirmed_at = _check_ts(confirmed_at, "confirmed_at", allow_minute=True)
    confirmed_by = _require_text(confirmed_by, "confirmed_by")
    if next_review_at is None:
        next_review_at = _plus_days(confirmed_at, 7)
    else:
        next_review_at = _check_ts(next_review_at, "next_review_at", allow_minute=True)
    cur = conn.execute(
        """INSERT INTO medication_watchlist
           (medicine_name, prescription_text, dose_time, confirmed_at, confirmed_by,
            last_review_at, next_review_at, taken, taken_source, taken_at)
           VALUES (?, ?, ?, ?, ?, NULL, ?, 0, NULL, NULL)""",
        (
            medicine_name,
            prescription_text,
            dose_time,
            confirmed_at,
            confirmed_by,
            next_review_at,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def list_medications(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM medication_watchlist ORDER BY watch_id"
    ).fetchall()
    return [dict(row) for row in rows]


def medications_due(conn, now) -> list[dict]:
    """该回头梳理的用药条目：next_review_at 已到点或过期。"""
    now = _check_ts(now, "now", allow_minute=True)
    rows = conn.execute(
        """SELECT * FROM medication_watchlist
           WHERE next_review_at IS NOT NULL AND next_review_at <= ?
           ORDER BY next_review_at, watch_id""",
        (now,),
    ).fetchall()
    return [dict(row) for row in rows]


def mark_medication_review(conn, watch_id, reviewed_at, next_review_at) -> None:
    """记一次梳理：只改 last_review_at 和下次梳理时间，不动 taken。"""
    watch_id = _require_int(watch_id, "watch_id")
    reviewed_at = _check_ts(reviewed_at, "reviewed_at", allow_minute=True)
    next_review_at = _check_ts(next_review_at, "next_review_at", allow_minute=True)
    with _tx(conn):
        cur = conn.execute(
            """UPDATE medication_watchlist
               SET last_review_at = ?, next_review_at = ?
               WHERE watch_id = ?""",
            (reviewed_at, next_review_at, watch_id),
        )
        if cur.rowcount == 0:
            raise ValueError(f"没有这条用药记录：{watch_id}")


def mark_medication_taken(conn, watch_id, source, taken_at) -> None:
    """记录一次“本人说已经吃了”。

    唯一允许的来源是 `self_report`。摄像头事件、磁簧开合、计划完成都不能
    调用本函数把 taken 置 1（J 节点约定：开合与画面推不出吃没吃）。
    """
    watch_id = _require_int(watch_id, "watch_id")
    if source != "self_report":
        raise ValueError(
            f"taken 只能由 self_report 置位，拒绝来源：{source!r}"
        )
    taken_at = _check_ts(taken_at, "taken_at", allow_minute=True)
    with _tx(conn):
        cur = conn.execute(
            """UPDATE medication_watchlist
               SET taken = 1, taken_source = ?, taken_at = ?
               WHERE watch_id = ?""",
            (source, taken_at, watch_id),
        )
        if cur.rowcount == 0:
            raise ValueError(f"没有这条用药记录：{watch_id}")


def _parse_reed_topic(topic) -> tuple[str, str, str]:
    if not isinstance(topic, str):
        raise ValueError(f"topic 必须是字符串：{topic!r}")
    parts = topic.split("/")
    if len(parts) != REED_TOPIC_PARTS:
        raise ValueError(
            f"topic 必须是 home/{{room}}/{{device}}/{{state}} 四段：{topic!r}"
        )
    if parts[0] != REED_TOPIC_PREFIX:
        raise ValueError(f"topic 第一段必须是 home：{topic!r}")
    room, device, state = parts[1], parts[2], parts[3]
    for name, value in (("room", room), ("device", device), ("state", state)):
        if not value or value != value.strip():
            raise ValueError(f"topic 的 {name} 段必须非空且不带首尾空白：{topic!r}")
    if state not in REED_STATES:
        raise ValueError(f"state 只接受 open/closed：{state!r}")
    return room, device, state


def accept_reed(conn, topic, qos, payload, ts) -> int:
    """校验一条磁簧开合消息并追加到 `open_close_events`，返回行 id。

    J02 默认不启用；这里只做记忆层的合法性校验与落库，不订阅 MQTT、不接硬件，
    也不碰 events/object_states/plans/positions（开合推不出物品在哪、也推不出吃没吃）。

    不做去重：MQTT 可能重复投递，本表一行只代表“收到一条合法消息”，
    **行数不能当成开合次数**（计划书明确禁止按行数计数）。将来若要按
    (topic, state, ts) 去重，必须另立字段并先说明这一项未定，不能直接改本表语义。
    """
    room, device, state = _parse_reed_topic(topic)
    if type(qos) is not int or qos != REED_QOS:
        raise ValueError(f"qos 必须是整数 1：{qos!r}")
    if not isinstance(payload, str) or payload != state:
        raise ValueError(f"payload 必须与 topic 末段的 state 一致（{state!r}）：{payload!r}")
    ts = _check_ts(ts, "ts")
    with _tx(conn):
        cur = conn.execute(
            """INSERT INTO open_close_events (ts, room, device, state, topic)
               VALUES (?, ?, ?, ?, ?)""",
            (ts, room, device, state, topic),
        )
    return int(cur.lastrowid)


def snapshot(conn) -> dict:
    def rows(sql):
        return [dict(row) for row in conn.execute(sql)]

    return {
        "events": rows(
            """SELECT id, ts, object_id, instance_id, slot_id, action, source,
                      confidence, cam_id, evidence_path, created_at
               FROM events ORDER BY id"""
        ),
        "object_states": rows(
            f"SELECT {', '.join(STATE_COLUMNS)} FROM object_states "
            "ORDER BY object_id, instance_id"
        ),
        "plans": rows(
            "SELECT id, title, due_ts, done, done_source, confirm_ts FROM plans ORDER BY id"
        ),
        "session": rows("SELECT key, value FROM session ORDER BY key"),
        "recall_log": rows(
            "SELECT id, ts, question, path, object_id FROM recall_log ORDER BY id"
        ),
        "speech_confirms": rows(
            "SELECT * FROM speech_confirms ORDER BY confirm_id"
        ),
        "alias_changes": rows("SELECT * FROM alias_changes ORDER BY change_id"),
        "medication_watchlist": rows(
            "SELECT * FROM medication_watchlist ORDER BY watch_id"
        ),
        "open_close_events": rows(
            "SELECT id, ts, room, device, state, topic "
            "FROM open_close_events ORDER BY id"
        ),
        "recall_vectors": rows(
            "SELECT * FROM recall_vectors ORDER BY vector_id"
        ),
        "positions": rows("SELECT * FROM positions ORDER BY slot_id"),
    }


def get_value(conn, key):
    row = conn.execute("SELECT value FROM session WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def set_value(conn, key, value):
    conn.execute(
        """INSERT INTO session (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, value),
    )
    conn.commit()


def log_recall(conn, question, path, object_id=None, ts=None):
    """节点 H2 的路径日志：精确命中还是向量召回。验收时两种路径分开计数。"""
    ts = ts or now_ts()
    conn.execute(
        "INSERT INTO recall_log (ts, question, path, object_id) VALUES (?, ?, ?, ?)",
        (ts, question, path, object_id),
    )
    conn.commit()


def add_plan(conn, title, due_ts):
    cur = conn.execute(
        "INSERT INTO plans (title, due_ts) VALUES (?, ?)", (title, due_ts)
    )
    conn.commit()
    return int(cur.lastrowid)


def confirm_plan(conn, plan_id, ts):
    conn.execute(
        """UPDATE plans
           SET done = 1, done_source = 'self_report', confirm_ts = ?
           WHERE id = ?""",
        (ts, plan_id),
    )
    conn.commit()


def list_plans(conn):
    rows = conn.execute("SELECT * FROM plans ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def due_plans(conn, now_ts):
    """到点且尚未口述确认的计划。时间戳用同一套 ISO 字符串比较。"""
    rows = conn.execute(
        """SELECT * FROM plans
           WHERE done = 0 AND due_ts IS NOT NULL AND due_ts <= ?
           ORDER BY due_ts, id""",
        (now_ts,),
    ).fetchall()
    return [dict(row) for row in rows]


def _connected_db_path(conn) -> str:
    for row in conn.execute("PRAGMA database_list"):
        name = row["name"] if isinstance(row, sqlite3.Row) else row[1]
        if name == "main":
            return (row["file"] if isinstance(row, sqlite3.Row) else row[2]) or ""
    return ""


def _is_current_state_event(conn, event_row) -> bool:
    """判断指定事件是否正是 object_states 中该分记视觉侧或口述侧的当前状态。"""
    state = get_state(conn, event_row["object_id"], event_row["instance_id"])
    if state is None:
        return False
    if event_row["source"] == "visual":
        return (
            state.get("ts_visual") == event_row["ts"]
            and state.get("action_visual") == event_row["action"]
            and (state.get("slot_id_visual") or "") == (event_row["slot_id"] or "")
        )
    return (
        state.get("ts_speech") == minute_ts(event_row["ts"])
        and state.get("action_speech") == event_row["action"]
        and (state.get("slot_id_speech") or "") == (event_row["slot_id"] or "")
    )


def _recompute_state_side(conn, object_id: str, instance_id: int, source: str, updated_at: str) -> None:
    """在指定删除已获再次确认后，按剩余事件重算该分记对应一侧的状态；两侧皆空则删行。"""
    latest = conn.execute(
        """SELECT * FROM events
           WHERE object_id = ? AND instance_id = ? AND source = ?
           ORDER BY id DESC LIMIT 1""",
        (object_id, instance_id, source),
    ).fetchone()
    if source == "visual":
        if latest is None:
            conn.execute(
                """UPDATE object_states
                   SET slot_id_visual = NULL, action_visual = NULL, ts_visual = NULL,
                       confidence_visual = NULL, evidence_path = NULL, updated_at = ?
                   WHERE object_id = ? AND instance_id = ?""",
                (updated_at, object_id, instance_id),
            )
        else:
            photo_row = conn.execute(
                """SELECT evidence_path FROM events
                   WHERE object_id = ? AND instance_id = ? AND source = 'visual'
                     AND evidence_path IS NOT NULL AND evidence_path != ''
                   ORDER BY id DESC LIMIT 1""",
                (object_id, instance_id),
            ).fetchone()
            ev_path = photo_row["evidence_path"] if photo_row is not None else None
            conn.execute(
                """UPDATE object_states
                   SET slot_id_visual = ?, action_visual = ?, ts_visual = ?,
                       confidence_visual = ?, evidence_path = ?, updated_at = ?
                   WHERE object_id = ? AND instance_id = ?""",
                (
                    latest["slot_id"],
                    latest["action"],
                    latest["ts"],
                    latest["confidence"],
                    ev_path,
                    updated_at,
                    object_id,
                    instance_id,
                ),
            )
    else:
        if latest is None:
            conn.execute(
                """UPDATE object_states
                   SET slot_id_speech = NULL, action_speech = NULL, ts_speech = NULL,
                       utterance = NULL, updated_at = ?
                   WHERE object_id = ? AND instance_id = ?""",
                (updated_at, object_id, instance_id),
            )
        else:
            confirm = conn.execute(
                "SELECT utterance FROM speech_confirms WHERE event_id = ? ORDER BY confirm_id DESC LIMIT 1",
                (latest["id"],),
            ).fetchone()
            utterance = confirm["utterance"] if confirm is not None else ""
            conn.execute(
                """UPDATE object_states
                   SET slot_id_speech = ?, action_speech = ?, ts_speech = ?,
                       utterance = ?, updated_at = ?
                   WHERE object_id = ? AND instance_id = ?""",
                (
                    latest["slot_id"],
                    latest["action"],
                    minute_ts(latest["ts"]),
                    utterance,
                    updated_at,
                    object_id,
                    instance_id,
                ),
            )
    state = get_state(conn, object_id, instance_id)
    if state and not state.get("action_visual") and not state.get("action_speech"):
        conn.execute(
            "DELETE FROM object_states WHERE object_id = ? AND instance_id = ?",
            (object_id, instance_id),
        )


def delete_event_user_specified(
    conn,
    event_id: int,
    *,
    confirm_current_state: bool = False,
    deleted_at: str | None = None,
) -> int:
    """老人指定删除某一条事件（第 9 章 / 附录 C `event_deletions`，reason='user_specified'）。

    - 只允许在隔离库或内存库上执行，绝不触碰真实 `data/memory.db`；
    - 一次只删这一条事件，不牵连其他物品，也不动 `medication_watchlist`；
    - 若当前状态正是这一条，`confirm_current_state=False` 时抛
      `CurrentStateConfirmationRequired`，未再确认不得改掉当前状态；
    - 删除的同时写入 `event_deletions`（reason='user_specified'），返回 deletion_id。
    """
    from isolation import assert_isolated

    db_path = _connected_db_path(conn)
    if db_path:
        assert_isolated(db_path)

    event_id = _require_int(event_id, "event_id")
    deleted_at = _check_ts(deleted_at or now_ts(), "deleted_at")
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise ValueError(f"没有这条事件：{event_id}")
    hits_current = _is_current_state_event(conn, row)
    if hits_current and not confirm_current_state:
        raise CurrentStateConfirmationRequired(
            f"事件 #{event_id} 正是 {row['object_id']}（分记 {row['instance_id']}）的当前状态，"
            "须再次确认后才可删除并改动当前状态。"
        )
    with _tx(conn):
        conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
        if _table_exists(conn, "recall_vectors"):
            conn.execute(
                "DELETE FROM recall_vectors WHERE kind = 'event' AND event_id = ?",
                (event_id,),
            )
        if hits_current:
            _recompute_state_side(
                conn, row["object_id"], int(row["instance_id"]), row["source"], deleted_at
            )
        cur = conn.execute(
            """INSERT INTO event_deletions
               (event_id, object_id, instance_id, event_ts, reason, deleted_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                event_id,
                row["object_id"],
                int(row["instance_id"]),
                row["ts"],
                "user_specified",
                deleted_at,
            ),
        )
    return int(cur.lastrowid)


def auto_forget_events(
    conn,
    *,
    max_age_days: int | None = None,
    max_rows: int | None = None,
    keep_current_state: bool = True,
    confirmed_policy: bool = False,
    now: str | None = None,
) -> list[int]:
    """按天或按条自动遗忘很久以前的旧事件（第 9 章 / 附录 C，reason='auto_forget'）。

    本函数**不是** 2026-11-29 12:12 的视觉 72 小时替换删除（Q-DEL-1 仍未定）。
    - 用户未确认天数/条数规则（confirmed_policy=False）时一律拒绝执行；
    - 强制隔离守卫：仅允许在隔离库或内存库上演练，不得改写生产库；
    - 默认保留支撑当前状态的那一行事件，不删 `object_states`、不动 `medication_watchlist`；
    - 每删一行写一条 `event_deletions`（reason='auto_forget'），返回 deletion_id 列表。
    """
    from isolation import assert_isolated

    db_path = _connected_db_path(conn)
    if db_path:
        assert_isolated(db_path)

    if not confirmed_policy:
        raise ValueError("自动遗忘规则（天数或条数）尚未经用户确认，不得执行自动遗忘。")
    if max_age_days is None and max_rows is None:
        raise ValueError("max_age_days 与 max_rows 至少指定一项。")
    if max_age_days is not None and (isinstance(max_age_days, bool) or int(max_age_days) < 0):
        raise ValueError(f"max_age_days 必须是非负整数：{max_age_days!r}")
    if max_rows is not None and (isinstance(max_rows, bool) or int(max_rows) < 1):
        raise ValueError(f"max_rows 必须是正整数：{max_rows!r}")

    now_str = _check_ts(now or now_ts(), "now")
    cutoff = None
    if max_age_days is not None:
        cutoff = (datetime.strptime(now_str, TS_FORMAT) - timedelta(days=int(max_age_days))).strftime(
            TS_FORMAT
        )

    rows = conn.execute("SELECT * FROM events ORDER BY ts ASC, id ASC").fetchall()
    candidates = []
    for row in rows:
        if cutoff is not None and row["ts"] > cutoff:
            continue
        if keep_current_state and _is_current_state_event(conn, row):
            continue
        candidates.append(row)
        if max_rows is not None and len(candidates) >= int(max_rows):
            break

    deletion_ids: list[int] = []
    if not candidates:
        return deletion_ids

    with _tx(conn):
        for row in candidates:
            conn.execute("DELETE FROM events WHERE id = ?", (row["id"],))
            if _table_exists(conn, "recall_vectors"):
                conn.execute(
                    "DELETE FROM recall_vectors WHERE kind = 'event' AND event_id = ?",
                    (row["id"],),
                )
            cur = conn.execute(
                """INSERT INTO event_deletions
                   (event_id, object_id, instance_id, event_ts, reason, deleted_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    int(row["id"]),
                    row["object_id"],
                    int(row["instance_id"]),
                    row["ts"],
                    "auto_forget",
                    now_str,
                ),
            )
            deletion_ids.append(int(cur.lastrowid))
    return deletion_ids


def clear_all_for_tests(conn, evidence_dir) -> None:
    """清空当前隔离库的测试数据与这一轮证据目录。

    真实库和真实证据目录一律拒绝。用药清单、位置表、删除日志不清
    （用药不并入清除；位置是配置；删除日志是审计）。磁簧开合记录本轮
    也不随清除删除，但这一项仍 Q10 未定，不写成已定案的对外语义。
    清除成功后推进 `PRAGMA user_version`（清除代次 + 1），使旧批事件无法写回（G-08）。
    """
    from isolation import assert_isolated

    db_path = _connected_db_path(conn)
    if db_path:  # :memory: 没有文件路径，天然隔离
        assert_isolated(db_path)
    evidence = None if evidence_dir is None else assert_isolated(evidence_dir)

    next_epoch = get_clear_epoch(conn) + 1
    with _tx(conn):
        for table in CLEAR_TABLES:
            if _table_exists(conn, table):
                conn.execute(f"DELETE FROM {table}")
        conn.execute(f"PRAGMA user_version = {next_epoch}")

    # 向量表由 vec_memory 维护；没有装 sqlite-vec 时静默跳过。
    try:
        from vec_memory import clear_vectors

        clear_vectors(conn)
    except Exception:
        pass

    if evidence is not None:
        for path in sorted(evidence.glob("*.jpg")):
            path.unlink()
        for pattern in ("*.wav", "voice_roundtrip.db", "voice_roundtrip.db-wal", "voice_roundtrip.db-shm"):
            for path in sorted(evidence.glob(pattern)):
                if path.is_file():
                    path.unlink()
        # 隔离运行根目录里的语音往返库与临时音频一并清理（不碰当前主库文件）
        run_root = evidence.parent
        if run_root.exists() and run_root != evidence:
            for pattern in ("*.wav", "voice_roundtrip.db", "voice_roundtrip.db-wal", "voice_roundtrip.db-shm"):
                for path in sorted(run_root.glob(pattern)):
                    if path.is_file() and (not db_path or path.resolve() != Path(db_path).resolve()):
                        path.unlink()


def delete_all(conn, evidence_dir) -> None:
    """v1 兼容入口。现在只允许对隔离库与隔离证据目录调用。"""
    clear_all_for_tests(conn, evidence_dir)


def purge_evidence(evidence_dir, hours=72, now=None):
    """12:12 自动删除规则（Q-DEL-1）还没定案，本轮不实现按超时删照片。

    保留这个名字只为导入兼容。真实证据目录连调用都会被隔离守卫挡住。
    """
    from isolation import assert_isolated

    assert_isolated(evidence_dir)
    raise NotImplementedError(
        "12:12 自动删除规则（Q-DEL-1）未定；本轮不实现按超时删证据照片。"
    )