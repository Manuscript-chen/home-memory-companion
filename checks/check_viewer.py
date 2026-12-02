"""t20 自检：本机只读 Web 查看器。

只写临时目录：优先系统临时目录；系统临时目录不可写时，可用环境变量
``VIEWER_CHECK_DIR`` 指定一个可写目录。真实 ``data/memory.db`` 与
``data/evidence/`` 只在最后做一次只读概览，并在开始/结束各取一次
sha256 + mtime 指纹对比，必须一致。

运行：.venv\\Scripts\\python.exe checks\\check_viewer.py
通过时打印：查看器自检：N/N 通过
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import isolation  # noqa: E402
import memory  # noqa: E402
import positions  # noqa: E402
from webapp import server as viewer  # noqa: E402

SERVER = ROOT / "webapp" / "server.py"

# 1x1 像素的真实 JPEG（FFD8FF 开头、FFD9 结尾），不引用真实证据照片。
JPEG_BYTES = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRof"
    "Hh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAAB"
    "AAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)
# 1x1 透明 PNG，用于验证 .png 后缀与 image/png。
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

TS1 = "2026-11-29T09:00:01"
TS2 = "2026-11-29T09:05:02"
TS3 = "2026-11-29T09:10:03"
TS4 = "2026-11-29T09:15:04"
TS5 = "2026-11-29T09:20:05"

PAYLOAD = "<script>alert(1)</script>"

CASES = []
_META = {}


def case(fn):
    CASES.append(fn)
    return fn


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _file_fp(path: Path):
    if not path.exists():
        return None
    stat = path.stat()
    return {
        "path": str(path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": _sha256(path),
    }


def _tree_fp(root: Path):
    if not root.exists():
        return []
    items = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            stat = path.stat()
            items.append(
                (str(path.relative_to(root)), stat.st_size, stat.st_mtime_ns, _sha256(path))
            )
    return items


def _http(port: int, path: str, timeout: float = 10.0):
    url = f"http://127.0.0.1:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _text(port: int, path: str):
    status, headers, body = _http(port, path)
    return status, headers, body.decode("utf-8", "replace")


def _json(port: int, path: str):
    status, headers, body = _http(port, path)
    return status, headers, json.loads(body.decode("utf-8"))


def _start_server(db_path: Path, root: Path, evidence: bool = False):
    server = viewer.build_server(
        db_path,
        host="127.0.0.1",
        port=0,
        enable_evidence=evidence,
        root=root,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, int(server.server_address[1]), thread


def _stop_server(server):
    if server is not None:
        server.shutdown()
        server.server_close()


def _run_cli(args, timeout=60):
    return subprocess.run(
        [sys.executable, str(SERVER)] + list(args),
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_http(port: int, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, _, _ = _http(port, "/api/summary", timeout=1.0)
            if status == 200:
                return True
        except (urllib.error.URLError, ConnectionError, OSError):
            pass
        time.sleep(0.1)
    return False


def _insert_position(conn, row):
    columns = [field for field, _ in viewer.POSITION_FIELDS]
    conn.execute(
        f"INSERT INTO positions ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        tuple(row.get(column) for column in columns),
    )


# ---------------------------------------------------------------------------
# 准备隔离库与临时证据
# ---------------------------------------------------------------------------


def _seed_database(db_path: Path) -> None:
    conn = memory.connect(db_path)
    try:
        # 自检不需要嵌入模型：只验证查看器，不跑向量计算。
        import vec_memory

        vec_memory.RECALL["enabled"] = False
        with contextlib.redirect_stdout(io.StringIO()):
            memory.apply_event(
                conn,
                TS1,
                "钥匙",
                "entry.cabinet.top",
                "placed",
                0.93,
                "cam_entry",
                "data/evidence/pic.jpg",
                instance_id=1,
            )
            memory.apply_event(
                conn,
                TS2,
                "钥匙",
                "study.drawer.2",
                "placed",
                0.88,
                "cam_entry",
                "data/evidence/pic.jpg",
                instance_id=2,
            )
            memory.apply_event(
                conn,
                TS3,
                "药盒",
                "dining.table",
                "removed",
                0.81,
                "cam_dining",
                "data/evidence/pic.jpg",
            )

        # 测试库直接写入一条“已确认口述”，用于验证状态表只展示确认后的口述。
        conn.execute(
            "UPDATE object_states SET slot_id_speech=?, action_speech=?, ts_speech=?, utterance=? "
            "WHERE object_id=? AND instance_id=?",
            ("entry.cabinet.top", "removed", "2026-11-29T10:15", "钥匙放在玄关柜了", "钥匙", 1),
        )

        positions.ensure_table(conn)
        _insert_position(
            conn,
            {
                "slot_id": "entry.cabinet.top",
                "cam_id": "cam_entry",
                "area_name": "玄关",
                "install_corner": "柜面左上方",
                "install_height_m": 1.5,
                "tilt_deg": 30.0,
                "coverage_note": PAYLOAD,
                "install_photo_path": "data/acceptance/site.jpg",
                "answer_place_name": "玄关柜",
                "fine_location_text": "鞋柜第二层",
                "fine_location_confirmed_at": "2026-11-20T10:00:00",
                "fine_location_confirmed_by": "女儿",
            },
        )
        _insert_position(
            conn,
            {
                "slot_id": "study.drawer.2",
                "cam_id": "cam_study",
                "area_name": "书房",
                "install_corner": "",
                "install_height_m": None,
                "tilt_deg": None,
                "coverage_note": "书桌抽屉区域。",
                "install_photo_path": "",
                "answer_place_name": "书桌抽屉",
                "fine_location_text": "",
                "fine_location_confirmed_at": "",
                "fine_location_confirmed_by": "",
            },
        )
        _insert_position(
            conn,
            {
                "slot_id": "dining.table",
                "cam_id": "cam_dining",
                "area_name": "餐厅",
                "install_corner": "",
                "install_height_m": None,
                "tilt_deg": None,
                "coverage_note": "餐桌区域。",
                "install_photo_path": "",
                "answer_place_name": "餐桌",
                "fine_location_text": "餐桌左边抽屉",
                "fine_location_confirmed_at": "2026-11-21T09:30:00",
                "fine_location_confirmed_by": "本人",
            },
        )

        memory.add_medication(
            conn,
            "降压药",
            PAYLOAD + " 每日一片",
            "08:00",
            "2026-01-01T08:00",
            "女儿",
            next_review_at="2026-01-08T08:00",
        )
        memory.accept_reed(conn, "home/entry/cabinet/open", 1, "open", TS4)
        conn.execute(
            "INSERT INTO event_deletions (event_id, object_id, instance_id, event_ts, reason, deleted_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (3, "药盒", 1, TS3, "auto_forget", TS5),
        )
        conn.execute(
            "INSERT INTO recall_vectors (kind, event_id, object_id, instance_id, source_text, embedding, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("event", 1, "钥匙", 1, "钥匙放在玄关柜", b"\x00\x01\x02\x03", TS5),
        )
        conn.commit()
    finally:
        conn.close()


def _prepare():
    tmp_parent = os.environ.get("VIEWER_CHECK_DIR")
    if tmp_parent:
        Path(tmp_parent).expanduser().mkdir(parents=True, exist_ok=True)
    tmp = Path(
        tempfile.mkdtemp(prefix="viewer-check-", dir=tmp_parent or None)
    ).resolve()
    _META["tmp"] = tmp
    (tmp / "data" / "evidence").mkdir(parents=True)
    (tmp / "data" / "acceptance").mkdir(parents=True)
    # 摄像头/词表配置只读取，复制到隔离根，避免页面测试碰到真实路径。
    shutil.copytree(ROOT / "config", tmp / "config")
    db_path = tmp / "data" / "memory.db"
    _seed_database(db_path)
    _META["db"] = db_path

    jpg = tmp / "data" / "evidence" / "pic.jpg"
    jpg.write_bytes(JPEG_BYTES)
    (tmp / "data" / "evidence" / "pic.jpeg").write_bytes(JPEG_BYTES)
    (tmp / "data" / "evidence" / "pic.png").write_bytes(PNG_BYTES)
    (tmp / "data" / "acceptance" / "site.jpg").write_bytes(JPEG_BYTES)
    (tmp / "data" / "evidence" / "note.txt").write_text("不是图片", encoding="utf-8")
    outside = tmp / "outside.jpg"
    outside.write_bytes(JPEG_BYTES)
    link = tmp / "data" / "evidence" / "link.jpg"
    try:
        os.symlink(outside, link)
        _META["symlink"] = True
    except OSError:
        _META["symlink"] = False
    _META["jpg"] = jpg
    _META["outside"] = outside

    _META["real_before"] = _file_fp(isolation.REAL_DB)
    _META["real_evidence_before"] = _tree_fp(isolation.REAL_EVIDENCE)
    _META["temp_db_before"] = _file_fp(db_path)

    server, port, thread = _start_server(db_path, tmp, evidence=False)
    _META.update(server=server, port=port, thread=thread)
    ev_server, ev_port, ev_thread = _start_server(db_path, tmp, evidence=True)
    _META.update(ev_server=ev_server, ev_port=ev_port, ev_thread=ev_thread)


# ---------------------------------------------------------------------------
# 用例
# ---------------------------------------------------------------------------


@case
def case_py_compile():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "py_compile",
            str(ROOT / "webapp" / "server.py"),
            str(ROOT / "webapp" / "console.py"),
            str(ROOT / "webapp" / "__init__.py"),
            str(HERE / "check_viewer.py"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr


@case
def case_help_and_cli_guards():
    result = _run_cli(["--help"])
    assert result.returncode == 0, result.stderr
    assert "--evidence" in result.stdout, result.stdout
    assert "只读" in result.stdout, result.stdout

    assert viewer.validate_host("localhost") == "127.0.0.1"
    assert viewer.validate_host("127.0.0.1") == "127.0.0.1"
    for bad in ("0.0.0.0", "192.168.1.10", "::", ""):
        try:
            viewer.validate_host(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"本应拒绝监听地址：{bad!r}")

    guarded = _run_cli(["--db", str(_META["db"]), "--host", "0.0.0.0", "--port", "0"])
    assert guarded.returncode == 2, (guarded.returncode, guarded.stderr)
    assert "只允许" in guarded.stderr, guarded.stderr

    missing = _run_cli(["--db", str(_META["tmp"] / "no-such.db"), "--port", "0"])
    assert missing.returncode == 2, (missing.returncode, missing.stderr)
    assert "数据库不存在" in missing.stderr, missing.stderr


@case
def case_console_shell():
    status, headers, body = _text(_META["port"], "/")
    assert status == 200, status
    assert "text/html; charset=utf-8" in headers.get("Content-Type", ""), headers
    assert viewer.PAGE_TITLE in body
    assert "Q-PE-5 未定" in body and "Q-V-04 未定" in body
    assert "只读" in body and "照片默认不显示" in body
    for tab in ("概览", "历史", "摄像头", "白名单", "维护说明"):
        assert tab in body, tab
    for marker in (
        'id="category-grid"',
        'id="states-body"',
        'id="recent-feed"',
        'id="timeline"',
        'id="camera-grid"',
        'id="whitelist-cameras"',
        'id="lightbox"',
        'id="toast"',
    ):
        assert marker in body, marker
    for marker in ("口述动作", "口述时间", "口述原话", "只有已确认的口述", 'colspan="11"'):
        assert marker in body, marker
    assert "/static/console.css" in body
    assert "/static/console.js" in body
    assert "/static/favicon.svg" in body
    assert "http://" not in body and "https://" not in body, "页面出现了外部资源"
    assert body.count("<script") == 1, "只应有一个外链脚本"
    assert '<script src="/static/console.js"' in body
    assert "<script>" not in body, "不应有内联脚本"
    assert PAYLOAD not in body, "库内容不应内嵌进控制台骨架"
    assert "USER" not in body and "PASS" not in body, "页面泄漏了占位凭据字样"
    csp = headers.get("Content-Security-Policy", "")
    assert "script-src 'self'" in csp, csp
    assert "unsafe-eval" not in csp, csp
    assert "connect-src 'self'" in csp, csp


@case
def case_static_assets():
    status, headers, body = _http(_META["port"], "/static/console.css")
    assert status == 200, status
    assert "text/css" in headers.get("Content-Type", ""), headers
    assert "--paper" in body.decode("utf-8")

    status, headers, body = _http(_META["port"], "/static/console.js")
    assert status == 200, status
    assert "javascript" in headers.get("Content-Type", ""), headers
    script = body.decode("utf-8")
    for helper in ("renderOverview", "loadEvents", "renderCameras", "renderWhitelist"):
        assert helper in script, helper
    for field in ("action_speech", "ts_speech", "utterance"):
        assert field in script, field
    assert ".innerHTML" not in script, "前端不应拼 innerHTML"
    assert "eval(" not in script, "前端不应 eval"
    assert "http://" not in script and "https://" not in script, "前端不应有外部地址"

    status, headers, body = _http(_META["port"], "/static/favicon.svg")
    assert status == 200, status
    assert "image/svg" in headers.get("Content-Type", ""), headers

    for path in ("/static/../server.py", "/static/nope.js", "/static/"):
        status, _, _ = _http(_META["port"], path)
        assert status == 404, (path, status)


@case
def case_overview_page():
    status, _, body = _text(_META["port"], "/overview")
    assert status == 200, status
    assert viewer.PAGE_TITLE in body
    assert "Q-PE-5 未定" in body
    assert "只读" in body
    for nav in ("概览", "事件", "位置", "用药", "开合", "表结构"):
        assert nav in body, nav
    assert "各表行数" in body
    assert "events" in body and "object_states" in body
    assert "钥匙" in body and "药盒" in body
    assert "entry.cabinet.top" in body
    assert "鞋柜第二层" in body
    assert "放下" in body and "拿走" in body
    assert "0.930" in body
    assert "data/evidence/pic.jpg" in body
    assert "女儿" in body
    assert "控制台" in body, "旧版导航应能回到控制台"


@case
def case_events_page():
    status, _, body = _text(_META["port"], "/events")
    assert status == 200, status
    assert "最近事件" in body
    assert "2026-11-29" in body
    assert "钥匙" in body and "药盒" in body
    assert "拿走" in body and "放下" in body
    assert "摄像头" in body
    assert "0.930" in body
    assert "cam_entry" in body
    assert "data/evidence/pic.jpg" in body

    status, _, filtered = _text(
        _META["port"], "/events?object_id=%E9%92%A5%E5%8C%99&action=placed&limit=5"
    )
    assert status == 200, status
    assert "钥匙" in filtered
    assert "药盒" not in filtered, "等值筛选没生效"
    assert "最多 5" in filtered

    status, _, clamped = _text(_META["port"], "/events?limit=99999")
    assert status == 200, status
    assert "已夹到 500" in clamped, clamped[:400]

    status, _, bad_limit = _text(_META["port"], "/events?limit=abc")
    assert status == 200, status
    assert "不是整数" in bad_limit


@case
def case_positions_page():
    status, _, body = _text(_META["port"], "/positions")
    assert status == 200, status
    assert "位置表（表 36 全字段）" in body
    for _, label in viewer.POSITION_FIELDS:
        assert label in body, label
    assert "鞋柜第二层" in body
    assert "餐桌左边抽屉" in body
    assert "女儿" in body
    assert "data/acceptance/site.jpg" in body
    assert "<img" not in body, "位置页不应内嵌照片"
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body, "覆盖说明没有转义"
    assert PAYLOAD not in body, "库内容原样出现在 HTML 里"


@case
def case_medications_page():
    status, _, body = _text(_META["port"], "/medications")
    assert status == 200, status
    assert "用药清单" in body
    assert "降压药" in body
    assert "08:00" in body
    assert "待梳理" in body
    assert "未记录" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body, "处方内容没有转义"
    assert PAYLOAD not in body, "库内容原样出现在 HTML 里"


@case
def case_open_close_page():
    status, _, body = _text(_META["port"], "/open-close")
    assert status == 200, status
    assert "磁簧开合" in body
    assert "home/entry/cabinet/open" in body
    assert "entry" in body and "cabinet" in body
    assert "不订阅 MQTT" in body
    assert "不能当成开合次数" in body


@case
def case_deletions_page():
    status, _, body = _text(_META["port"], "/deletions")
    assert status == 200, status
    assert "删除日志" in body
    assert "药盒" in body
    assert "自动遗忘" in body
    assert "Q-DEL-1" in body


@case
def case_vectors_page():
    status, _, body = _text(_META["port"], "/vectors")
    assert status == 200, status
    assert "向量行" in body
    assert "钥匙放在玄关柜" in body
    assert "二进制 4 字节" in body
    assert "event 1" in body


@case
def case_schema_page():
    status, _, body = _text(_META["port"], "/schema")
    assert status == 200, status
    assert "表结构" in body
    for name in (
        "events",
        "object_states",
        "positions",
        "medication_watchlist",
        "open_close_events",
        "event_deletions",
        "recall_vectors",
        "sqlite_master",
    ):
        assert name in body, name
    assert "建表 SQL" in body
    assert "PRAGMA table_info" in body
    assert "instance_id" in body


@case
def case_raw_table_page():
    status, _, body = _text(_META["port"], "/table?name=events")
    assert status == 200, status
    assert "钥匙" in body and "药盒" in body
    assert "data/evidence/pic.jpg" in body

    status, _, body = _text(_META["port"], "/table?name=positions")
    assert status == 200, status
    assert "鞋柜第二层" in body

    status, _, body = _text(_META["port"], "/table?name=events&limit=99999")
    assert status == 200, status
    assert "已夹到 200" in body, body[:400]

    status, _, body = _text(_META["port"], "/table?name=events&limit=abc")
    assert status == 200, status
    assert "不是整数" in body

    status, _, body = _text(_META["port"], "/table?name=events&limit=0")
    assert status == 200, status
    assert "显示最多 1 行" in body, body[:400]

    status, _, body = _text(_META["port"], "/table?name=sqlite_master")
    assert status == 404, status
    assert "白名单" in body

    status, _, body = _text(_META["port"], "/no-such-route")
    assert status == 404, status
    assert "页面不存在" in body


@case
def case_summary_api():
    status, headers, payload = _json(_META["port"], "/api/summary")
    assert status == 200, status
    assert "application/json" in headers.get("Content-Type", ""), headers
    assert payload["db_path"] == str(_META["db"])
    assert payload["read_only"] is True
    assert payload["timezone"] == "Asia/Shanghai"
    assert payload["generated_at"].endswith("+08:00"), payload["generated_at"]
    assert payload["states_count"] == 3, payload
    assert payload["events_count"] == 3, payload
    assert payload["positions_count"] == 3, payload
    assert payload["medications_due_count"] == 1, payload
    assert payload["evidence_enabled"] is False
    names = {item["name"]: item for item in payload["tables"]}
    assert names["events"]["rows"] == 3, names
    assert names["object_states"]["rows"] == 3, names
    assert names["positions"]["rows"] == 3, names


@case
def case_console_overview_api():
    status, headers, payload = _json(_META["port"], "/api/overview")
    assert status == 200, status
    assert "application/json" in headers.get("Content-Type", ""), headers
    assert payload["read_only"] is True
    assert payload["db"]["read_only"] is True
    assert payload["db"]["path"] == str(_META["db"])
    assert payload["db"]["size_bytes"] > 0
    assert payload["db"]["sqlite_version"]
    counts = payload["counts"]
    assert counts["states"] == 3, counts
    assert counts["events"] == 3, counts
    assert counts["positions"] == 3, counts
    assert counts["medications"] == 1 and counts["medications_due"] == 1, counts
    keys = [card["key"] for card in payload["categories"]]
    assert keys == ["objects", "positions", "medications", "open_close", "deletions", "vectors", "events"], keys
    assert len(payload["states"]) == 3, payload["states"]
    assert payload["states"][0]["object_id"]
    assert "instance_id" in payload["states"][0]
    for field in ("action_speech", "ts_speech", "utterance"):
        assert field in payload["states"][0], field
    confirmed = [item for item in payload["states"] if item.get("utterance")]
    assert len(confirmed) == 1, confirmed
    assert confirmed[0]["object_id"] == "钥匙" and confirmed[0]["action_speech"] == "removed", confirmed
    assert confirmed[0]["ts_speech"] == "2026-11-29T10:15", confirmed
    assert payload["recent_events"] and payload["recent_events"][0]["id"]
    assert payload["activity"] and payload["activity"][0]["count"] >= 1
    assert payload["cameras"] == {"total": 3, "placeholder": 3, "ready": 0, "offline": 0}, payload["cameras"]
    assert payload["health"]["status"] in ("ok", "warn"), payload["health"]
    assert payload["health"]["notes"], payload["health"]
    assert "events" in payload["viewer_tables"]
    assert payload["evidence_enabled"] is False
    raw = json.dumps(payload, ensure_ascii=False)
    assert "USER" not in raw and "PASS" not in raw, "overview JSON 泄漏占位凭据字样"


@case
def case_console_events_api():
    status, headers, payload = _json(_META["port"], "/api/events")
    assert status == 200, status
    assert "application/json" in headers.get("Content-Type", ""), headers
    assert payload["total"] == 3, payload
    assert len(payload["items"]) == 3, payload
    assert payload["limit"] == 50, payload
    for item in payload["items"]:
        assert item["evidence_state"] == "disabled", item
        assert item["evidence_url"] is None, item
        assert item["object_id"] in ("钥匙", "药盒"), item
    assert payload["filters"]["object_id"] == ""

    status, _, payload = _json(
        _META["port"], "/api/events?object_id=%E9%92%A5%E5%8C%99&action=placed&limit=2"
    )
    assert status == 200, status
    assert payload["total"] == 2, payload
    assert len(payload["items"]) == 2, payload
    assert all(item["object_id"] == "钥匙" and item["action"] == "placed" for item in payload["items"])
    assert payload["has_more"] is False, payload

    status, _, payload = _json(_META["port"], "/api/events?action=removed")
    assert status == 200 and payload["total"] == 1, payload
    assert payload["items"][0]["object_id"] == "药盒"

    status, _, payload = _json(_META["port"], "/api/events?date=2026-11-29")
    assert status == 200 and payload["total"] == 3, payload

    status, _, payload = _json(_META["port"], "/api/events?limit=1")
    assert status == 200 and payload["limit"] == 1 and payload["has_more"] is True, payload

    status, _, payload = _json(_META["port"], "/api/events?limit=99999")
    assert status == 200 and payload["limit"] == 200, payload

    status, _, payload = _json(_META["port"], "/api/events?limit=abc")
    assert status == 400, status
    assert payload["error"]["code"] == "bad_limit", payload

    status, _, payload = _json(_META["port"], "/api/events?offset=abc")
    assert status == 400 and payload["error"]["code"] == "bad_offset", payload

    status, _, payload = _json(_META["port"], "/api/events?date=not-a-date")
    assert status == 400 and payload["error"]["code"] == "bad_date", payload


@case
def case_console_cameras_api():
    status, headers, payload = _json(_META["port"], "/api/cameras")
    assert status == 200, status
    assert "application/json" in headers.get("Content-Type", ""), headers
    assert payload["config"]["loaded"] is True, payload["config"]
    cameras = payload["cameras"]
    assert len(cameras) == 3, cameras
    assert {camera["id"] for camera in cameras} == {"cam_entry", "cam_coffee", "cam_dining"}
    for camera in cameras:
        assert camera["status"] == "placeholder", camera
        assert camera["online"] is None, camera
        assert camera["snapshot_available"] is False, camera
        assert camera["rtsp"]["placeholder"] is True, camera
        assert camera["trigger_image"] is None, camera
        assert "@" not in camera["rtsp"]["masked"], camera
        assert "USER" not in camera["rtsp"]["masked"] and "PASS" not in camera["rtsp"]["masked"]
        assert isinstance(camera["recent_events"], list), camera
        assert camera["status_detail"].find("未配置真实账号") >= 0, camera
    raw = json.dumps(payload, ensure_ascii=False)
    assert "USER" not in raw and "PASS" not in raw, "摄像头 JSON 泄漏占位凭据字样"

    status, _, payload = _json(_META["port"], "/api/cameras/cam_entry/snapshot")
    assert status == 409, (status, payload)
    assert payload["error"]["code"] == "placeholder_rtsp", payload
    assert "未配置真实账号" in payload["error"]["message"], payload

    status, _, payload = _json(_META["port"], "/api/cameras/no-such-camera/snapshot")
    assert status == 404, (status, payload)
    assert payload["error"]["code"] == "camera_not_found", payload


@case
def case_console_whitelist_api():
    status, headers, payload = _json(_META["port"], "/api/whitelist")
    assert status == 200, status
    assert "application/json" in headers.get("Content-Type", ""), headers
    assert payload["person_whitelist"] is False, payload
    assert len(payload["cameras"]) == 3, payload
    by_id = {camera["id"]: camera for camera in payload["cameras"]}
    assert by_id["cam_entry"]["objects"][0]["canonical_name"] == "钥匙"
    assert by_id["cam_dining"]["objects"][0]["canonical_name"] == "药盒"
    assert by_id["cam_entry"]["objects"][0]["known"] is True
    vocab_names = {item["canonical_name"] for item in payload["vocab_objects"]}
    assert "医保卡" in vocab_names, vocab_names
    slot_names = {item["id"]: item["canonical_name"] for item in payload["vocab_slots"]}
    assert slot_names["entry.cabinet.top"] == "玄关柜", payload["vocab_slots"]
    assert "events" in payload["viewer_tables"]
    notes = " ".join(payload["notes"])
    assert "不是人脸" in notes or "不是人员" in notes, payload["notes"]


@case
def case_console_evidence_api():
    status, _, payload = _json(_META["port"], "/api/evidence")
    assert status == 403, status
    assert payload["error"]["code"] == "evidence_disabled", payload
    assert "默认关闭" in payload["error"]["message"], payload

    status, headers, payload = _json(_META["ev_port"], "/api/evidence")
    assert status == 200, status
    assert payload["enabled"] is True
    assert payload["count"] == 4, payload
    relatives = {item["relative_path"] for item in payload["items"]}
    assert "data/evidence/pic.jpg" in relatives and "data/acceptance/site.jpg" in relatives
    for item in payload["items"]:
        assert item["relative_path"].startswith(("data/evidence/", "data/acceptance/")), item
        assert str(_META["tmp"]) not in json.dumps(item), item
        assert item["url"].startswith("/evidence?path="), item


@case
def case_console_schema_api():
    status, _, payload = _json(_META["port"], "/api/schema")
    assert status == 200, status
    assert payload["table_count"] >= 8, payload
    names = {item["name"] for item in payload["tables"]}
    for name in ("events", "object_states", "positions", "medication_watchlist", "open_close_events"):
        assert name in names, name
    events = next(item for item in payload["tables"] if item["name"] == "events")
    assert any(column["name"] == "instance_id" for column in events["columns"]), events
    assert events["sql"] and "CREATE TABLE" in events["sql"], events


@case
def case_empty_tables_show_no_records():
    empty_root = Path(
        tempfile.mkdtemp(prefix="viewer-empty-", dir=os.environ.get("VIEWER_CHECK_DIR") or None)
    ).resolve()
    _META["empty_root"] = empty_root
    empty_db = empty_root / "data" / "memory.db"
    empty_db.parent.mkdir(parents=True)
    conn = memory.connect(empty_db)
    conn.close()
    server, port, _ = _start_server(empty_db, empty_root, evidence=False)
    try:
        for path in (
            "/overview",
            "/events",
            "/positions",
            "/medications",
            "/open-close",
            "/deletions",
            "/vectors",
            "/table?name=events",
        ):
            status, _, body = _text(port, path)
            assert status == 200, (path, status)
            assert "暂无记录" in body, (path, body[:300])
        # 新控制台是前端渲染：骨架必须能打开，空数据通过 JSON 返回零值。
        status, _, body = _text(port, "/")
        assert status == 200, status
        assert viewer.PAGE_TITLE in body
        status, _, payload = _json(port, "/api/overview")
        assert status == 200 and payload["counts"]["states"] == 0, payload
        assert payload["counts"]["events"] == 0, payload
        status, _, payload = _json(port, "/api/events")
        assert status == 200 and payload["total"] == 0 and payload["items"] == [], payload
        status, _, payload = _json(port, "/api/cameras")
        assert status == 200 and len(payload["cameras"]) == 0, payload
    finally:
        _stop_server(server)


@case
def case_evidence_default_off():
    path = "/evidence?path=" + urllib.parse.quote("data/evidence/pic.jpg", safe="")
    status, _, body = _text(_META["port"], path)
    assert status in (403, 404), status
    assert "默认关闭" in body


@case
def case_evidence_allowed_and_denied():
    port = _META["ev_port"]

    def request(raw):
        return _text(port, "/evidence?path=" + urllib.parse.quote(raw, safe=""))

    status, headers, body = _http(port, "/evidence?path=" + urllib.parse.quote("data/evidence/pic.jpg", safe=""))
    assert status == 200, status
    assert headers.get("Content-Type") == "image/jpeg", headers
    assert body == JPEG_BYTES, "返回的照片字节不一致"

    status, headers, body = _http(
        port, "/evidence?path=" + urllib.parse.quote("data/acceptance/site.jpg", safe="")
    )
    assert status == 200, status
    assert headers.get("Content-Type") == "image/jpeg", headers

    status, headers, body = _http(
        port, "/evidence?path=" + urllib.parse.quote("data/evidence/pic.jpeg", safe="")
    )
    assert status == 200, status
    assert headers.get("Content-Type") == "image/jpeg", headers
    assert body == JPEG_BYTES

    status, headers, body = _http(
        port, "/evidence?path=" + urllib.parse.quote("data/evidence/pic.png", safe="")
    )
    assert status == 200, status
    assert headers.get("Content-Type") == "image/png", headers
    assert body == PNG_BYTES

    for raw in (
        "../outside.jpg",
        "data/evidence/../evidence/pic.jpg",
        str(_META["jpg"]),
        "data/evidence/note.txt",
        "data/evidence/no-such.jpg",
        "data/evidence",
        "",
    ):
        status, _, _ = request(raw)
        assert status == 404, (raw, status)

    status, _, _ = request("data/evidence/link.jpg")
    if _META.get("symlink"):
        assert status == 404, ("符号链接逃逸应 404", status)
    else:
        assert status in (404,), status


@case
def case_evidence_cli_flag():
    port = _free_port()
    process = subprocess.Popen(
        [
            sys.executable,
            str(SERVER),
            "--db",
            str(_META["db"]),
            "--root",
            str(_META["tmp"]),
            "--port",
            str(port),
            "--evidence",
        ],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        assert _wait_http(port), "带 --evidence 的服务没起来"
        status, headers, body = _http(
            port, "/evidence?path=" + urllib.parse.quote("data/evidence/pic.jpg", safe="")
        )
        assert status == 200, status
        assert headers.get("Content-Type") == "image/jpeg", headers
        assert body == JPEG_BYTES
        status, _, payload = _json(port, "/api/summary")
        assert status == 200 and payload["evidence_enabled"] is True
    finally:
        process.terminate()
        try:
            stdout, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
    assert "证据照片端点：已开启" in (stdout or ""), (stdout, stderr)


@case
def case_real_db_readonly_smoke():
    if _META["real_before"] is None:
        print("  （真实 data/memory.db 不存在，跳过只读概览）")
        return
    server, port, _ = _start_server(isolation.REAL_DB, ROOT, evidence=False)
    try:
        status, _, body = _text(port, "/")
        assert status == 200, status
        assert viewer.PAGE_TITLE in body
        status, _, payload = _json(port, "/api/summary")
        assert status == 200, status
        assert payload["db_path"] == str(isolation.REAL_DB.resolve())
        assert payload["read_only"] is True
        # 新控制台：真实库仍是 v1，也必须能读到数据、给出结构提示而不崩。
        status, _, body = _text(port, "/")
        assert status == 200, status
        status, _, overview = _json(port, "/api/overview")
        assert status == 200 and overview["read_only"] is True, overview
        assert overview["db"]["path"] == str(isolation.REAL_DB.resolve()), overview["db"]
        status, _, cameras = _json(port, "/api/cameras")
        assert status == 200 and len(cameras["cameras"]) == 3, cameras
        # 真实库可能是 v1 结构、也可能有需要扩展的虚拟表：页面不能崩。
        for path in ("/overview", "/events", "/positions", "/medications", "/schema", "/table?name=events"):
            status, _, body = _text(port, path)
            assert status == 200, (path, status)
    finally:
        _stop_server(server)


@case
def case_real_data_unchanged():
    after = _file_fp(isolation.REAL_DB)
    assert _META["real_before"] == after, (
        f"真实库被改动了：{_META['real_before']} -> {after}"
    )
    evidence_after = _tree_fp(isolation.REAL_EVIDENCE)
    assert _META["real_evidence_before"] == evidence_after, "真实证据目录被改动了"

    temp_after = _file_fp(_META["db"])
    assert _META["temp_db_before"] == temp_after, "临时库被查看器改动了"


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main() -> int:
    try:
        _prepare()
    except Exception:
        print("[FAIL] 准备隔离环境")
        traceback.print_exc()
        return 1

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
        _stop_server(_META.get("server"))
        _stop_server(_META.get("ev_server"))
        if failures:
            print(f"临时目录保留以便排查：{_META['tmp']}")
        else:
            shutil.rmtree(_META["tmp"], ignore_errors=True)
            if _META.get("empty_root"):
                shutil.rmtree(_META["empty_root"], ignore_errors=True)

    print()
    passed = len(CASES) - len(failures)
    if failures:
        print(f"查看器自检：{passed}/{len(CASES)} 通过；失败：" + "、".join(failures))
        return 1
    print(f"查看器自检：{passed}/{len(CASES)} 通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())