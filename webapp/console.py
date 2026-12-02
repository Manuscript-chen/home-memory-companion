"""本机可视化控制台的数据层（T23）。

这里只做三件事：读只读 SQLite、读 ``config/`` 下的 YAML、给页面组装 JSON。
没有写库语句、没有写配置文件、没有 RTSP 账号回显。

设计约束：

- 摄像头配置里的 ``rtsp_main`` / ``rtsp_sub`` 含账号密码，只在本模块内部用于
  抓帧；对外一律经 :func:`mask_rtsp` 去掉 userinfo，错误信息也会二次清洗。
- 摄像头状态只有 ``placeholder / offline / ready`` 三种。``ready`` 只表示
  “已填非占位账号、可以尝试抓帧”，不代表在线；本模块从不返回假画面。
- 证据图片只以元数据 + URL 暴露；文件解析后必须仍在允许根内。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

try:  # Windows 缺少 tzdata 时退回固定 +08:00。
    from zoneinfo import ZoneInfo

    SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 仅缺 tzdata 的环境
    SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")

IMAGE_SUFFIXES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
PLACEHOLDER_TOKENS = {"user", "pass", "password", "demo", "placeholder", "example"}
EXPECTED_V2_TABLES = (
    "positions",
    "medication_watchlist",
    "open_close_events",
    "event_deletions",
    "recall_vectors",
    "speech_confirms",
    "alias_changes",
)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ApiError(Exception):
    """带 HTTP 状态与稳定错误码的 API 异常。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return ""


def _is_relative(candidate: Path, root: Path) -> bool:
    try:
        return candidate.is_relative_to(root)
    except ValueError:  # pragma: no cover - 仅防御旧版 Python
        return False


def _load_yaml(path: Path):
    """返回 (data, error)。error 只给类型名，不回显文件内容。"""
    if not path.is_file():
        return None, "配置文件不存在"
    try:
        import yaml
    except ImportError:
        return None, "缺少 PyYAML，无法读取配置"
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except Exception as exc:  # noqa: BLE001 - 只暴露异常类型
        return None, f"配置解析失败（{type(exc).__name__}）"
    if not isinstance(data, dict):
        return None, "配置顶层不是映射"
    return data, ""


def _mask_userinfo(raw: str) -> tuple[str, bool, bool]:
    """返回 (脱敏 URL, 是否占位账号, 是否可解析)。"""
    text = (raw or "").strip()
    if not text:
        return "—", True, False
    try:
        parts = urlsplit(text)
    except ValueError:
        return "（格式无法解析）", False, False
    userinfo = parts.username or ""
    password = parts.password or ""
    lower = f"{userinfo}:{password}".lower()
    placeholder = any(token in lower for token in PLACEHOLDER_TOKENS)
    if not userinfo and "user:pass" in text.lower():
        placeholder = True
    host = parts.hostname or ""
    if not parts.scheme or not host:
        return "（格式无法解析）", placeholder, False
    netloc = host
    try:
        if parts.port:
            netloc = f"{host}:{parts.port}"
    except ValueError:
        return "（格式无法解析）", placeholder, False
    path = parts.path or ""
    masked = f"{parts.scheme}://{netloc}{path}"
    return masked, placeholder, True


def mask_rtsp(raw: str) -> str:
    """对外只暴露协议、主机、端口、路径；账号密码一律丢弃。"""
    return _mask_userinfo(raw)[0]


def _sanitize_message(text: str, camera: dict) -> str:
    """从抓帧错误里拿掉账号、密码、完整 RTSP URL。"""
    cleaned = str(text or "")
    raw_urls = [
        camera.get("_rtsp_raw", ""),
        camera.get("_rtsp_sub_raw", ""),
        camera.get("_rtsp_main_raw", ""),
    ]
    for raw in raw_urls:
        if raw:
            cleaned = cleaned.replace(raw, "rtsp://***")
    for key in ("_user", "_password"):
        value = camera.get(key)
        if value:
            cleaned = cleaned.replace(value, "***")
    cleaned = re.sub(r"rtsp://[^\s@/]+@", "rtsp://***@", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[-280:]


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _table_names(conn) -> list[str]:
    return [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
    ]


def _table_count(conn, name: str):
    try:
        return int(conn.execute(f'SELECT COUNT(*) FROM "{name.replace(chr(34), chr(34) * 2)}"').fetchone()[0]), ""
    except Exception:  # noqa: BLE001 - 虚拟表缺扩展时不让 JSON 崩
        return None, "缺少 SQLite 扩展，无法统计"


def _columns(conn, name: str):
    try:
        rows = conn.execute(
            f'PRAGMA table_info("{name.replace(chr(34), chr(34) * 2)}")'
        ).fetchall()
    except Exception:  # noqa: BLE001
        return [], "列信息不可用"
    return (
        [
            {
                "cid": row[0],
                "name": row[1],
                "type": row[2],
                "notnull": row[3],
                "default": row[4],
                "pk": row[5],
            }
            for row in rows
        ],
        "",
    )


def _row_dict(row) -> dict:
    return {key: row[key] for key in row.keys()}


def _state_value(row: dict, *keys, default=None):
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return default


# ---------------------------------------------------------------------------
# 配置：摄像头与词表
# ---------------------------------------------------------------------------


def load_cameras(root) -> dict:
    root_path = Path(root)
    path = root_path / "config" / "sites.yaml"
    data, error = _load_yaml(path)
    cameras: list[dict] = []
    if data is not None:
        raw_cameras = data.get("cameras")
        if not isinstance(raw_cameras, list):
            error = "sites.yaml 缺少 cameras 列表"
        else:
            for item in raw_cameras:
                if not isinstance(item, dict):
                    continue
                cameras.append(_camera_item(item))
    return {
        "cameras": cameras,
        "config": {
            "path": "config/sites.yaml",
            "loaded": data is not None,
            "error": error,
        },
        "notes": [
            "状态只有占位 / 离线 / 就绪三种；就绪只表示可以尝试抓帧，不代表在线。",
            "页面与 JSON 不包含 RTSP 账号密码；抓帧错误也会脱敏。",
        ],
    }


def _credentials(raw: str) -> tuple[str, str]:
    if not raw:
        return "", ""
    try:
        parts = urlsplit(raw)
        return parts.username or "", parts.password or ""
    except ValueError:
        return "", ""


def _camera_item(item: dict) -> dict:
    cam_id = str(item.get("id") or "").strip()
    slot_id = str(item.get("slot_id") or "").strip()
    area = str(item.get("area_name") or "").strip()
    main_raw = str(item.get("rtsp_main") or "").strip()
    sub_raw = str(item.get("rtsp_sub") or "").strip()
    raw = main_raw or sub_raw
    masked, placeholder, parseable = _mask_userinfo(raw)
    configured = bool(raw)
    if not configured:
        status = "placeholder"
        detail = "未配置 RTSP 地址，也没有接入真实画面。"
    elif placeholder:
        status = "placeholder"
        detail = "占位账号：未配置真实账号、未接线；不显示假画面。"
    elif not parseable:
        status = "offline"
        detail = "RTSP 地址格式无法解析，不能抓帧。"
    else:
        status = "ready"
        detail = "已填非占位账号，可尝试抓帧；查看器不做在线探测，不代表已经在线。"
    labels = {
        "placeholder": "占位 · 未配置",
        "offline": "离线 · 配置不可用",
        "ready": "就绪 · 未验证在线",
    }
    objects = item.get("objects")
    if not isinstance(objects, list):
        objects = []
    return {
        "id": cam_id,
        "slot_id": slot_id,
        "area_name": area,
        "width": item.get("width"),
        "height": item.get("height"),
        "resolution": (
            f'{item.get("width")}×{item.get("height")}'
            if item.get("width") and item.get("height")
            else "—"
        ),
        "fps": item.get("fps"),
        "fov_deg": item.get("fov_deg"),
        "imgsz": item.get("imgsz"),
        "distance_near_m": item.get("distance_near_m"),
        "distance_far_m": item.get("distance_far_m"),
        "distance_label": (
            f'{item.get("distance_near_m")}–{item.get("distance_far_m")} m'
            if item.get("distance_near_m") is not None
            and item.get("distance_far_m") is not None
            else "—"
        ),
        "objects": [str(value) for value in objects],
        "status": status,
        "status_label": labels[status],
        "status_detail": detail,
        "online": None,
        "online_note": "未探测；ready 不等于在线。",
        "snapshot_available": status == "ready",
        "rtsp": {
            "configured": configured,
            "placeholder": bool(placeholder),
            "masked": masked,
        },
        # 以下下划线字段只在服务端内部使用，序列化前会剔除。
        "_rtsp_raw": raw,
        "_rtsp_sub_raw": sub_raw,
        "_rtsp_main_raw": main_raw,
        "_user": _credentials(raw)[0],
        "_password": _credentials(raw)[1],
    }


def public_camera(camera: dict) -> dict:
    return {key: value for key, value in camera.items() if not key.startswith("_")}


def _vocab(root) -> dict:
    path = Path(root) / "config" / "vocab.yaml"
    data, error = _load_yaml(path)
    objects = []
    slots = []
    if data is not None:
        for item in data.get("objects") or []:
            if isinstance(item, dict) and item.get("id"):
                objects.append(
                    {
                        "id": str(item.get("id")),
                        "prompt": str(item.get("prompt") or ""),
                        "canonical_name": str(item.get("canonical_name") or item.get("id")),
                        "aliases": [str(value) for value in (item.get("aliases") or [])],
                        "short_side_m": item.get("short_side_m"),
                    }
                )
        for item in data.get("slots") or []:
            if isinstance(item, dict) and item.get("id"):
                slots.append(
                    {
                        "id": str(item.get("id")),
                        "canonical_name": str(item.get("canonical_name") or item.get("id")),
                        "aliases": [str(value) for value in (item.get("aliases") or [])],
                    }
                )
    return {
        "path": "config/vocab.yaml",
        "loaded": data is not None,
        "error": error,
        "objects": objects,
        "slots": slots,
    }


# ---------------------------------------------------------------------------
# 证据
# ---------------------------------------------------------------------------


def _evidence_relative(raw_path, root, roots) -> str:
    """把库里的路径解析成相对 root 的 POSIX 路径；不在允许根内返回空串。"""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    root_path = Path(root).resolve()
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root_path / candidate
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return ""
    if not resolved.is_file():
        return ""
    if resolved.suffix.lower() not in IMAGE_SUFFIXES:
        return ""
    if not any(_is_relative(resolved, Path(item).resolve()) for item in roots):
        return ""
    return _rel(resolved, root_path)


def _evidence_url(rel: str) -> str:
    return "/evidence?path=" + quote(rel, safe="")


def _event_item(row, root, roots, evidence_enabled: bool) -> dict:
    data = _row_dict(row)
    raw_path = data.get("evidence_path") or ""
    rel = _evidence_relative(raw_path, root, roots) if raw_path else ""
    action = data.get("action")
    if not raw_path:
        evidence_state = "not_stored"
    elif not evidence_enabled:
        evidence_state = "disabled"
    elif not rel:
        evidence_state = "missing"
    else:
        evidence_state = "available"
    return {
        "id": data.get("id"),
        "ts": data.get("ts"),
        "object_id": data.get("object_id"),
        "instance_id": data.get("instance_id"),
        "slot_id": data.get("slot_id"),
        "action": action,
        "source": data.get("source"),
        "confidence": data.get("confidence"),
        "cam_id": data.get("cam_id"),
        "evidence_name": Path(raw_path).name if raw_path else "",
        "evidence_state": evidence_state,
        "evidence_url": _evidence_url(rel) if evidence_state == "available" else None,
        "evidence_enabled": bool(evidence_enabled),
    }


def _events_for(conn, root, roots, enabled, *, where="", args=(), limit=50, offset=0):
    if not _table_exists(conn, "events"):
        return [], 0
    cols = {col["name"] for col in _columns(conn, "events")[0]}
    order = "id" if "id" in cols else "rowid"
    sql = "SELECT * FROM events"
    if where:
        sql += " WHERE " + where
    sql += f" ORDER BY {order} DESC LIMIT ? OFFSET ?"
    rows = conn.execute(sql, tuple(args) + (limit, offset)).fetchall()
    count_sql = "SELECT COUNT(*) FROM events" + (" WHERE " + where if where else "")
    total = int(conn.execute(count_sql, tuple(args)).fetchone()[0])
    return [_event_item(row, root, roots, enabled) for row in rows], total


# ---------------------------------------------------------------------------
# 概览
# ---------------------------------------------------------------------------


def _fine_locations(conn) -> dict:
    if not _table_exists(conn, "positions"):
        return {}
    cols = {col["name"] for col in _columns(conn, "positions")[0]}
    wanted = [
        field
        for field in (
            "slot_id",
            "fine_location_text",
            "fine_location_confirmed_at",
            "fine_location_confirmed_by",
        )
        if field in cols
    ]
    if "slot_id" not in wanted:
        return {}
    rows = conn.execute(
        "SELECT " + ", ".join(f'"{field}"' for field in wanted) + " FROM positions"
    ).fetchall()
    return {row["slot_id"]: _row_dict(row) for row in rows}


def _state_items(conn) -> list[dict]:
    if not _table_exists(conn, "object_states"):
        return []
    cols = {col["name"] for col in _columns(conn, "object_states")[0]}
    order = "object_id, instance_id" if "instance_id" in cols else "object_id"
    rows = conn.execute(f"SELECT * FROM object_states ORDER BY {order}").fetchall()
    fine = _fine_locations(conn)
    items = []
    for row in rows:
        data = _row_dict(row)
        slot = _state_value(data, "slot_id_visual", "visual_slot_id", default="")
        fine_row = fine.get(slot) or {}
        items.append(
            {
                "object_id": data.get("object_id"),
                "instance_id": data.get("instance_id"),
                "slot_id_visual": slot,
                "action_visual": _state_value(data, "action_visual", "visual_action"),
                "ts_visual": _state_value(data, "ts_visual", "visual_ts"),
                "confidence_visual": _state_value(
                    data, "confidence_visual", "visual_confidence", "confidence"
                ),
                "evidence_path": data.get("evidence_path") or "",
                "slot_id_speech": _state_value(data, "slot_id_speech", "speech_slot_id"),
                "action_speech": _state_value(data, "action_speech", "speech_action"),
                "ts_speech": _state_value(data, "ts_speech", "speech_ts"),
                "utterance": _state_value(data, "utterance", "speech_note"),
                "updated_at": data.get("updated_at"),
                "fine_location_text": fine_row.get("fine_location_text") or "",
                "fine_location_confirmed_at": fine_row.get("fine_location_confirmed_at") or "",
                "fine_location_confirmed_by": fine_row.get("fine_location_confirmed_by") or "",
            }
        )
    return items


def build_overview(conn, db_path, root, roots, evidence_enabled: bool, table_whitelist) -> dict:
    tables = []
    for name in _table_names(conn):
        count, note = _table_count(conn, name)
        item = {"name": name, "rows": count}
        if note:
            item["note"] = note
        tables.append(item)
    counts = {item["name"]: item["rows"] for item in tables}
    states = _state_items(conn)
    recent, events_total = _events_for(conn, root, roots, evidence_enabled, limit=8)
    positions_count = counts.get("positions") or 0
    medications_count = counts.get("medication_watchlist") or 0
    medications_due = 0
    if _table_exists(conn, "medication_watchlist"):
        cols = {col["name"] for col in _columns(conn, "medication_watchlist")[0]}
        if "next_review_at" in cols:
            medications_due = int(
                conn.execute(
                    "SELECT COUNT(*) FROM medication_watchlist "
                    "WHERE next_review_at IS NOT NULL AND next_review_at <= ?",
                    (datetime.now(SHANGHAI).strftime("%Y-%m-%dT%H:%M:%S"),),
                ).fetchone()[0]
            )
    object_count = 0
    if _table_exists(conn, "object_states"):
        object_count = int(
            conn.execute("SELECT COUNT(DISTINCT object_id) FROM object_states").fetchone()[0]
        )
    elif _table_exists(conn, "events"):
        object_count = int(
            conn.execute("SELECT COUNT(DISTINCT object_id) FROM events").fetchone()[0]
        )
    activity = []
    if _table_exists(conn, "events"):
        rows = conn.execute(
            "SELECT substr(ts, 1, 10) AS day, COUNT(*) AS n FROM events "
            "WHERE ts IS NOT NULL GROUP BY day ORDER BY day DESC LIMIT 7"
        ).fetchall()
        activity = [{"day": row["day"], "count": int(row["n"])} for row in rows][::-1]

    cameras = load_cameras(root)["cameras"]
    placeholders = sum(1 for camera in cameras if camera["status"] == "placeholder")
    sqlite_version = conn.execute("SELECT sqlite_version()").fetchone()[0]
    warned_tables = [name for name in EXPECTED_V2_TABLES if name not in counts]
    notes = []
    state_cols = {col["name"] for col in _columns(conn, "object_states")[0]} if _table_exists(conn, "object_states") else set()
    if state_cols and "instance_id" not in state_cols:
        notes.append("当前库仍是 v1 结构（object_states 缺 instance_id）；控制台只读显示，不迁移。")
    if warned_tables:
        notes.append("库中尚无 v2 表：" + "、".join(warned_tables) + "；相关页面显示“暂无记录”。")
    if not evidence_enabled:
        notes.append("证据照片默认不显示；加 --evidence 启动后可看缩略图与大图。")
    if placeholders:
        notes.append(f"{placeholders} 路摄像头仍是占位账号（未配置真实账号/未接线），不显示假画面。")
    health_status = "warn" if notes else "ok"
    categories = [
        {"key": "objects", "label": "物品", "count": object_count, "unit": "件", "hint": "当前有视觉记录"},
        {"key": "positions", "label": "位置", "count": positions_count, "unit": "处", "hint": "表 36 位置记录"},
        {"key": "medications", "label": "用药", "count": medications_count, "unit": "条", "hint": "待梳理 " + str(medications_due) + " 条"},
        {"key": "open_close", "label": "开合", "count": counts.get("open_close_events") or 0, "unit": "行", "hint": "磁簧日志，非开合次数"},
        {"key": "deletions", "label": "删除", "count": counts.get("event_deletions") or 0, "unit": "行", "hint": "只读日志"},
        {"key": "vectors", "label": "向量", "count": counts.get("recall_vectors") or 0, "unit": "行", "hint": "召回索引"},
        {"key": "events", "label": "事件", "count": events_total, "unit": "条", "hint": "可筛选时间线"},
    ]
    return {
        "generated_at": now_iso(),
        "read_only": True,
        "db": {
            "path": str(Path(db_path).resolve()),
            "size_bytes": Path(db_path).stat().st_size,
            "sqlite_version": sqlite_version,
            "read_only": True,
        },
        "schema_version": "v2" if state_cols and "instance_id" in state_cols else "v1",
        "tables": tables,
        "counts": {
            "states": len(states),
            "events": events_total,
            "positions": positions_count,
            "medications": medications_count,
            "medications_due": medications_due,
        },
        "categories": categories,
        "states": states,
        "recent_events": recent,
        "activity": activity,
        "cameras": {
            "total": len(cameras),
            "placeholder": placeholders,
            "ready": sum(1 for camera in cameras if camera["status"] == "ready"),
            "offline": sum(1 for camera in cameras if camera["status"] == "offline"),
        },
        "health": {"status": health_status, "notes": notes},
        "viewer_tables": list(table_whitelist),
        "evidence_enabled": bool(evidence_enabled),
    }


# ---------------------------------------------------------------------------
# 事件、摄像头、白名单、证据、表结构
# ---------------------------------------------------------------------------


def query_events(
    conn,
    *,
    root,
    roots,
    evidence_enabled: bool,
    object_id: str = "",
    action: str = "",
    date: str = "",
    limit_raw: str = "",
    offset_raw: str = "",
) -> dict:
    object_id = (object_id or "").strip()[:200]
    action = (action or "").strip()[:40]
    date = (date or "").strip()
    if date and not DATE_RE.match(date):
        raise ApiError(400, "bad_date", "date 必须是 YYYY-MM-DD。")
    limit_text = (limit_raw or "").strip()
    if limit_text:
        try:
            limit = int(limit_text, 10)
        except ValueError:
            raise ApiError(400, "bad_limit", "limit 必须是整数。") from None
        limit = max(1, min(200, limit))
    else:
        limit = 50
    offset_text = (offset_raw or "").strip()
    if offset_text:
        try:
            offset = int(offset_text, 10)
        except ValueError:
            raise ApiError(400, "bad_offset", "offset 必须是整数。") from None
        offset = max(0, min(10000, offset))
    else:
        offset = 0
    conds = []
    args = []
    if object_id:
        conds.append("object_id = ?")
        args.append(object_id)
    if action:
        conds.append("action = ?")
        args.append(action)
    if date:
        conds.append("substr(ts, 1, 10) = ?")
        args.append(date)
    where = " AND ".join(conds)
    items, total = _events_for(
        conn,
        root,
        roots,
        evidence_enabled,
        where=where,
        args=tuple(args),
        limit=limit,
        offset=offset,
    )
    note = ""
    if not _table_exists(conn, "events"):
        note = "当前库没有 events 表。"
    return {
        "generated_at": now_iso(),
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
        "filters": {"object_id": object_id, "action": action, "date": date},
        "evidence_enabled": bool(evidence_enabled),
        "note": note,
    }


def build_cameras(conn, root, roots, evidence_enabled: bool) -> dict:
    payload = load_cameras(root)
    enriched = []
    for camera in payload["cameras"]:
        recent, _ = _events_for(
            conn,
            root,
            roots,
            evidence_enabled,
            where="cam_id = ?",
            args=(camera["id"],),
            limit=3,
        )
        item = public_camera(camera)
        item["recent_events"] = recent
        item["trigger_image"] = next(
            (
                event
                for event in recent
                if event["evidence_state"] == "available" and event["evidence_url"]
            ),
            None,
        )
        item["latest_event"] = recent[0] if recent else None
        enriched.append(item)
    payload["cameras"] = enriched
    return payload


def build_whitelist(root, table_whitelist) -> dict:
    payload = load_cameras(root)
    vocab = _vocab(root)
    by_id = {item["id"]: item for item in vocab["objects"]}
    cameras = []
    for camera in payload["cameras"]:
        objects = []
        for object_id in camera["objects"]:
            known = by_id.get(object_id)
            objects.append(
                {
                    "id": object_id,
                    "prompt": known["prompt"] if known else "",
                    "canonical_name": known["canonical_name"] if known else object_id,
                    "aliases": known["aliases"] if known else [],
                    "known": known is not None,
                }
            )
        cameras.append(
            {
                "id": camera["id"],
                "slot_id": camera["slot_id"],
                "area_name": camera["area_name"],
                "status": camera["status"],
                "objects": objects,
            }
        )
    return {
        "generated_at": now_iso(),
        "cameras": cameras,
        "vocab_objects": vocab["objects"],
        "vocab_slots": vocab["slots"],
        "viewer_tables": list(table_whitelist),
        "person_whitelist": False,
        "notes": [
            "这是 config/sites.yaml 的检测物品名单（按摄像头），不是人脸/人员白名单。",
            "查看器不采集人员、不做人脸识别，也没有人员通行或权限功能。",
            "词表中文名与别名来自 config/vocab.yaml；改配置后刷新页面即生效。",
        ],
        "config": {
            "sites": "config/sites.yaml",
            "vocab": "config/vocab.yaml",
            "sites_loaded": payload["config"]["loaded"],
            "vocab_loaded": vocab["loaded"],
            "error": "；".join(
                text for text in (payload["config"]["error"], vocab["error"]) if text
            ),
        },
    }


def build_evidence(root, roots, cameras, limit_raw: str = "", camera_filter: str = "") -> dict:
    try:
        limit = int(limit_raw) if str(limit_raw).strip() else 60
    except ValueError:
        raise ApiError(400, "bad_limit", "limit 必须是整数。") from None
    limit = max(1, min(200, limit))
    camera_filter = (camera_filter or "").strip()[:40]
    root_path = Path(root).resolve()
    known_ids = sorted(
        (camera["id"] for camera in cameras if camera["id"]), key=len, reverse=True
    )
    items = []
    seen = set()
    for evidence_root in roots:
        evidence_path = Path(evidence_root)
        if not evidence_path.exists():
            continue
        for path in sorted(evidence_path.rglob("*")):
            if len(items) >= limit * 3:
                break
            if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            try:
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError, ValueError):
                continue
            if not _is_relative(resolved, evidence_path.resolve()):
                continue
            if not _is_relative(resolved, root_path):
                continue
            rel = _rel(resolved, root_path)
            if not rel or rel in seen:
                continue
            seen.add(rel)
            camera_id = next(
                (
                    cam_id
                    for cam_id in known_ids
                    if resolved.name.startswith(cam_id + "_")
                    or resolved.name.startswith(cam_id + "-")
                ),
                "",
            )
            if camera_filter and camera_id != camera_filter:
                continue
            stat = resolved.stat()
            items.append(
                {
                    "name": resolved.name,
                    "relative_path": rel,
                    "url": _evidence_url(rel),
                    "size_bytes": stat.st_size,
                    "mtime": datetime.fromtimestamp(stat.st_mtime, SHANGHAI).isoformat(
                        timespec="seconds"
                    ),
                    "suffix": resolved.suffix.lower(),
                    "camera_id": camera_id,
                }
            )
    items.sort(key=lambda item: item["mtime"], reverse=True)
    items = items[:limit]
    return {
        "generated_at": now_iso(),
        "enabled": True,
        "items": items,
        "count": len(items),
        "roots": ["data/evidence", "data/acceptance"],
        "note": "只列允许目录内的 jpg/jpeg/png 元数据；图片仍需通过 /evidence?path=… 读取。",
    }


def build_schema(conn) -> dict:
    tables = []
    for row in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ).fetchall():
        name = row["name"]
        count, count_note = _table_count(conn, name)
        columns, col_note = _columns(conn, name)
        tables.append(
            {
                "name": name,
                "rows": count,
                "columns": columns,
                "sql": row["sql"] or "",
                "note": "；".join(note for note in (count_note, col_note) if note),
            }
        )
    views = [
        {"name": row["name"], "sql": row["sql"] or ""}
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'view' ORDER BY name"
        ).fetchall()
    ]
    return {
        "generated_at": now_iso(),
        "tables": tables,
        "views": views,
        "table_count": len(tables),
        "view_count": len(views),
    }


# ---------------------------------------------------------------------------
# 抓帧
# ---------------------------------------------------------------------------


def grab_snapshot(camera: dict) -> dict:
    """真实 RTSP 才尝试；占位源直接 409，失败 502，绝不返回假图。"""
    if camera["status"] == "placeholder":
        raise ApiError(
            409,
            "placeholder_rtsp",
            "占位 RTSP：未配置真实账号、未接线；查看器不会返回假画面。",
        )
    if camera["status"] != "ready":
        raise ApiError(409, "camera_offline", "该路配置不可用，不能抓帧。")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ApiError(
            502,
            "ffmpeg_missing",
            "未找到 ffmpeg，无法抓取真实 RTSP 帧；本机没有可用的抓帧工具。",
        )
    raw = camera.get("_rtsp_raw") or ""
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-i",
        raw,
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=5.0,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ApiError(502, "snapshot_timeout", "抓帧超时（5 秒），没有返回画面。") from None
    except OSError as exc:
        raise ApiError(502, "snapshot_failed", f"抓帧进程无法启动（{type(exc).__name__}）。") from None
    if result.returncode != 0:
        reason = _sanitize_message(result.stderr.decode("utf-8", "replace"), camera)
        suffix = f"：{reason}" if reason else ""
        raise ApiError(
            502,
            "snapshot_failed",
            f"抓帧失败（ffmpeg 退出码 {result.returncode}）{suffix}",
        )
    data = result.stdout
    if not data.startswith(b"\xff\xd8"):
        raise ApiError(502, "snapshot_invalid", "抓帧返回的不是 JPEG 画面。")
    return {
        "data": data,
        "camera_id": camera["id"],
        "captured_at": now_iso(),
        "content_type": "image/jpeg",
    }


# ---------------------------------------------------------------------------
# 控制台页面骨架
# ---------------------------------------------------------------------------


TITLE = "家庭记忆库 · 本机只读查看器"


def console_page() -> str:
    """返回离线单页骨架；数据全部由 /api/* 注入，不内嵌库内容。"""
    legacy_links = (
        ("/overview", "旧版概览"),
        ("/events", "事件表"),
        ("/positions", "位置表"),
        ("/medications", "用药清单"),
        ("/open-close", "磁簧开合"),
        ("/deletions", "删除日志"),
        ("/vectors", "向量"),
        ("/schema", "表结构"),
        ("/table?name=events&amp;limit=50", "原始表"),
        ("/api/summary", "JSON 摘要"),
    )
    legacy = "".join(
        f'<a href="{href}">{label}</a>' for href, label in legacy_links
    )
    category_skeleton = "".join(
        f'<div class="cat-card is-loading"><div class="cat-icon">{glyph}</div>'
        f'<div class="cat-body"><span class="cat-label">{label}</span>'
        f'<span class="cat-value">—</span><span class="cat-hint">读取中</span></div></div>'
        for glyph, label in (
            ("物", "物品"),
            ("位", "位置"),
            ("药", "用药"),
            ("开", "开合"),
            ("删", "删除"),
            ("向", "向量"),
            ("事", "事件"),
        )
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="light dark">
<meta name="description" content="家庭记忆库本机只读可视化控制台；不写库、不采集人员。">
<title>{TITLE}</title>
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/console.css">
<script src="/static/console.js" defer></script>
</head>
<body>
<a class="skip-link" href="#main">跳到主要内容</a>
<header class="site-header">
  <div class="header-top">
    <a class="brand" href="/" aria-label="家庭记忆库控制台首页">
      <span class="brand-mark" aria-hidden="true">记</span>
      <span class="brand-copy"><strong>家庭记忆库</strong><small>本机只读查看器</small></span>
    </a>
    <div class="header-actions">
      <span class="chip chip-readonly"><span class="pulse-dot" aria-hidden="true"></span>本机只读</span>
      <button class="icon-button" id="theme-toggle" type="button" aria-label="切换深浅色">
        <span class="theme-glyph" aria-hidden="true">◐</span><span class="theme-label">深色</span>
      </button>
    </div>
  </div>
  <nav class="tabs" aria-label="控制台视图">
    <button class="tab is-active" type="button" data-view="overview" aria-current="page">概览</button>
    <button class="tab" type="button" data-view="history">历史</button>
    <button class="tab" type="button" data-view="cameras">摄像头</button>
    <button class="tab" type="button" data-view="whitelist">白名单</button>
    <button class="tab" type="button" data-view="maintenance">维护说明</button>
    <details class="legacy-menu">
      <summary>旧版页面</summary>
      <div class="legacy-links">{legacy}</div>
    </details>
  </nav>
</header>

<main id="main">
  <section class="view is-active" id="view-overview" data-view-panel="overview" aria-label="概览">
    <div class="hero">
      <div class="hero-copy">
        <p class="eyebrow">LOCAL MEMORY · 只读现场</p>
        <h1>家里东西放在哪儿，<br><em>一眼看清。</em></h1>
        <p class="lede">把 v2 记忆库里的当前状态、历史、摄像头与配置摊开来看。数据留在这台机器上，页面不会写入、不会建表、不会迁移。</p>
        <div class="hero-meta" id="hero-meta"><span class="meta-chip">正在读取数据库…</span></div>
      </div>
      <div class="hero-stats" id="hero-stats" aria-live="polite">
        <div class="stat stat-skeleton"><span class="stat-label">当前状态</span><strong>—</strong><small>读取中</small></div>
        <div class="stat stat-skeleton"><span class="stat-label">事件</span><strong>—</strong><small>读取中</small></div>
        <div class="stat stat-skeleton"><span class="stat-label">位置</span><strong>—</strong><small>读取中</small></div>
        <div class="stat stat-skeleton"><span class="stat-label">待梳理用药</span><strong>—</strong><small>读取中</small></div>
      </div>
    </div>

    <div class="section-head">
      <div><p class="eyebrow">MEMORY CATEGORIES</p><h2>七类记录</h2></div>
      <p class="section-note">卡片只显示数量与入口；点开后再看具体记录。</p>
    </div>
    <div class="category-grid" id="category-grid">{category_skeleton}</div>

    <section class="panel states-panel" aria-labelledby="states-title">
      <header class="panel-head">
        <div><p class="eyebrow">CURRENT STATES</p><h2 id="states-title">当前状态</h2></div>
        <span class="chip" id="states-note">读取中</span>
      </header>
      <p class="panel-note">按物品与分记排序；口述三列只有已确认的口述才显示，未确认显示“—”，不推断“应该在哪”。</p>
      <div class="table-scroll">
        <table class="state-table">
          <thead><tr><th>物品</th><th>分记</th><th>视觉位置</th><th>动作</th><th>视觉时间</th><th>置信</th><th>证据</th><th>口述动作</th><th>口述时间</th><th>口述原话</th><th>细位置</th></tr></thead>
          <tbody id="states-body"><tr><td colspan="11" class="muted">正在读取…</td></tr></tbody>
        </table>
      </div>
    </section>

    <div class="overview-columns">
      <section class="panel" aria-labelledby="recent-title">
        <header class="panel-head">
          <div><p class="eyebrow">RECENT</p><h2 id="recent-title">最近事件</h2></div>
          <button class="text-button" type="button" data-goto="history">查看全部 →</button>
        </header>
        <div class="feed" id="recent-feed"><div class="skeleton-row"></div><div class="skeleton-row"></div><div class="skeleton-row"></div></div>
      </section>
      <aside class="panel" aria-labelledby="health-title">
        <header class="panel-head">
          <div><p class="eyebrow">HEALTH</p><h2 id="health-title">系统体检</h2></div>
          <span class="chip" id="health-badge">读取中</span>
        </header>
        <div class="health-notes" id="health-notes"></div>
        <div class="activity">
          <div class="activity-head"><span>最近有记录的日子</span><span id="activity-total">—</span></div>
          <div class="activity-chart" id="activity-chart"></div>
        </div>
      </aside>
    </div>
  </section>

  <section class="view" id="view-history" data-view-panel="history" aria-label="历史" hidden>
    <div class="page-head">
      <div><p class="eyebrow">TIMELINE</p><h1>历史时间线</h1><p class="lede">按天分组的视觉与口述事件；筛选只做等值匹配，不拼 SQL。</p></div>
      <a class="ghost-button" href="/events">旧版事件表 →</a>
    </div>
    <form class="filter-bar" id="event-filters">
      <label>物品<input type="search" name="object_id" placeholder="如 钥匙" autocomplete="off" maxlength="200"></label>
      <label>动作<select name="action">
        <option value="">全部动作</option>
        <option value="placed">放下</option>
        <option value="removed">拿走</option>
        <option value="occluded">被挡住</option>
        <option value="unseparated">尚未分开</option>
      </select></label>
      <label>日期<input type="date" name="date"></label>
      <div class="filter-actions">
        <button class="primary-button" type="submit">筛选</button>
        <button class="ghost-button" type="reset" id="event-reset">重置</button>
      </div>
    </form>
    <div class="list-status" id="history-status">正在读取事件…</div>
    <div class="timeline" id="timeline"></div>
    <div class="load-more-wrap"><button class="ghost-button" type="button" id="load-more" hidden>加载更多</button></div>
  </section>

  <section class="view" id="view-cameras" data-view-panel="cameras" aria-label="摄像头" hidden>
    <div class="page-head">
      <div><p class="eyebrow">CAMERAS</p><h1>三路摄像头</h1><p class="lede">配置来自 <code>config/sites.yaml</code>。占位账号不会显示假画面；真实源抓帧失败会明确说明原因，账号密码不会出现在页面或日志里。</p></div>
      <a class="ghost-button" href="/api/cameras">摄像头 JSON →</a>
    </div>
    <div class="camera-grid" id="camera-grid">
      <div class="camera-card is-loading"><div class="camera-preview"></div><div class="camera-body"><div class="skeleton-line"></div><div class="skeleton-line short"></div></div></div>
      <div class="camera-card is-loading"><div class="camera-preview"></div><div class="camera-body"><div class="skeleton-line"></div><div class="skeleton-line short"></div></div></div>
      <div class="camera-card is-loading"><div class="camera-preview"></div><div class="camera-body"><div class="skeleton-line"></div><div class="skeleton-line short"></div></div></div>
    </div>
  </section>

  <section class="view" id="view-whitelist" data-view-panel="whitelist" aria-label="白名单" hidden>
    <div class="page-head">
      <div><p class="eyebrow">DETECTION ALLOWLIST</p><h1>检测白名单</h1><p class="lede">每一路只检测配置里列出的物品；下面是配置名单与口述词表，不是人员名单。</p></div>
      <a class="ghost-button" href="/api/whitelist">白名单 JSON →</a>
    </div>
    <div class="person-note">
      <strong>这不是人脸 / 人员白名单。</strong>
      <span>查看器不采集人员、不做人脸识别，也没有通行、登录或权限功能。这里的“白名单”仅指每路摄像头允许检测的物品与查看器可打开的表。</span>
    </div>
    <div class="whitelist-cameras" id="whitelist-cameras"></div>
    <div class="overview-columns">
      <section class="panel" aria-labelledby="vocab-title">
        <header class="panel-head"><div><p class="eyebrow">VOCAB</p><h2 id="vocab-title">口述词表</h2></div><span class="chip" id="vocab-count">—</span></header>
        <div class="vocab-list" id="vocab-list"></div>
      </section>
      <aside class="panel" aria-labelledby="tables-title">
        <header class="panel-head"><div><p class="eyebrow">VIEWER TABLES</p><h2 id="tables-title">查看器表白名单</h2></div></header>
        <p class="panel-note">原始表页面只允许这些表名；其他表名返回 404。</p>
        <div class="chip-cloud" id="viewer-tables"></div>
      </aside>
    </div>
  </section>

  <section class="view" id="view-maintenance" data-view-panel="maintenance" aria-label="维护说明" hidden>
    <div class="page-head">
      <div><p class="eyebrow">MAINTENANCE</p><h1>维护说明</h1><p class="lede">这个控制台只读。改配置可以刷新页面生效；改库、迁移、删照片都不在这里做。</p></div>
    </div>
    <div class="overview-columns">
      <section class="panel">
        <header class="panel-head"><div><p class="eyebrow">FILES</p><h2>配置与文档</h2></div></header>
        <dl class="path-list">
          <div><dt>摄像头与检测名单</dt><dd><code>config/sites.yaml</code></dd></div>
          <div><dt>口述词表</dt><dd><code>config/vocab.yaml</code></dd></div>
          <div><dt>隐私与安装范围</dt><dd><code>config/privacy.yaml</code></dd></div>
          <div><dt>位置字段</dt><dd><code>config/positions.yaml</code></dd></div>
          <div><dt>记忆库</dt><dd><code>data/memory.db</code>（只读打开）</dd></div>
          <div><dt>证据目录</dt><dd><code>data/evidence/</code>、<code>data/acceptance/</code></dd></div>
          <div><dt>启动方式</dt><dd><code>python webapp/server.py --db data/memory.db --port 8765</code></dd></div>
        </dl>
      </section>
      <aside class="panel">
        <header class="panel-head"><div><p class="eyebrow">BOUNDARY</p><h2>边界与未定项</h2></div></header>
        <ul class="boundary-list">
          <li><strong>只读</strong>：没有编辑、删除、迁移或写配置的接口。</li>
          <li><strong>不采集人员</strong>：没有人脸、身份、登录或权限逻辑。</li>
          <li><strong>不是最终老人界面</strong>：最终查看入口（Q-PE-5）未定。</li>
          <li><strong>来请操作</strong>（Q-V-04）未定，本页不提供。</li>
          <li><strong>删除策略</strong>（Q-DEL-1）未定，删除日志只展示已有行。</li>
          <li><strong>照片默认关闭</strong>：加 <code>--evidence</code> 才显示缩略图/大图。</li>
        </ul>
      </aside>
    </div>
    <section class="panel api-panel">
      <header class="panel-head"><div><p class="eyebrow">READ-ONLY JSON</p><h2>接口</h2></div></header>
      <div class="table-scroll"><table>
        <thead><tr><th>路径</th><th>内容</th><th>说明</th></tr></thead>
        <tbody>
          <tr><td><code>/api/overview</code></td><td>库、表行数、当前状态、最近事件、体检</td><td>只读</td></tr>
          <tr><td><code>/api/events</code></td><td>事件分页与筛选</td><td>object_id / action / date / limit / offset</td></tr>
          <tr><td><code>/api/cameras</code></td><td>三路摄像头与最近事件</td><td>账号密码已脱敏；状态不等于在线</td></tr>
          <tr><td><code>/api/cameras/&lt;id&gt;/snapshot</code></td><td>真实 RTSP 抓一帧</td><td>占位源 409；失败 502；不返回假图</td></tr>
          <tr><td><code>/api/whitelist</code></td><td>每路检测名单、词表、表白名单</td><td>不是人员白名单</td></tr>
          <tr><td><code>/api/evidence</code></td><td>证据图片元数据</td><td>默认 403；加 --evidence 才可用</td></tr>
          <tr><td><code>/api/schema</code></td><td>表、列、行数、建表 SQL</td><td>只读</td></tr>
          <tr><td><code>/api/summary</code></td><td>原有摘要接口</td><td>兼容旧页面</td></tr>
        </tbody>
      </table></div>
    </section>
  </section>
</main>

<footer class="site-footer">
  <div class="footer-copy">
    <p><strong>只读</strong>；照片默认不显示；不是最终老人界面（Q-PE-5 未定）。</p>
    <p>来请操作（Q-V-04 未定）；不提供编辑、来请、登录或照片墙。所有页面离线可用，无外部 CDN。</p>
  </div>
  <div class="footer-meta"><span id="foot-time">—</span><a href="/api/summary">JSON 摘要</a></div>
</footer>

<div class="toast" id="toast" role="status" aria-live="polite" hidden></div>

<div class="lightbox" id="lightbox" role="dialog" aria-modal="true" aria-label="证据大图" hidden>
  <div class="lightbox-backdrop" data-close></div>
  <figure class="lightbox-frame">
    <img id="lightbox-image" alt="">
    <figcaption id="lightbox-caption"></figcaption>
  </figure>
  <div class="lightbox-bar">
    <button type="button" data-prev aria-label="上一张">←</button>
    <button type="button" data-zoom aria-label="放大或还原">放大</button>
    <button type="button" data-next aria-label="下一张">→</button>
    <button type="button" data-close aria-label="关闭">关闭</button>
  </div>
</div>

<noscript><div class="noscript">控制台需要浏览器运行本地 JavaScript（无外部依赖）。仍可打开 <a href="/overview">旧版概览</a> 与 <a href="/events">事件表</a>。</div></noscript>
</body>
</html>"""