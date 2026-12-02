"""位置表与 positions.yaml 的同步、对照与细位置回写。

同一个位置在 `config/positions.yaml` 和数据库 `positions` 表里各存一份，字段名
一套（见《计划书-锁定表》表 36）。文件是登记入口；库里的是运行时要用的副本。
两边不一致时绝不静默覆盖：`compare()` 把差异列出来，交给人工或验收脚本判断。

细位置（"鞋柜第二层"）由界面确认后写入：先写库，再写回文件；任何一侧失败都
抛错并说明两处可能不一致。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import yaml

ROOT = _REPO_ROOT
POSITIONS_FILE = ROOT / "config" / "positions.yaml"

FIELDS = (
    "slot_id",
    "cam_id",
    "area_name",
    "install_corner",
    "install_height_m",
    "tilt_deg",
    "coverage_note",
    "install_photo_path",
    "answer_place_name",
    "fine_location_text",
    "fine_location_confirmed_at",
    "fine_location_confirmed_by",
)
REAL_FIELDS = frozenset({"install_height_m", "tilt_deg"})
FINE_FIELDS = (
    "fine_location_text",
    "fine_location_confirmed_at",
    "fine_location_confirmed_by",
)

POSITIONS_SQL = """
CREATE TABLE IF NOT EXISTS positions (
  slot_id TEXT PRIMARY KEY,
  cam_id TEXT,
  area_name TEXT,
  install_corner TEXT,
  install_height_m REAL,
  tilt_deg REAL,
  coverage_note TEXT,
  install_photo_path TEXT,
  answer_place_name TEXT,
  fine_location_text TEXT,
  fine_location_confirmed_at TEXT,
  fine_location_confirmed_by TEXT
)
"""

TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
MINUTE_FORMAT = "%Y-%m-%dT%H:%M"

_ITEM_RE = re.compile(r"^(\s*)-\s+slot_id:\s*(?P<value>.+?)\s*$")
_KEY_RE = re.compile(r"^(\s*)([A-Za-z_][0-9A-Za-z_]*):")


class PositionSyncError(RuntimeError):
    """库和文件只写成功了一侧，需要人工核对。"""


def _norm_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _norm_real(value):
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"位置字段需要实数，收到 {value!r}") from None


def _check_timestamp(value, field: str) -> str:
    text = str(value or "")
    for fmt in (TS_FORMAT, MINUTE_FORMAT):
        try:
            datetime.strptime(text, fmt)
            return text
        except ValueError:
            continue
    raise ValueError(
        f"{field} 必须是 YYYY-MM-DDTHH:MM:SS 或 YYYY-MM-DDTHH:MM：{value!r}"
    )


def _row_from_mapping(raw: dict, index: int, path: Path) -> dict:
    slot_id = _norm_text(raw.get("slot_id"))
    if not slot_id:
        raise ValueError(f"位置文件 {path} 第 {index} 条缺 slot_id")
    row = {}
    for field in FIELDS:
        value = raw.get(field)
        if field == "slot_id":
            row[field] = slot_id
        elif field in REAL_FIELDS:
            row[field] = _norm_real(value)
        else:
            row[field] = _norm_text(value)
    return row


def load_file(path=None) -> list[dict]:
    """读位置文件，返回 12 个字段齐全的字典列表（值已规范化）。"""
    path = Path(path or POSITIONS_FILE)
    try:
        with path.open(encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
    except FileNotFoundError:
        raise FileNotFoundError(f"位置文件不存在：{path}") from None

    if raw is None:
        rows = []
    elif isinstance(raw, list):
        rows = raw
    elif isinstance(raw, dict) and "positions" in raw:
        rows = raw["positions"] or []
    elif isinstance(raw, dict) and all(isinstance(item, dict) for item in raw.values()):
        # 也接受 {slot_id: {cam_id: ...}} 的写法，便于手写小文件。
        rows = [{"slot_id": key, **value} for key, value in raw.items()]
    else:
        raise ValueError(f"位置文件 {path} 的结构不对：需要 positions 列表")

    if not isinstance(rows, list):
        raise ValueError(f"位置文件 {path} 的 positions 必须是列表")

    result = []
    seen = set()
    for index, raw_row in enumerate(rows, 1):
        if not isinstance(raw_row, dict):
            raise ValueError(f"位置文件 {path} 第 {index} 条不是映射")
        row = _row_from_mapping(raw_row, index, path)
        if row["slot_id"] in seen:
            raise ValueError(f"位置文件 {path} 里 slot_id 重复：{row['slot_id']}")
        seen.add(row["slot_id"])
        result.append(row)
    return result


def ensure_table(conn) -> None:
    """建 positions 表；旧表缺列时补列（不删列、不搬数据）。"""
    conn.execute(POSITIONS_SQL)
    existing = {row[1] for row in conn.execute("PRAGMA table_info(positions)")}
    for field in FIELDS:
        if field in existing:
            continue
        kind = "REAL" if field in REAL_FIELDS else "TEXT"
        conn.execute(f"ALTER TABLE positions ADD COLUMN {field} {kind}")


@contextmanager
def _tx(conn):
    if conn.in_transaction:
        conn.execute("SAVEPOINT positions_write")
        try:
            yield
        except Exception:
            conn.execute("ROLLBACK TO positions_write")
            conn.execute("RELEASE positions_write")
            raise
        else:
            conn.execute("RELEASE positions_write")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


def _same_value(field: str, left, right) -> bool:
    if field in REAL_FIELDS:
        if left is None and right is None:
            return True
        if left is None or right is None:
            return False
        return abs(float(left) - float(right)) < 1e-9
    return _norm_text(left) == _norm_text(right)


def sync_from_file(conn, path=None) -> int:
    """以文件为准写库，返回写入/更新的行数。库中多出来的行不删除。"""
    rows = load_file(path)
    ensure_table(conn)
    written = 0
    with _tx(conn):
        for row in rows:
            slot_id = row["slot_id"]
            existing = conn.execute(
                "SELECT * FROM positions WHERE slot_id = ?", (slot_id,)
            ).fetchone()
            if existing is None:
                placeholders = ", ".join("?" for _ in FIELDS)
                conn.execute(
                    f"INSERT INTO positions ({', '.join(FIELDS)}) VALUES ({placeholders})",
                    tuple(row[field] for field in FIELDS),
                )
                written += 1
                continue
            changes = {}
            for field in FIELDS:
                if field == "slot_id":
                    continue
                file_value = row[field]
                db_value = existing[field]
                # 文件里留空的细位置视为“还没登记”，不抹掉库里已确认的值。
                if (
                    field in FINE_FIELDS
                    and not _norm_text(file_value)
                    and _norm_text(db_value)
                ):
                    print(
                        f"位置 {slot_id} 的 {field} 在文件里为空，保留库中已确认的值。"
                        " 两处不一致，请人工核对。",
                        file=sys.stderr,
                    )
                    continue
                if not _same_value(field, file_value, db_value):
                    changes[field] = file_value
            if changes:
                assignments = ", ".join(f"{field} = ?" for field in changes)
                conn.execute(
                    f"UPDATE positions SET {assignments} WHERE slot_id = ?",
                    (*changes.values(), slot_id),
                )
                written += 1
    return written


def compare(conn, path=None) -> list[str]:
    """对照文件与库，返回差异说明；空列表表示一致。"""
    try:
        rows = load_file(path)
    except FileNotFoundError as exc:
        return [str(exc)]
    except ValueError as exc:
        return [f"位置文件无法读取：{exc}"]

    ensure_table(conn)
    db_rows = {
        row["slot_id"]: dict(row)
        for row in conn.execute("SELECT * FROM positions")
    }
    problems = []
    for row in rows:
        slot_id = row["slot_id"]
        if slot_id not in db_rows:
            problems.append(f"库里没有位置 {slot_id}")
            continue
        for field in FIELDS:
            if field == "slot_id":
                continue
            if not _same_value(field, row[field], db_rows[slot_id][field]):
                problems.append(
                    f"位置 {slot_id} 的 {field} 不一致："
                    f"文件={row[field]!r} 库={db_rows[slot_id][field]!r}"
                )
    for slot_id in sorted(set(db_rows) - {row["slot_id"] for row in rows}):
        problems.append(f"库里有位置文件没有的条目 {slot_id}")
    return problems


def _scalar_text(text: str) -> str:
    text = text.strip()
    if text[:1] in ("'", '"'):
        quote = text[0]
        end = text.find(quote, 1)
        if end != -1:
            return text[1:end]
    for marker in (" #", "\t#"):
        if marker in text:
            text = text.split(marker, 1)[0]
    return text.strip()


def _find_item(lines: list[str], slot_id: str):
    """在 YAML 文本里定位 `- slot_id: ...` 这一条，返回 (起始行, 结束行, 缩进)。"""
    for index, line in enumerate(lines):
        match = _ITEM_RE.match(line)
        if match is None or _scalar_text(match.group("value")) != slot_id:
            continue
        indent = len(match.group(1))
        end = index + 1
        while end < len(lines):
            current = lines[end]
            stripped = current.strip()
            if not stripped:
                end += 1
                continue
            current_indent = len(current) - len(current.lstrip(" "))
            if current_indent <= indent:
                break
            end += 1
        return index, end, indent
    return None, None, None


def _yaml_line(key: str, value, indent: int) -> str:
    dumped = yaml.safe_dump(
        {key: value},
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).rstrip("\n")
    pad = " " * indent
    return "\n".join(pad + part if part else part for part in dumped.splitlines())


def _rewrite_fine_location(path: Path, slot_id: str, values: dict) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    start, end, item_indent = _find_item(lines, slot_id)
    if start is None:
        raise ValueError(f"位置文件 {path} 里找不到 slot_id={slot_id} 的条目")

    key_indent = item_indent + 2
    for line in lines[start + 1 : end]:
        match = _KEY_RE.match(line)
        if match is not None:
            key_indent = len(match.group(1))
            break

    for field, value in values.items():
        new_line = _yaml_line(field, value, key_indent)
        replaced = False
        for offset in range(start, end):
            match = _KEY_RE.match(lines[offset])
            if match is not None and match.group(2) == field:
                lines[offset] = new_line
                replaced = True
                break
        if not replaced:
            lines.insert(end, new_line)
            end += 1

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def update_fine_location(
    conn, slot_id, text, confirmed_at, confirmed_by, path=None
) -> None:
    """细位置三项一起写：先写库，再写回位置文件。

    三项缺一就拒绝；任一侧失败抛错并说明两处可能不一致。
    """
    slot_id = _norm_text(slot_id)
    values = {
        "fine_location_text": _norm_text(text),
        "fine_location_confirmed_at": _check_timestamp(confirmed_at, "confirmed_at"),
        "fine_location_confirmed_by": _norm_text(confirmed_by),
    }
    missing = [field for field, value in values.items() if not value]
    if not slot_id:
        missing.insert(0, "slot_id")
    if missing:
        raise ValueError(
            "细位置三项（位置内容、确认时间、确认人）必须同时给出；缺少："
            + "、".join(missing)
        )

    path = Path(path or POSITIONS_FILE)
    # 先在文件里确认这一条存在且能改，避免库写了文件却写不了。
    lines = path.read_text(encoding="utf-8").splitlines()
    start, _, _ = _find_item(lines, slot_id)
    if start is None:
        raise ValueError(f"位置文件 {path} 里找不到 slot_id={slot_id} 的条目")
    if slot_id not in {row["slot_id"] for row in load_file(path)}:
        raise ValueError(f"位置文件 {path} 里读不到 slot_id={slot_id}")

    ensure_table(conn)
    with _tx(conn):
        cur = conn.execute(
            """UPDATE positions
               SET fine_location_text = ?, fine_location_confirmed_at = ?,
                   fine_location_confirmed_by = ?
               WHERE slot_id = ?""",
            (
                values["fine_location_text"],
                values["fine_location_confirmed_at"],
                values["fine_location_confirmed_by"],
                slot_id,
            ),
        )
        if cur.rowcount == 0:
            raise ValueError(f"库里没有位置 {slot_id}，先 sync_from_file 再写细位置")

    try:
        _rewrite_fine_location(path, slot_id, values)
        saved = {row["slot_id"]: row for row in load_file(path)}.get(slot_id)
        if saved is None or any(
            saved[field] != value for field, value in values.items()
        ):
            raise ValueError("写回后从文件里读不到刚写入的细位置")
    except Exception as exc:
        raise PositionSyncError(
            f"细位置已写入数据库，但写回 {path} 失败：{exc}；两处可能不一致，请人工核对。"
        ) from exc