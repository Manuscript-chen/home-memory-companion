"""磁盘视频残留与本机出户连接盘点脚本（计划书第 14、16 章）。

用途：
1. 盘点工作目录和数据目录中是否落下视频容器文件（.mp4/.mkv/.avi/.mov/.flv/.wmv/.webm/.m4v/.3gp）；
2. 抽样盘点本机活动网络连接，对照 config/sites.yaml 中的局域网摄像头 IP，标记任何非回环、
   非局域网摄像头的对外出户连接；
3. 全程只读，绝不写或清理真实 data/memory.db 与 data/evidence/；输出报告写到
   data/acceptance-logs/ 下的指定路径（或标准输出）。

口径声明：单次运行只代表此刻磁盘与网络连接快照，不能替代连续 24 小时运行后的 A4 验收。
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
import ipaddress
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import yaml

ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".webm", ".m4v", ".3gp",
})
SKIP_DIRS = frozenset({
    ".venv", "venv", "__pycache__", "build", "dist", "node_modules", ".git",
    "torchinductor_Lenovo",
})
_ADDR_RE = re.compile(r"^(\[[^\]]+\]|[^:]+):(\d+)$")


def _mask_rtsp(url: str) -> str:
    if not isinstance(url, str):
        return ""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    scheme = parsed.scheme or "rtsp"
    return f"{scheme}://{host}{port}{parsed.path}"


def load_camera_hosts(sites_path: Path | None = None) -> list[dict]:
    path = Path(sites_path or (ROOT / "config" / "sites.yaml"))
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    found = []
    for cam in data.get("cameras", []) or []:
        hosts = set()
        for field in ("rtsp_sub", "rtsp_main"):
            url = cam.get(field)
            if isinstance(url, str) and url.strip():
                host = urlparse(url).hostname
                if host:
                    hosts.add(host)
        found.append({
            "id": cam.get("id"),
            "hosts": sorted(hosts),
            "masked_sub": _mask_rtsp(cam.get("rtsp_sub", "")),
            "masked_main": _mask_rtsp(cam.get("rtsp_main", "")),
        })
    return found


def scan_video_files(
    scan_roots: list[Path],
    *,
    include_acceptance: bool = False,
) -> list[dict]:
    """扫描指定目录，返回发现的视频容器文件清单（绝不删除）。"""
    videos: list[dict] = []
    acceptance_root = (ROOT / "data" / "acceptance").resolve(strict=False)
    for base in scan_roots:
        base_path = Path(base).resolve(strict=False)
        if not base_path.exists():
            continue
        for path in sorted(base_path.rglob("*")):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if not include_acceptance:
                try:
                    path.resolve(strict=False).relative_to(acceptance_root)
                    continue
                except ValueError:
                    pass
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
                try:
                    rel = path.resolve(strict=False).relative_to(ROOT.resolve(strict=False)).as_posix()
                except ValueError:
                    rel = str(path)
                videos.append({
                    "path": rel,
                    "size_bytes": path.stat().st_size,
                    "ext": path.suffix.lower(),
                })
    return videos


def _parse_endpoint(token: str) -> tuple[str, int] | None:
    match = _ADDR_RE.match(token.strip())
    if not match:
        return None
    host = match.group(1).strip("[]")
    port = int(match.group(2))
    return host, port


def _classify_ip(host: str, camera_ips: set[str]) -> str:
    if host in {"0.0.0.0", "::", "*"}:
        return "unspecified"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "unknown"
    if ip.is_loopback:
        return "loopback"
    if str(ip) in camera_ips:
        return "lan_camera"
    if ip.is_private or ip.is_link_local:
        return "lan_other"
    return "external_outbound"


def sample_connections(camera_ips: set[str]) -> dict:
    """用本机 netstat -ano 抽样当前 TCP/UDP 连接，分类统计外连。"""
    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="replace",
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "sampled": False,
            "error": str(exc),
            "connections": [],
            "external_outbound": [],
        }
    if result.returncode != 0:
        return {
            "sampled": False,
            "error": (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}",
            "connections": [],
            "external_outbound": [],
        }

    connections = []
    external = []
    for raw_line in result.stdout.splitlines():
        parts = raw_line.split()
        if len(parts) < 4 or parts[0].upper() not in {"TCP", "UDP"}:
            continue
        proto = parts[0].upper()
        local = _parse_endpoint(parts[1])
        remote = _parse_endpoint(parts[2])
        state = parts[3] if proto == "TCP" and len(parts) >= 5 else ""
        pid = parts[-1]
        if remote is None:
            continue
        remote_ip, remote_port = remote
        kind = _classify_ip(remote_ip, camera_ips)
        entry = {
            "proto": proto,
            "local": parts[1],
            "remote_ip": remote_ip,
            "remote_port": remote_port,
            "state": state,
            "pid": pid,
            "category": kind,
        }
        connections.append(entry)
        if kind == "external_outbound" and state.upper() in {"ESTABLISHED", "SYN_SENT", ""}:
            external.append(entry)

    return {
        "sampled": True,
        "error": None,
        "total_entries": len(connections),
        "external_outbound_count": len(external),
        "external_outbound": external,
    }


def run_audit(
    *,
    scan_roots: list[Path] | None = None,
    sites_path: Path | None = None,
    skip_network: bool = False,
    include_acceptance: bool = False,
) -> dict:
    roots = scan_roots if scan_roots is not None else [ROOT]
    cameras = load_camera_hosts(sites_path)
    camera_ips = {host for cam in cameras for host in cam["hosts"]}
    videos = scan_video_files(roots, include_acceptance=include_acceptance)
    network = (
        {"sampled": False, "skipped": True, "external_outbound": []}
        if skip_network
        else sample_connections(camera_ips)
    )
    video_ok = len(videos) == 0
    return {
        "schema": "privacy-audit/1",
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "scan_roots": [str(Path(r).resolve(strict=False)) for r in roots],
        "include_acceptance": include_acceptance,
        "cameras": cameras,
        "video_files": videos,
        "video_count": len(videos),
        "video_check_pass": video_ok,
        "network": network,
        "note": (
            "单次盘点只反映当前时刻磁盘与网络连接状态；"
            "不替代连续 24 小时运行后的 A4 磁盘与出户连接验收。"
        ),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="磁盘无视频文件与本机网络连接只读盘点。")
    parser.add_argument(
        "--root",
        action="append",
        dest="roots",
        help="要扫描的目录（可多次指定，默认扫描 参考实现/）",
    )
    parser.add_argument("--include-acceptance", action="store_true", help="一并扫描 data/acceptance/")
    parser.add_argument("--skip-network", action="store_true", help="跳过本机网络连接抽样")
    parser.add_argument("--out", help="将 JSON 报告写入文件（须位于 data/acceptance-logs/ 或临时目录）")
    parser.add_argument("--json", action="store_true", help="将 JSON 报告输出到标准输出")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    roots = [Path(r) for r in args.roots] if args.roots else [ROOT]
    report = run_audit(
        scan_roots=roots,
        skip_network=args.skip_network,
        include_acceptance=args.include_acceptance,
    )
    if args.out:
        out_path = Path(args.out).expanduser().resolve(strict=False)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"隐私盘点时间：{report['generated_at']}")
        print(f"扫描目录：{', '.join(report['scan_roots'])}")
        print(f"视频容器文件数：{report['video_count']}（{'通过' if report['video_check_pass'] else '发现残留'}）")
        for item in report["video_files"]:
            print(f"  - {item['path']} ({item['size_bytes']} B)")
        net = report["network"]
        if net.get("skipped"):
            print("网络连接抽样：已跳过")
        elif not net.get("sampled"):
            print(f"网络连接抽样失败：{net.get('error')}")
        else:
            print(
                f"网络连接抽样：共 {net['total_entries']} 条，"
                f"非回环/非局域网外连 {net['external_outbound_count']} 条"
            )
            print("  （注：含浏览器、编辑器等系统其他进程的连接；A4 验收请按进程 PID 核对本系统进程。）")
        print(f"说明：{report['note']}")
    return 0 if report["video_check_pass"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
