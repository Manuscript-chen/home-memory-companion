"""家庭记忆库 · 本机只读查看器（T20）。

只依赖 Python 标准库：``http.server`` + ``sqlite3``。数据库用 SQLite URI
``mode=ro`` 打开，连上后立刻 ``PRAGMA query_only = ON``；本文件不含任何写库语句，
也不会建表、迁移或写证据目录。

用法::

    cd 参考实现
    .\\.venv\\Scripts\\python.exe webapp\\server.py --db data\\memory.db --port 8765
    .\\.venv\\Scripts\\python.exe webapp\\server.py --db data\\memory.db --port 8765 --evidence

安全边界：

- 只允许绑定 ``127.0.0.1`` / ``localhost``，其他地址以退出码 2 拒绝；
- 照片端点 ``/evidence`` 默认关闭，只有 ``--evidence`` 才启用；
- 只能读允许根（默认 ``data/evidence``、``data/acceptance``）内的
  ``.jpg/.jpeg/.png``，拒绝绝对路径、``..``、目录与符号链接逃逸；
- 这是只读查看器，不是计划书第 9 章的最终老人界面：最终查看入口（Q-PE-5）
  与来请操作（Q-V-04）仍未定，页面不提供照片墙、编辑、来请或登录。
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
import html
import json
import re
import sqlite3
import sys
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

try:  # 既支持脚本方式，也支持 ``python -m webapp.server``。
    from . import console  # type: ignore
except ImportError:  # pragma: no cover - 脚本方式
    import console  # type: ignore

try:  # Windows 自带时区库可能缺 tzdata，退回固定 +08:00。
    from zoneinfo import ZoneInfo

    SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 仅缺 tzdata 的环境
    SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")

ROOT = _REPO_ROOT

PAGE_TITLE = "家庭记忆库 · 本机只读查看器"
SUBTITLE = "本机只读查看器 · 只读打开数据库，不写入、不建表、不迁移"
FOOTER_LINES = (
    "只读；照片默认不显示；不是最终老人界面（Q-PE-5 未定）。",
    "来请操作（Q-V-04）未定；本查看器不提供编辑、来请、登录或照片墙。",
)

#: /table 只接受这些表名；不接受用户拼出来的 SQL 片段或任意标识符。
TABLE_WHITELIST = (
    "events",
    "object_states",
    "object_states_legacy",
    "positions",
    "speech_confirms",
    "alias_changes",
    "medication_watchlist",
    "event_deletions",
    "open_close_events",
    "recall_vectors",
    "recall_log",
    "plans",
    "session",
)

POSITION_FIELDS = (
    ("slot_id", "槽位 ID"),
    ("cam_id", "摄像头"),
    ("area_name", "区域"),
    ("install_corner", "安装角落"),
    ("install_height_m", "安装高度(m)"),
    ("tilt_deg", "俯角(°)"),
    ("coverage_note", "覆盖说明"),
    ("install_photo_path", "现场照片路径（仅文字）"),
    ("answer_place_name", "回答用地点名"),
    ("fine_location_text", "细位置"),
    ("fine_location_confirmed_at", "细位置确认时间"),
    ("fine_location_confirmed_by", "细位置确认人"),
)

IMAGE_SUFFIXES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}

ACTION_BADGES = {
    "placed": ("放下", "ok"),
    "removed": ("拿走", "bad"),
    "occluded": ("被挡住", "warn"),
    "unseparated": ("尚未分开", "warn"),
}
SOURCE_BADGES = {"visual": ("摄像头", "plain"), "user_speech": ("口述", "info")}
REED_BADGES = {"open": ("开", "warn"), "closed": ("关", "ok")}
TAKEN_BADGES = {"1": ("已服", "ok"), "0": ("未记录", "plain")}
REASON_BADGES = {
    "auto_forget": ("自动遗忘", "warn"),
    "user_specified": ("用户指定", "info"),
}

CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

#: 新控制台自己的 CSP：静态 CSS/JS 同源，缩略图可由 /evidence 或 blob 提供。
CONSOLE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "console.css": "text/css; charset=utf-8",
    "console.js": "text/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml",
}

BASE_CSS = """
:root {
  --paper: #f3efe6;
  --ink: #1e1a16;
  --card: #fffdf8;
  --line: #e0d6c8;
  --muted: #6f675e;
  --ok: #1d6b45;
  --bad: #9d2c2c;
  --warn: #8a4b12;
  --info: #35506b;
}
* { box-sizing: border-box; }
html, body { background: var(--paper); }
body {
  margin: 0;
  color: var(--ink);
  font: 14px/1.55 "Segoe UI", "Microsoft YaHei", "PingFang SC", sans-serif;
}
a { color: #5b3b18; }
a:hover { color: var(--ink); }
header.top {
  padding: 20px 24px 0;
  border-bottom: 1px solid var(--line);
  background: linear-gradient(180deg, #f7f2e8 0%, var(--paper) 100%);
}
h1 {
  margin: 0;
  font: 600 30px/1.15 "Palatino Linotype", "Songti SC", SimSun, serif;
  letter-spacing: .5px;
}
.sub { margin: 6px 0 12px; color: var(--muted); }
nav.main { display: flex; gap: 4px; flex-wrap: wrap; }
nav.main a {
  padding: 7px 12px;
  text-decoration: none;
  color: var(--ink);
  border: 1px solid transparent;
  border-bottom: 0;
  border-radius: 6px 6px 0 0;
}
nav.main a:hover { background: #ece5d8; }
nav.main a.on {
  background: var(--card);
  border-color: var(--line);
  font-weight: 600;
}
nav.minor {
  padding: 7px 0 10px;
  font-size: 12px;
  color: var(--muted);
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
}
main { max-width: 1320px; margin: 0 auto; padding: 20px 20px 40px; }
section.panel {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 16px 18px;
  margin-bottom: 18px;
  box-shadow: 0 1px 0 rgba(0, 0, 0, .02);
}
h2 {
  margin: 0 0 10px;
  font: 600 20px/1.25 "Palatino Linotype", "Songti SC", SimSun, serif;
  display: flex;
  gap: 10px;
  align-items: baseline;
  flex-wrap: wrap;
}
h3 { margin: 16px 0 8px; font-size: 15px; }
.count {
  font: 400 12px/1.4 "Segoe UI", "Microsoft YaHei", sans-serif;
  color: var(--muted);
  background: #f0e9dc;
  border: 1px solid var(--line);
  padding: 2px 8px;
  border-radius: 99px;
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 10px;
  margin: 0 0 16px;
}
.card {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
  min-width: 0;
}
.card span { display: block; color: var(--muted); font-size: 12px; }
.card b { display: block; font-weight: 600; word-break: break-all; }
.table-wrap {
  overflow: auto;
  max-height: 72vh;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--card);
}
table {
  border-collapse: collapse;
  width: max-content;
  min-width: 100%;
  font-size: 12.5px;
}
th, td {
  padding: 7px 10px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
  white-space: nowrap;
}
th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: #f7f2e8;
  color: #4c443b;
  font-weight: 600;
}
tbody tr:nth-child(even) { background: #fdfaf2; }
tbody tr:hover { background: #f3efe2; }
td.empty { text-align: center; color: var(--muted); padding: 24px; }
.badge {
  display: inline-block;
  border: 1px solid var(--line);
  border-radius: 99px;
  padding: 1px 8px;
  font-size: 12px;
  background: #f6f0e4;
  white-space: nowrap;
}
.badge.ok { color: var(--ok); border-color: #b9d3c4; background: #eef6f1; }
.badge.bad { color: var(--bad); border-color: #e2c2c2; background: #fbeeee; }
.badge.warn { color: var(--warn); border-color: #e4cfae; background: #fbf3e6; }
.badge.info { color: var(--info); border-color: #c5d4e2; background: #eef3f8; }
.muted { color: var(--muted); }
.notice {
  border-left: 3px solid #c79a5b;
  background: #fbf5e9;
  padding: 9px 12px;
  margin: 0 0 14px;
  color: #5c4a2e;
  border-radius: 0 6px 6px 0;
}
.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: end;
  margin: 0 0 14px;
}
.filters label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
input, select, button {
  font: inherit;
  padding: 6px 8px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: #fffdf8;
  color: var(--ink);
}
input, select { min-width: 130px; }
button { cursor: pointer; }
button:hover { border-color: var(--ink); }
.filters a { font-size: 12px; padding-bottom: 7px; }
details { margin-top: 10px; }
summary { cursor: pointer; color: #5b3b18; }
pre {
  white-space: pre-wrap;
  word-break: break-word;
  background: #f7f2e8;
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 10px;
  overflow: auto;
  font: 12.5px/1.5 Consolas, "Microsoft YaHei", monospace;
}
footer {
  border-top: 1px solid var(--line);
  background: var(--card);
  padding: 14px 24px 24px;
  color: var(--muted);
  font-size: 12px;
}
footer p { margin: 3px 0; }
@media (max-width: 640px) {
  header.top { padding: 14px 12px 0; }
  h1 { font-size: 22px; }
  main { padding: 14px 10px 30px; }
  section.panel { padding: 12px; }
  nav.main a { padding: 6px 9px; }
  .table-wrap { max-height: 65vh; }
}
"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def e(value) -> str:
    """所有库内容/URL 参数输出前都过这里。"""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def qi(name: str) -> str:
    """给数据库里的标识符加双引号。只用于 sqlite_master 读出来的名字或白名单。"""
    return '"' + str(name).replace('"', '""') + '"'


def _first(params: dict, key: str, default: str = "") -> str:
    values = params.get(key)
    if not values:
        return default
    return values[0]


def _dict(row) -> dict:
    return {key: row[key] for key in row.keys()}


def _fmt_ts(value) -> str:
    if value is None or value == "":
        return "—"
    return str(value).replace("T", " ")


def _fmt_conf(value) -> str:
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value):.3f}"
    except (TypeError, ValueError):
        return str(value)


def _human_size(size) -> str:
    if size is None:
        return "—"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _is_relative(candidate: Path, root: Path) -> bool:
    try:
        return candidate.is_relative_to(root)
    except ValueError:  # pragma: no cover - 仅防御旧版 Python
        return False


def _cell(value, limit: int = 160) -> str:
    """表格单元格：转义、空值破折号、BLOB 显示长度、长文本截断。"""
    if value is None or value == "":
        return '<span class="muted">—</span>'
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f'<span class="muted">‹二进制 {len(bytes(value))} 字节›</span>'
    text = str(value)
    if limit and len(text) > limit:
        return f'<span title="{e(text)}">{e(text[: limit - 1])}…</span>'
    return e(text)


def _badge(value, mapping: dict) -> str:
    if value is None or value == "":
        return '<span class="muted">—</span>'
    key = str(value)
    label, kind = mapping.get(key, (key, "plain"))
    return f'<span class="badge {kind}">{e(label)}</span>'


def _table(headers, rows, empty_text: str = "暂无记录") -> str:
    head = "".join(f"<th>{e(label)}</th>" for label in headers)
    if not rows:
        body = (
            f'<tr><td class="empty" colspan="{max(1, len(headers))}">{e(empty_text)}</td></tr>'
        )
    else:
        body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return (
        '<div class="table-wrap"><table><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + body
        + "</tbody></table></div>"
    )


def _now_raw() -> str:
    return datetime.now(SHANGHAI).strftime("%Y-%m-%dT%H:%M:%S")


def _state_value(row: dict, *keys, default=None):
    """按顺序取第一个非空列；用于兼容 v1 的 visual_* / speech_* 旧列名。"""
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return default


# ---------------------------------------------------------------------------
# 数据库（只读）
# ---------------------------------------------------------------------------


class DatabaseUnavailable(RuntimeError):
    """库文件不存在或无法只读打开。"""


class ReadOnlyDB:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve(strict=False)
        if not self.path.is_file():
            raise DatabaseUnavailable(f"数据库不存在：{self.path}（查看器只读，不会创建）")
        self.uri = self.path.as_uri() + "?mode=ro"

    @contextmanager
    def open(self):
        if not self.path.is_file():
            raise DatabaseUnavailable(f"数据库不存在：{self.path}")
        try:
            conn = sqlite3.connect(self.uri, uri=True, timeout=5.0)
        except sqlite3.Error as exc:
            raise DatabaseUnavailable(f"无法只读打开数据库：{exc}") from exc
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            yield conn
        finally:
            conn.close()

    def fingerprint(self) -> bytes:
        import hashlib

        return hashlib.sha256(self.path.read_bytes()).hexdigest().encode("ascii")


def _table_names(conn) -> list[str]:
    return [
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
    ]


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _table_count(conn, name: str):
    """返回 (行数, 不可统计的原因)。虚拟表缺扩展时不让页面崩。"""
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {qi(name)}").fetchone()[0]), ""
    except sqlite3.Error as exc:
        if "no such module" in str(exc).lower():
            return None, "缺少 SQLite 扩展，无法统计"
        return None, "无法统计"


def _columns(conn, name: str):
    """返回 ([{cid,name,type,notnull,dflt_value,pk}], 不可读原因)。"""
    try:
        rows = conn.execute(f"PRAGMA table_info({qi(name)})").fetchall()
    except sqlite3.Error as exc:
        if "no such module" in str(exc).lower():
            return [], "缺少 SQLite 扩展，列信息不可用"
        return [], "列信息不可用"
    return (
        [
            {
                "cid": row[0],
                "name": row[1],
                "type": row[2],
                "notnull": row[3],
                "dflt_value": row[4],
                "pk": row[5],
            }
            for row in rows
        ],
        "",
    )


def _column_names(conn, name: str) -> list[str]:
    cols, _ = _columns(conn, name)
    return [col["name"] for col in cols]


def _fine_locations(conn) -> dict:
    """槽位 → 细位置三项。表或列不存在时返回空表，不报错。"""
    if not _table_exists(conn, "positions"):
        return {}
    cols = set(_column_names(conn, "positions"))
    if "slot_id" not in cols:
        return {}
    wanted = [
        field
        for field in ("slot_id", "fine_location_text", "fine_location_confirmed_at", "fine_location_confirmed_by")
        if field in cols
    ]
    if len(wanted) == 1:
        return {}
    rows = conn.execute(
        "SELECT " + ", ".join(qi(field) for field in wanted) + " FROM positions"
    ).fetchall()
    return {row["slot_id"]: _dict(row) for row in rows}


def _table_rows_summary(conn) -> list[dict]:
    items = []
    for name in _table_names(conn):
        count, note = _table_count(conn, name)
        item = {"name": name, "rows": count}
        if note:
            item["note"] = note
        items.append(item)
    return items


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------


def layout(active: str, body: str, subtitle: str = SUBTITLE, notice: str = "") -> str:
    nav_items = (
        ("overview", "概览", "/overview"),
        ("events", "事件", "/events"),
        ("positions", "位置", "/positions"),
        ("medications", "用药", "/medications"),
        ("open-close", "开合", "/open-close"),
        ("schema", "表结构", "/schema"),
    )
    nav = "".join(
        f'<a class="{"on" if key == active else ""}" href="{href}">{e(label)}</a>'
        for key, label, href in nav_items
    )
    footer = "".join(f"<p>{e(line)}</p>" for line in FOOTER_LINES)
    notice_html = f'<div class="notice">{notice}</div>' if notice else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{e(PAGE_TITLE)}</title>
<style>{BASE_CSS}</style>
</head>
<body>
<header class="top">
  <h1>{e(PAGE_TITLE)}</h1>
  <p class="sub">{e(subtitle)}</p>
  <nav class="main">{nav}</nav>
  <nav class="minor">
    <a href="/">控制台</a>
    <a href="/deletions">删除日志</a>
    <a href="/vectors">向量</a>
    <a href="/table?name=events&amp;limit=50">原始表</a>
    <a href="/api/summary">JSON 摘要</a>
  </nav>
</header>
<main>
{notice_html}
{body}
</main>
<footer>{footer}</footer>
</body>
</html>"""


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class ViewerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    viewer_db: ReadOnlyDB
    root: Path = ROOT
    evidence_enabled: bool = False
    evidence_roots: tuple[Path, ...] = ()


class ViewerHandler(BaseHTTPRequestHandler):
    server_version = "HomeMemoryViewer/1.0"
    protocol_version = "HTTP/1.1"

    # -- 基础发送 ---------------------------------------------------------

    def log_message(self, fmt, *args):  # 只打请求行/状态，不主动打印库内容
        sys.stderr.write("[viewer] %s %s\n" % (self.log_date_time_string(), fmt % args))

    def _send_bytes(self, status: int, content_type: str, body: bytes):
        if getattr(self, "_sent", False):
            return
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", getattr(self, "_csp", CSP))
        self.end_headers()
        self._sent = True
        if not getattr(self, "_head_only", False):
            self.wfile.write(body)

    def _send_html(self, status: int, body: str):
        self._send_bytes(status, "text/html; charset=utf-8", body.encode("utf-8"))

    def _send_json(self, status: int, payload: dict):
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        self._send_bytes(status, "application/json; charset=utf-8", text.encode("utf-8"))

    def _error_page(self, status: int, message: str) -> str:
        titles = {400: "请求参数有误", 403: "未开启", 404: "页面不存在", 405: "方法不允许", 503: "数据库不可用"}
        title = titles.get(status, "查看器错误")
        body = f"""
<section class="panel">
  <h2>{e(title)} <span class="count">HTTP {int(status)}</span></h2>
  <p>{e(message)}</p>
  <p class="muted"><a href="/">回到概览</a></p>
</section>"""
        return layout("", body)

    # -- 路由 -------------------------------------------------------------

    def do_GET(self):
        self._head_only = False
        self._dispatch_safely()

    def do_HEAD(self):
        self._head_only = True
        self._dispatch_safely()

    def do_POST(self):
        self._head_only = False
        self._sent = False
        self._send_html(405, self._error_page(405, "这是只读查看器，只接受 GET 请求。"))

    def _wants_json(self) -> bool:
        return urlsplit(self.path).path.startswith("/api/")

    def _send_api_error(self, status: int, code: str, message: str):
        self._send_json(
            status,
            {
                "error": {"code": code, "message": message},
                "generated_at": console.now_iso(),
                "read_only": True,
            },
        )

    def _dispatch_safely(self):
        self._sent = False
        self._csp = CSP
        try:
            self._route()
        except console.ApiError as exc:
            if self._wants_json():
                self._send_api_error(exc.status, exc.code, exc.message)
            else:
                self._send_html(exc.status, self._error_page(exc.status, exc.message))
        except HttpError as exc:
            if self._wants_json() and exc.status >= 400:
                self._send_api_error(exc.status, "http_error", exc.message)
            else:
                self._send_html(exc.status, self._error_page(exc.status, exc.message))
        except DatabaseUnavailable as exc:
            if self._wants_json():
                self._send_api_error(503, "database_unavailable", str(exc))
            else:
                self._send_html(503, self._error_page(503, str(exc)))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            message = "查看器内部错误；详情未发送到浏览器，请查看服务端日志。"
            if self._wants_json():
                self._send_api_error(500, "internal_error", message)
            else:
                self._send_html(500, self._error_page(500, message))

    def _serve_static(self, name: str):
        content_type = STATIC_FILES.get(name)
        if content_type is None:
            raise HttpError(404, "静态资源不存在。")
        path = (STATIC_DIR / name).resolve()
        if path.parent != STATIC_DIR.resolve() or not path.is_file():
            raise HttpError(404, "静态资源不存在。")
        try:
            data = path.read_bytes()
        except OSError:
            raise HttpError(404, "静态资源不可用。") from None
        self._csp = CONSOLE_CSP
        self._send_bytes(200, content_type, data)

    def _route(self):
        parsed = urlsplit(self.path)
        if len(parsed.query) > 8192:
            raise HttpError(414, "请求参数过长。")
        try:
            params = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=40)
        except ValueError:
            raise HttpError(400, "请求参数过多或格式不对。") from None
        path = unquote(parsed.path or "/")
        if len(path) > 1:
            path = path.rstrip("/") or "/"

        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        if path == "/":
            self._page_console(params)
            return
        if path == "/api/overview":
            self._api_overview()
            return
        if path == "/api/events":
            self._api_events(params)
            return
        if path == "/api/cameras":
            self._api_cameras()
            return
        if path == "/api/whitelist":
            self._api_whitelist()
            return
        if path == "/api/evidence":
            self._api_evidence(params)
            return
        if path == "/api/schema":
            self._api_schema()
            return
        snapshot = re.fullmatch(r"/api/cameras/([^/]+)/snapshot", path)
        if snapshot:
            self._api_camera_snapshot(unquote(snapshot.group(1)))
            return
        if path == "/api/summary":
            self._api_summary()
            return
        if path == "/evidence":
            self._serve_evidence(params)
            return

        routes = {
            "/overview": self._page_overview,
            "/events": self._page_events,
            "/positions": self._page_positions,
            "/medications": self._page_medications,
            "/open-close": self._page_open_close,
            "/deletions": self._page_deletions,
            "/vectors": self._page_vectors,
            "/schema": self._page_schema,
            "/table": self._page_table,
        }
        handler = routes.get(path)
        if handler is None:
            raise HttpError(404, "请求的页面不存在。")
        status, body = handler(params)
        self._html_status = status
        self._send_html(status, body)

    # -- 新控制台与只读 JSON ---------------------------------------------

    def _page_console(self, params):
        self._csp = CONSOLE_CSP
        self._send_html(200, console.console_page())

    def _api_overview(self):
        with self.server.viewer_db.open() as conn:
            payload = console.build_overview(
                conn,
                self.server.viewer_db.path,
                self.server.root,
                self.server.evidence_roots,
                self.server.evidence_enabled,
                TABLE_WHITELIST,
            )
        self._send_json(200, payload)

    def _api_events(self, params):
        with self.server.viewer_db.open() as conn:
            payload = console.query_events(
                conn,
                root=self.server.root,
                roots=self.server.evidence_roots,
                evidence_enabled=self.server.evidence_enabled,
                object_id=_first(params, "object_id"),
                action=_first(params, "action"),
                date=_first(params, "date"),
                limit_raw=_first(params, "limit"),
                offset_raw=_first(params, "offset"),
            )
        self._send_json(200, payload)

    def _api_cameras(self):
        with self.server.viewer_db.open() as conn:
            payload = console.build_cameras(
                conn,
                self.server.root,
                self.server.evidence_roots,
                self.server.evidence_enabled,
            )
        self._send_json(200, payload)

    def _api_whitelist(self):
        self._send_json(200, console.build_whitelist(self.server.root, TABLE_WHITELIST))

    def _api_evidence(self, params):
        if not self.server.evidence_enabled:
            raise console.ApiError(
                403,
                "evidence_disabled",
                "证据照片接口默认关闭；需要排查时用 --evidence 启动。",
            )
        cameras = console.load_cameras(self.server.root)["cameras"]
        payload = console.build_evidence(
            self.server.root,
            self.server.evidence_roots,
            cameras,
            limit_raw=_first(params, "limit"),
            camera_filter=_first(params, "camera"),
        )
        self._send_json(200, payload)

    def _api_schema(self):
        with self.server.viewer_db.open() as conn:
            payload = console.build_schema(conn)
        payload["db_path"] = str(self.server.viewer_db.path)
        payload["read_only"] = True
        self._send_json(200, payload)

    def _api_camera_snapshot(self, camera_id: str):
        cameras = console.load_cameras(self.server.root)["cameras"]
        camera = next((item for item in cameras if item["id"] == camera_id), None)
        if camera is None:
            raise console.ApiError(404, "camera_not_found", "没有这路摄像头。")
        result = console.grab_snapshot(camera)
        self._csp = CONSOLE_CSP
        self._send_bytes(200, result["content_type"], result["data"])
        self._last_snapshot_at = result["captured_at"]

    # -- 概览 -------------------------------------------------------------

    def _page_overview(self, params):
        with self.server.viewer_db.open() as conn:
            tables = _table_rows_summary(conn)
            version = conn.execute("SELECT sqlite_version()").fetchone()[0]
            state_cols = set(_column_names(conn, "object_states")) if _table_exists(conn, "object_states") else set()
            states = []
            if state_cols:
                order = "object_id, instance_id" if "instance_id" in state_cols else "object_id"
                rows = conn.execute(f"SELECT * FROM object_states ORDER BY {order}").fetchall()
                states = [_dict(row) for row in rows]
            fine = _fine_locations(conn)
            event_count, _ = _table_count(conn, "events") if _table_exists(conn, "events") else (0, "")

        size = self.server.viewer_db.path.stat().st_size
        cards = "".join(
            f'<div class="card"><span>{e(label)}</span><b>{value}</b></div>'
            for label, value in (
                ("库路径", e(str(self.server.viewer_db.path))),
                ("文件大小", f"{e(_human_size(size))}<span class=\"muted\"> · {e(size)} 字节</span>"),
                ("SQLite 版本", e(version)),
                ("状态行数", e(len(states))),
                ("事件行数", e(event_count)),
            )
        )
        count_rows = []
        for item in tables:
            name = item["name"]
            shown = (
                f'<a href="/table?name={quote(name, safe="")}&amp;limit=50">{e(name)}</a>'
                if name in TABLE_WHITELIST
                else e(name)
            )
            note = f' <span class="muted">（{e(item["note"])}）</span>' if item.get("note") else ""
            count_rows.append([shown, e(item["rows"]) if item["rows"] is not None else "—" + note])

        state_rows = []
        for row in states:
            slot = _state_value(row, "slot_id_visual", "visual_slot_id", default="")
            action = _state_value(row, "action_visual", "visual_action")
            ts_visual = _state_value(row, "ts_visual", "visual_ts")
            confidence = _state_value(
                row, "confidence_visual", "visual_confidence", "confidence"
            )
            speech_slot = _state_value(row, "slot_id_speech", "speech_slot_id")
            speech_action = _state_value(row, "action_speech", "speech_action")
            speech_ts = _state_value(row, "ts_speech", "speech_ts")
            utterance = _state_value(row, "utterance", "speech_note")
            fine_row = fine.get(slot) if slot else None
            if not slot:
                fine_cell = '<span class="muted">—</span>'
            elif fine_row is None:
                fine_cell = '<span class="muted">（无位置记录）</span>'
            elif fine_row.get("fine_location_text"):
                confirmed = fine_row.get("fine_location_confirmed_at") or ""
                by = fine_row.get("fine_location_confirmed_by") or ""
                extra = " · ".join(part for part in (confirmed, by) if part)
                fine_cell = e(fine_row["fine_location_text"])
                if extra:
                    fine_cell += f'<div class="muted">{e(extra)}</div>'
            else:
                fine_cell = '<span class="muted">（未登记）</span>'
            state_rows.append(
                [
                    _cell(row.get("object_id")),
                    _cell(row.get("instance_id")),
                    _cell(slot),
                    _badge(action, ACTION_BADGES),
                    _cell(_fmt_ts(ts_visual)),
                    _cell(_fmt_conf(confidence)),
                    _cell(row.get("evidence_path")),
                    _cell(speech_slot),
                    _badge(speech_action, ACTION_BADGES),
                    _cell(_fmt_ts(speech_ts)),
                    _cell(utterance),
                    fine_cell,
                ]
            )

        v1_notice = ""
        if state_cols and "instance_id" not in state_cols:
            v1_notice = (
                '<div class="notice">当前库仍是 v1 结构（object_states 缺 instance_id）；'
                "查看器只按现有列显示，不改库、不迁移。</div>"
            )
        body = f"""
{v1_notice}
<section class="panel">
  <h2>库概况</h2>
  <div class="cards">{cards}</div>
  <h3>各表行数</h3>
  {_table(["表名", "行数"], count_rows)}
</section>
<section class="panel">
  <h2>当前状态 <span class="count">{len(states)} 行 · 按物品/分记排序</span></h2>
  <p class="muted">视觉列与口述列分开显示，互不覆盖；细位置来自 positions 表。</p>
  {_table(
      ["物品", "分记", "视觉槽位", "视觉动作", "视觉时间", "置信度", "证据照片",
       "口述槽位", "口述动作", "口述时间", "口述原话", "细位置"],
      state_rows,
      "暂无记录",
  )}
</section>"""
        return 200, layout("overview", body)

    # -- 事件 -------------------------------------------------------------

    def _page_events(self, params):
        object_filter = _first(params, "object_id").strip()[:200]
        action_filter = _first(params, "action").strip()[:40]
        limit_raw = _first(params, "limit").strip()
        limit, limit_note = _parse_limit(limit_raw, default=100, low=1, high=500)

        with self.server.viewer_db.open() as conn:
            if not _table_exists(conn, "events"):
                rows = []
                cols = []
            else:
                cols = _column_names(conn, "events")
                sql = "SELECT * FROM events"
                conds = []
                args = []
                if object_filter:
                    conds.append("object_id = ?")
                    args.append(object_filter)
                if action_filter:
                    conds.append("action = ?")
                    args.append(action_filter)
                if conds:
                    sql += " WHERE " + " AND ".join(conds)
                order = "id" if "id" in cols else "rowid"
                sql += f" ORDER BY {order} DESC LIMIT ?"
                args.append(limit)
                rows = [_dict(row) for row in conn.execute(sql, args).fetchall()]

        filters_html = f"""
<form class="filters" method="get" action="/events">
  <label>物品（等值）<input name="object_id" value="{e(object_filter)}" placeholder="object_id"></label>
  <label>动作（等值）
    <select name="action">
      <option value="">全部</option>
      {''.join(f'<option value="{e(key)}"{" selected" if key == action_filter else ""}>{e(label)}（{e(key)}）</option>' for key, (label, _) in ACTION_BADGES.items())}
    </select>
  </label>
  <label>条数（1–500）<input name="limit" type="number" min="1" max="500" value="{e(limit)}"></label>
  <button type="submit">筛选</button>
  <a href="/events">清除</a>
</form>"""
        note = f'<div class="notice">{e(limit_note)}</div>' if limit_note else ""
        if action_filter and action_filter not in ACTION_BADGES:
            note += f'<div class="notice">动作筛选值“{e(action_filter)}”不在已知取值内，按等值匹配。</div>'
        table_rows = [
            [
                _cell(row.get("id")),
                _cell(_fmt_ts(row.get("ts"))),
                _cell(row.get("object_id")),
                _cell(row.get("instance_id")),
                _cell(row.get("slot_id")),
                _badge(row.get("action"), ACTION_BADGES),
                _badge(row.get("source"), SOURCE_BADGES),
                _cell(_fmt_conf(row.get("confidence"))),
                _cell(row.get("cam_id")),
                _cell(row.get("evidence_path")),
            ]
            for row in rows
        ]
        body = f"""
<section class="panel">
  <h2>最近事件 <span class="count">{len(rows)} 行 · 最多 {limit}</span></h2>
  <p class="muted">只做等值筛选与整数条数限制；不执行用户拼的 SQL。</p>
  {note}
  {filters_html}
  {_table(["id", "时间", "物品", "分记", "槽位", "动作", "来源", "置信度", "摄像头", "证据照片"], table_rows)}
</section>"""
        return 200, layout("events", body)

    # -- 位置 -------------------------------------------------------------

    def _page_positions(self, params):
        with self.server.viewer_db.open() as conn:
            exists = _table_exists(conn, "positions")
            cols = _column_names(conn, "positions") if exists else []
            rows = []
            if exists and cols:
                order = "slot_id" if "slot_id" in cols else "rowid"
                rows = [_dict(row) for row in conn.execute(f"SELECT * FROM positions ORDER BY {order}").fetchall()]
        colset = set(cols)
        missing = [field for field, _ in POSITION_FIELDS if field not in colset]
        table_rows = []
        fine_rows = []
        for row in rows:
            cells = [_cell(row.get(field)) for field, _ in POSITION_FIELDS]
            table_rows.append(cells)
            if any(row.get(field) for field in ("fine_location_text", "fine_location_confirmed_at", "fine_location_confirmed_by")):
                fine_rows.append(
                    [
                        _cell(row.get("slot_id")),
                        _cell(row.get("fine_location_text")),
                        _cell(_fmt_ts(row.get("fine_location_confirmed_at"))),
                        _cell(row.get("fine_location_confirmed_by")),
                    ]
                )
        notices = []
        if not exists:
            notices.append("当前库没有 positions 表（位置文件尚未同步入库）；下面显示字段说明与“暂无记录”。")
        elif missing:
            notices.append("当前 positions 表缺列：" + "、".join(missing) + "（查看器不改库结构）。")
        notice_html = "".join(f'<div class="notice">{e(text)}</div>' for text in notices)
        body = f"""
<section class="panel">
  <h2>位置表（表 36 全字段） <span class="count">{len(rows)} 行</span></h2>
  <p class="muted">现场照片路径只显示文字，不在页面内嵌照片；细位置三项单独列出。</p>
  {notice_html}
  {_table([label for _, label in POSITION_FIELDS], table_rows)}
</section>
<section class="panel">
  <h2>细位置确认 <span class="count">{len(fine_rows)} 行</span></h2>
  <p class="muted">细位置由界面确认后写入；未确认时保持空白，不预填提议内容。</p>
  {_table(["槽位", "细位置", "确认时间", "确认人"], fine_rows)}
</section>"""
        return 200, layout("positions", body)

    # -- 用药 -------------------------------------------------------------

    def _page_medications(self, params):
        now = _now_raw()
        with self.server.viewer_db.open() as conn:
            exists = _table_exists(conn, "medication_watchlist")
            rows = []
            if exists:
                order = "next_review_at, watch_id" if "next_review_at" in _column_names(conn, "medication_watchlist") else "watch_id"
                rows = [_dict(row) for row in conn.execute(f"SELECT * FROM medication_watchlist ORDER BY {order}").fetchall()]
        due = [row for row in rows if row.get("next_review_at") and str(row["next_review_at"]) <= now]
        table_rows = []
        for row in rows:
            next_review = _cell(_fmt_ts(row.get("next_review_at")))
            if row in due:
                next_review += ' <span class="badge warn">待梳理</span>'
            table_rows.append(
                [
                    _cell(row.get("watch_id")),
                    _cell(row.get("medicine_name")),
                    _cell(row.get("prescription_text")),
                    _cell(row.get("dose_time")),
                    _cell(_fmt_ts(row.get("confirmed_at"))),
                    _cell(row.get("confirmed_by")),
                    _cell(_fmt_ts(row.get("last_review_at"))),
                    next_review,
                    _badge(row.get("taken"), TAKEN_BADGES),
                    _cell(row.get("taken_source")),
                    _cell(_fmt_ts(row.get("taken_at"))),
                ]
            )
        notice = ""
        if not exists:
            notice = '<div class="notice">当前库没有 medication_watchlist 表；下面显示“暂无记录”。</div>'
        body = f"""
<section class="panel">
  <h2>用药清单 <span class="count">{len(rows)} 条 · 待梳理 {len(due)} 条</span></h2>
  <p class="muted">只记清单与本人自述“已服”；摄像头、开合、计划完成都不能把 taken 置 1。</p>
  {notice}
  {_table(
      ["编号", "药名", "处方/医嘱", "服药时间", "登记时间", "登记人", "上次梳理", "下次梳理", "是否已服", "已服来源", "已服时间"],
      table_rows,
  )}
</section>"""
        return 200, layout("medications", body)

    # -- 开合 -------------------------------------------------------------

    def _page_open_close(self, params):
        with self.server.viewer_db.open() as conn:
            exists = _table_exists(conn, "open_close_events")
            rows = []
            if exists:
                order = "id" if "id" in _column_names(conn, "open_close_events") else "rowid"
                rows = [_dict(row) for row in conn.execute(f"SELECT * FROM open_close_events ORDER BY {order} DESC").fetchall()]
        table_rows = [
            [
                _cell(row.get("id")),
                _cell(_fmt_ts(row.get("ts"))),
                _cell(row.get("room")),
                _cell(row.get("device")),
                _badge(row.get("state"), REED_BADGES),
                _cell(row.get("topic")),
            ]
            for row in rows
        ]
        notice = (
            '<div class="notice">本轮只做消息合法性与落库校验：不订阅 MQTT、不接硬件、默认不启用。'
            "MQTT 可能重复投递，表内行数不能当成开合次数。</div>"
        )
        if not exists:
            notice += '<div class="notice">当前库没有 open_close_events 表；下面显示“暂无记录”。</div>'
        body = f"""
<section class="panel">
  <h2>磁簧开合 <span class="count">{len(rows)} 行</span></h2>
  {notice}
  {_table(["id", "时间", "房间", "设备", "状态", "topic"], table_rows)}
</section>"""
        return 200, layout("open-close", body)

    # -- 删除日志 ---------------------------------------------------------

    def _page_deletions(self, params):
        with self.server.viewer_db.open() as conn:
            exists = _table_exists(conn, "event_deletions")
            rows = []
            if exists:
                order = "deletion_id" if "deletion_id" in _column_names(conn, "event_deletions") else "rowid"
                rows = [_dict(row) for row in conn.execute(f"SELECT * FROM event_deletions ORDER BY {order} DESC").fetchall()]
        table_rows = [
            [
                _cell(row.get("deletion_id")),
                _cell(row.get("event_id")),
                _cell(row.get("object_id")),
                _cell(row.get("instance_id")),
                _cell(_fmt_ts(row.get("event_ts"))),
                _badge(row.get("reason"), REASON_BADGES),
                _cell(_fmt_ts(row.get("deleted_at"))),
            ]
            for row in rows
        ]
        notice = (
            '<div class="notice">删除流程等 Q-DEL-1 定案后再做；本页只读展示日志，不提供删除操作。</div>'
        )
        if not exists:
            notice += '<div class="notice">当前库没有 event_deletions 表；下面显示“暂无记录”。</div>'
        body = f"""
<section class="panel">
  <h2>删除日志 <span class="count">{len(rows)} 行</span></h2>
  {notice}
  {_table(["删除编号", "事件 id", "物品", "分记", "事件时间", "原因", "删除时间"], table_rows)}
</section>"""
        return 200, layout("", body)

    # -- 向量 -------------------------------------------------------------

    def _page_vectors(self, params):
        with self.server.viewer_db.open() as conn:
            exists = _table_exists(conn, "recall_vectors")
            total = 0
            kinds = []
            rows = []
            if exists:
                cols = _column_names(conn, "recall_vectors")
                try:
                    total = int(conn.execute("SELECT COUNT(*) FROM recall_vectors").fetchone()[0])
                except sqlite3.Error:
                    total = 0
                if "kind" in cols:
                    kinds = [
                        (row[0], int(row[1]))
                        for row in conn.execute(
                            "SELECT kind, COUNT(*) FROM recall_vectors GROUP BY kind ORDER BY kind"
                        ).fetchall()
                    ]
                order = "vector_id" if "vector_id" in cols else "rowid"
                rows = [
                    _dict(row)
                    for row in conn.execute(
                        f"SELECT * FROM recall_vectors ORDER BY {order} DESC LIMIT 30"
                    ).fetchall()
                ]
        kind_line = " · ".join(f"{e(kind)} {count}" for kind, count in kinds) or "暂无记录"
        table_rows = [
            [
                _cell(row.get("vector_id")),
                _cell(row.get("kind")),
                _cell(row.get("event_id")),
                _cell(row.get("object_id")),
                _cell(row.get("instance_id")),
                _cell(row.get("source_text"), 220),
                _cell(row.get("embedding")),
                _cell(_fmt_ts(row.get("created_at"))),
            ]
            for row in rows
        ]
        notice = (
            '<div class="notice">向量行由 vec_memory 维护；本页只读。向量模型与阈值尚未用本户问句标定，'
            "不在此判断问答质量。</div>"
        )
        if not exists:
            notice += '<div class="notice">当前库没有 recall_vectors 表；下面显示“暂无记录”。</div>'
        body = f"""
<section class="panel">
  <h2>向量行 <span class="count">{total} 行 · 最近 {len(rows)} 行</span></h2>
  <p class="muted">按 kind：{kind_line}</p>
  {notice}
  {_table(["向量 id", "kind", "事件 id", "物品", "分记", "来源句", "embedding", "创建时间"], table_rows)}
</section>"""
        return 200, layout("", body)

    # -- 表结构 -----------------------------------------------------------

    def _page_schema(self, params):
        with self.server.viewer_db.open() as conn:
            table_rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
            ).fetchall()
            views = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'view' ORDER BY name"
            ).fetchall()
            indexes = conn.execute(
                "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index' ORDER BY tbl_name, name"
            ).fetchall()

            sections = []
            for row in table_rows:
                name = row["name"]
                count, count_note = _table_count(conn, name)
                cols, col_note = _columns(conn, name)
                notes = [note for note in (count_note, col_note) if note]
                count_html = e(count) if count is not None else '<span class="muted">不可统计</span>'
                col_table = _table(
                    ["序号", "列名", "类型", "非空", "默认值", "主键"],
                    [
                        [
                            _cell(col["cid"]),
                            _cell(col["name"]),
                            _cell(col["type"]),
                            _cell("是" if col["notnull"] else "否"),
                            _cell(col["dflt_value"]),
                            _cell("是" if col["pk"] else "否"),
                        ]
                        for col in cols
                    ],
                    "没有列信息",
                )
                sql_text = row["sql"] or ""
                index_items = [idx for idx in indexes if idx["tbl_name"] == name]
                index_html = ""
                if index_items:
                    parts = []
                    for idx in index_items:
                        if idx["sql"]:
                            parts.append(
                                f'<details><summary>{e(idx["name"])}</summary><pre>{e(idx["sql"])}</pre></details>'
                            )
                        else:
                            parts.append(f'<span class="muted">{e(idx["name"])}（自动索引）</span>')
                    index_html = "<h3>索引</h3>" + "".join(parts)
                note_html = f'<p class="muted">{"；".join(e(note) for note in notes)}</p>' if notes else ""
                sections.append(
                    f"""
<section class="panel">
  <h2>{e(name)} <span class="count">{count_html} 行</span></h2>
  {note_html}
  {col_table}
  <details>
    <summary>建表 SQL</summary>
    <pre>{e(sql_text) if sql_text else "（sqlite_master 没有记录 SQL）"}</pre>
  </details>
  {index_html}
</section>"""
                )
            view_sections = ""
            if views:
                view_sections = '<section class="panel"><h2>视图</h2>' + "".join(
                    f'<details><summary>{e(view["name"])}</summary><pre>{e(view["sql"] or "")}</pre></details>'
                    for view in views
                ) + "</section>"
        body = f"""
<section class="panel">
  <h2>表结构 <span class="count">{len(table_rows)} 张表 · {len(views)} 个视图</span></h2>
  <p class="muted">来自 sqlite_master、PRAGMA table_info 与只读行数统计；虚拟表缺扩展时只标“不可统计”，不影响其他表。</p>
</section>
{''.join(sections) if sections else '<section class="panel"><h2>表结构</h2><p>库里还没有表。</p></section>'}
{view_sections}"""
        return 200, layout("schema", body)

    # -- 原始表 -----------------------------------------------------------

    def _page_table(self, params):
        name = _first(params, "name").strip()
        if name not in TABLE_WHITELIST:
            allowed = "、".join(TABLE_WHITELIST)
            raise HttpError(404, f"表名不在白名单内。只允许：{allowed}")
        limit, limit_note = _parse_limit(_first(params, "limit"), default=50, low=1, high=200)
        with self.server.viewer_db.open() as conn:
            if not _table_exists(conn, name):
                body = f"""
<section class="panel">
  <h2>{e(name)} <span class="count">表不存在</span></h2>
  <p class="notice">当前库里没有这张表（白名单内，但库未建此表）；查看器不建表、不迁移。</p>
  {_table(["结果"], [], "暂无记录")}
</section>"""
                return 200, layout("", body)
            cols = _column_names(conn, name)
            count, _ = _table_count(conn, name)
            rows = [_dict(row) for row in conn.execute(f"SELECT * FROM {qi(name)} LIMIT ?", (limit,)).fetchall()]
        note = f'<div class="notice">{e(limit_note)}</div>' if limit_note else ""
        table_rows = [[_cell(row.get(col)) for col in cols] for row in rows]
        body = f"""
<section class="panel">
  <h2>{e(name)} <span class="count">{e(count) if count is not None else "—"} 行 · 显示最多 {limit} 行</span></h2>
  <p class="muted">白名单表名、整数条数限制；只读查询，不执行用户 SQL。可改 <code>limit</code>（1–200）。</p>
  {note}
  {_table(cols, table_rows, "暂无记录")}
</section>"""
        return 200, layout("", body)

    # -- JSON 摘要 --------------------------------------------------------

    def _api_summary(self):
        now = datetime.now(SHANGHAI)
        with self.server.viewer_db.open() as conn:
            tables = _table_rows_summary(conn)

            def count_of(name: str) -> int:
                if not _table_exists(conn, name):
                    return 0
                count, _ = _table_count(conn, name)
                return int(count or 0)

            states_count = count_of("object_states")
            events_count = count_of("events")
            positions_count = count_of("positions")
            medications_due = 0
            if _table_exists(conn, "medication_watchlist") and "next_review_at" in _column_names(conn, "medication_watchlist"):
                medications_due = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM medication_watchlist "
                        "WHERE next_review_at IS NOT NULL AND next_review_at <= ?",
                        (_now_raw(),),
                    ).fetchone()[0]
                )
        payload = {
            "db_path": str(self.server.viewer_db.path),
            "db_size_bytes": self.server.viewer_db.path.stat().st_size,
            "sqlite_version": sqlite3.sqlite_version,
            "read_only": True,
            "tables": tables,
            "states_count": states_count,
            "events_count": events_count,
            "positions_count": positions_count,
            "medications_due_count": medications_due,
            "generated_at": now.isoformat(timespec="seconds"),
            "timezone": "Asia/Shanghai",
            "evidence_enabled": bool(self.server.evidence_enabled),
        }
        self._send_json(200, payload)

    # -- 证据照片 ---------------------------------------------------------

    def _serve_evidence(self, params):
        if not self.server.evidence_enabled:
            raise HttpError(
                403,
                "证据照片端点默认关闭。需要排查时用 --evidence 启动；页面本身不内嵌照片。",
            )
        raw = _first(params, "path")
        if not raw:
            raise HttpError(404, "缺少 path 参数。")
        if len(raw) > 1024 or "\x00" in raw:
            raise HttpError(404, "路径不合法。")
        if raw.startswith(("/", "\\")):
            raise HttpError(404, "不接受绝对路径。")
        parts = [part for part in re.split(r"[\\/]+", raw) if part]
        if any(part == ".." for part in parts):
            raise HttpError(404, "不接受包含 .. 的路径。")
        candidate_path = Path(raw)
        if candidate_path.is_absolute() or candidate_path.drive:
            raise HttpError(404, "不接受绝对路径。")
        try:
            candidate = (self.server.root / raw).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            raise HttpError(404, "照片不存在。") from None
        if not candidate.is_file():
            raise HttpError(404, "照片不存在。")  # 目录不列
        if not any(_is_relative(candidate, root) for root in self.server.evidence_roots):
            raise HttpError(404, "照片不在允许目录内。")
        content_type = IMAGE_SUFFIXES.get(candidate.suffix.lower())
        if content_type is None:
            raise HttpError(404, "只允许 jpg/jpeg/png 图片。")
        try:
            data = candidate.read_bytes()
        except OSError:
            raise HttpError(404, "照片无法读取。") from None
        self._send_bytes(200, content_type, data)


def _parse_limit(raw, default: int, low: int, high: int):
    """整数条数限制：非法值回默认，超界夹住；返回 (值, 说明)。"""
    text = (raw or "").strip()
    if text == "":
        return default, ""
    try:
        value = int(text, 10)
    except ValueError:
        return default, f"limit“{text}”不是整数，已按 {default} 处理。"
    clamped = max(low, min(high, value))
    if clamped != value:
        return clamped, f"limit 超出 {low}–{high}，已夹到 {clamped}。"
    return clamped, ""


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------


def validate_host(value: str) -> str:
    text = (value or "").strip().lower()
    if text in {"127.0.0.1", "localhost"}:
        return "127.0.0.1"
    raise ValueError("只允许绑定 127.0.0.1 或 localhost（拒绝 0.0.0.0 与外部地址）")


def build_server(
    db_path,
    host: str = "127.0.0.1",
    port: int = 8765,
    enable_evidence: bool = False,
    root=None,
    evidence_roots=None,
) -> ViewerHTTPServer:
    bind_host = validate_host(host)
    root_path = Path(root).expanduser().resolve(strict=False) if root else ROOT
    db = ReadOnlyDB(db_path)
    allowed = [root_path / "data" / "evidence", root_path / "data" / "acceptance"]
    for extra in evidence_roots or []:
        candidate = Path(extra).expanduser()
        if not candidate.is_absolute():
            candidate = root_path / candidate
        allowed.append(candidate)
    server = ViewerHTTPServer((bind_host, int(port)), ViewerHandler)
    server.viewer_db = db
    server.root = root_path
    server.evidence_enabled = bool(enable_evidence)
    server.evidence_roots = tuple(path.resolve(strict=False) for path in allowed)
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="webapp/server.py",
        description=(
            "家庭记忆库 · 本机只读查看器。用标准库 http.server 只读打开 SQLite 记忆库，"
            "在浏览器里查看状态、事件、位置、用药、开合、删除日志、向量与表结构。"
            "不是最终老人界面（Q-PE-5 未定）；不写库、不建表、不迁移。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  .\\\\.venv\\\\Scripts\\\\python.exe webapp\\\\server.py --db data\\\\memory.db --port 8765\n"
            "  .\\\\.venv\\\\Scripts\\\\python.exe webapp\\\\server.py --db data\\\\memory.db --port 8765 --evidence\n"
        ),
    )
    parser.add_argument("--db", default=None, help="SQLite 记忆库路径（默认 <root>/data/memory.db）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765；0 表示临时端口）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，只能 127.0.0.1 或 localhost")
    parser.add_argument("--evidence", action="store_true", help="启用 /evidence 照片端点（默认关闭）")
    parser.add_argument("--root", default=None, help="项目根（默认本文件上一级）；证据相对路径按它解析")
    parser.add_argument(
        "--evidence-root",
        action="append",
        default=None,
        metavar="DIR",
        help="额外允许的证据根（可重复；相对路径按 --root 解析）",
    )
    args = parser.parse_args(argv)

    try:
        host = validate_host(args.host)
    except ValueError as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 2
    if not 0 <= args.port <= 65535:
        print(f"启动失败：端口必须在 0–65535：{args.port}", file=sys.stderr)
        return 2

    root = Path(args.root).expanduser().resolve(strict=False) if args.root else ROOT
    db_path = Path(args.db).expanduser() if args.db else root / "data" / "memory.db"
    if not db_path.is_absolute():
        db_path = (Path.cwd() / db_path).resolve(strict=False)
    if not db_path.is_file():
        print(f"启动失败：数据库不存在：{db_path}（查看器只读，不会创建）", file=sys.stderr)
        return 2

    try:
        server = build_server(
            db_path,
            host=host,
            port=args.port,
            enable_evidence=args.evidence,
            root=root,
            evidence_roots=args.evidence_root,
        )
    except (OSError, DatabaseUnavailable) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 2

    bound_host, bound_port = server.server_address[:2]
    print("家庭记忆库 · 本机只读查看器")
    print(f"地址：http://{bound_host}:{bound_port}/")
    print(f"数据库（只读）：{server.viewer_db.path}")
    if server.evidence_enabled:
        print("证据照片端点：已开启（仅允许目录内的 jpg/jpeg/png；页面不内嵌照片）")
    else:
        print("证据照片端点：默认关闭（加 --evidence 才开启）")
    print("按 Ctrl+C 退出。")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())