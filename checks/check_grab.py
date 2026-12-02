"""capture/grab.py 的离线自检。

用 OpenCV 现场生成一个小 mp4，只验证抽帧工具本身：
- 成功抽帧、打印高宽通道、JPEG 可读回；
- 来源不存在 / 参数不合法时退出码与不产文件；
- 拒绝把 --out 写进真实 data/evidence；
- 运行前后真实 data/memory.db 与 data/evidence 的 size/mtime/sha256 不变。

不打开真实 RTSP，不写数据库，不声称 A3 已通过。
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
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import cv2
import numpy as np

ROOT = _REPO_ROOT
GRAB = ROOT / "capture" / "grab.py"
REAL_DB = ROOT / "data" / "memory.db"
REAL_EVIDENCE = ROOT / "data" / "evidence"

RESULTS: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'通过' if ok else '失败'}] {name}" + (f" — {detail}" if detail else ""))


def _fingerprint() -> dict:
    items: dict[str, tuple[int, int, str] | None] = {}
    paths = [REAL_DB]
    if REAL_EVIDENCE.exists():
        paths.extend(p for p in sorted(REAL_EVIDENCE.rglob("*")) if p.is_file())
    for path in paths:
        try:
            rel = path.relative_to(ROOT).as_posix()
        except ValueError:
            rel = str(path)
        if not path.exists():
            items[rel] = None
            continue
        stat = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        items[rel] = (stat.st_size, stat.st_mtime_ns, digest.hexdigest())
    return items


def _diff(before: dict, after: dict) -> str:
    changed = []
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            changed.append(key)
    return "变化：" + ", ".join(changed) if changed else "一致"


def _run_grab(args: list[str]) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(GRAB), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=env,
    )


def _parse_json(text: str) -> dict:
    for line in reversed(text.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            value = json.loads(line)
            if isinstance(value, dict):
                return value
    raise ValueError("输出里没有 JSON 对象")


def _make_video(path: Path) -> None:
    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (320, 180)
    )
    if not writer.isOpened():
        raise RuntimeError("cv2.VideoWriter 打不开 mp4v")
    try:
        for index in range(15):
            frame = np.zeros((180, 320, 3), dtype=np.uint8)
            frame[:, :, 0] = min(255, 40 + index * 10)
            frame[:, :, 1] = 90
            frame[:, :, 2] = 150
            cv2.circle(frame, (40 + index * 12, 90), 18, (255, 255, 255), -1)
            writer.write(frame)
    finally:
        writer.release()
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError("mp4 没有写出来")


def _success_checks(tmp: Path, video: Path) -> None:
    out_json = tmp / "frame-json.jpg"
    result = _run_grab(
        ["--url", str(video), "--out", str(out_json), "--timeout", "10", "--json"]
    )
    record(
        "本地视频抽帧 exit 0",
        result.returncode == 0,
        f"exit={result.returncode}; stderr={result.stderr.strip()[:160]}",
    )

    payload: dict = {}
    try:
        payload = _parse_json(result.stdout)
    except Exception as exc:  # noqa: BLE001
        record("--json 输出可解析", False, f"{type(exc).__name__}: {exc}")
    else:
        record("--json 输出可解析", True, result.stdout.strip()[:160])

    expected_keys = {"ok", "url", "out", "width", "height", "channels", "error"}
    record(
        "--json 字段齐全",
        set(payload) == expected_keys,
        f"keys={sorted(payload)}",
    )
    record(
        "--json 成功标记与错误为空",
        payload.get("ok") is True and payload.get("error") is None,
        f"ok={payload.get('ok')!r}; error={payload.get('error')!r}",
    )
    record(
        "--json 宽高通道为 320x180x3",
        (payload.get("width"), payload.get("height"), payload.get("channels"))
        == (320, 180, 3),
        f"width={payload.get('width')!r}; height={payload.get('height')!r}; "
        f"channels={payload.get('channels')!r}",
    )
    record(
        "--json 的 out 指向实际文件",
        bool(payload.get("out"))
        and Path(payload["out"]).resolve() == out_json.resolve(),
        f"out={payload.get('out')!r}",
    )

    image = cv2.imread(str(out_json)) if out_json.exists() else None
    record(
        "JPEG 可被 cv2 读回且尺寸一致",
        image is not None and image.shape == (180, 320, 3),
        "未读到" if image is None else f"shape={image.shape}",
    )

    out_human = tmp / "frame-human.jpg"
    human = _run_grab(["--url", str(video), "--out", str(out_human)])
    text = human.stdout
    record(
        "人类可读输出含成功/高/宽/通道",
        human.returncode == 0
        and "抽帧成功" in text
        and "高=180" in text
        and "宽=320" in text
        and "通道=3" in text,
        f"exit={human.returncode}; stdout={text.strip()[:200]}",
    )
    record(
        "人类可读模式下同样产出文件",
        out_human.is_file() and out_human.stat().st_size > 0,
        f"exists={out_human.is_file()}",
    )


def _failure_checks(tmp: Path, video: Path) -> None:
    missing_out = tmp / "missing.jpg"
    missing = _run_grab(
        [
            "--url",
            str(tmp / "no-such-video.mp4"),
            "--out",
            str(missing_out),
            "--timeout",
            "3",
            "--json",
        ]
    )
    record(
        "不存在的来源 exit 2",
        missing.returncode == 2,
        f"exit={missing.returncode}; stdout={missing.stdout.strip()[:200]}",
    )
    record(
        "不存在的来源不产文件",
        not missing_out.exists(),
        f"exists={missing_out.exists()}",
    )
    try:
        failed_payload = _parse_json(missing.stdout)
    except Exception:  # noqa: BLE001
        failed_payload = {}
    record(
        "失败时 JSON 也报告 ok=false 与原因",
        failed_payload.get("ok") is False and bool(failed_payload.get("error")),
        f"ok={failed_payload.get('ok')!r}; error={failed_payload.get('error')!r}",
    )

    evidence_target = REAL_EVIDENCE / f"__grab_check_{uuid.uuid4().hex}.jpg"
    blocked = _run_grab(["--url", str(video), "--out", str(evidence_target)])
    record(
        "--out 指向真实 data/evidence 时 exit 2",
        blocked.returncode == 2,
        f"exit={blocked.returncode}; stdout={blocked.stdout.strip()[:200]}",
    )
    record(
        "真实证据目录没有新增文件",
        not evidence_target.exists(),
        f"exists={evidence_target.exists()}",
    )

    unwritable = tmp / "as-directory"
    unwritable.mkdir()
    write_fail = _run_grab(
        ["--url", str(video), "--out", str(unwritable), "--json"]
    )
    record(
        "写盘失败 exit 1（不是参数/来源错误）",
        write_fail.returncode == 1,
        f"exit={write_fail.returncode}; stdout={write_fail.stdout.strip()[:200]}",
    )
    try:
        write_payload = _parse_json(write_fail.stdout)
    except Exception:  # noqa: BLE001
        write_payload = {}
    record(
        "写盘失败时 JSON 报告 ok=false 与写盘原因",
        write_payload.get("ok") is False and "写盘失败" in str(write_payload.get("error")),
        f"error={write_payload.get('error')!r}",
    )

    no_args = _run_grab([])
    record(
        "缺少 --url/--out 时 exit 2",
        no_args.returncode == 2,
        f"exit={no_args.returncode}",
    )
    bad_timeout = _run_grab(
        ["--url", str(video), "--out", str(tmp / "bad-timeout.jpg"), "--timeout", "0"]
    )
    record(
        "非法 --timeout 时 exit 2",
        bad_timeout.returncode == 2,
        f"exit={bad_timeout.returncode}",
    )


def _static_checks() -> None:
    source = GRAB.read_text(encoding="utf-8")
    env_at = source.find('os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"]')
    import_at = source.find("\nimport cv2\n")
    record(
        "先设 FFMPEG TCP 选项再 import cv2",
        0 <= env_at < import_at and "rtsp_transport;tcp" in source,
        f"env_at={env_at}; import_at={import_at}",
    )
    record(
        "用 imencode 写盘且没有 cv2.imwrite",
        "cv2.imencode" in source and "cv2.imwrite" not in source,
        "",
    )


def main() -> int:
    before = _fingerprint()
    acceptance = ROOT / "data" / "acceptance"
    acceptance.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="grab-check-", dir=acceptance))
    try:
        video = tmp / "clip.mp4"
        try:
            _make_video(video)
        except Exception as exc:  # noqa: BLE001
            record("生成 320x180 测试视频", False, f"{type(exc).__name__}: {exc}")
        else:
            record("生成 320x180 测试视频", True, f"size={video.stat().st_size}")

        if video.is_file():
            _success_checks(tmp, video)
        else:
            record("本地视频抽帧 exit 0", False, "测试视频未生成")
            record("--json 输出可解析", False, "测试视频未生成")
            record("--json 字段齐全", False, "测试视频未生成")
            record("--json 成功标记与错误为空", False, "测试视频未生成")
            record("--json 宽高通道为 320x180x3", False, "测试视频未生成")
            record("--json 的 out 指向实际文件", False, "测试视频未生成")
            record("JPEG 可被 cv2 读回且尺寸一致", False, "测试视频未生成")
            record("人类可读输出含成功/高/宽/通道", False, "测试视频未生成")
            record("人类可读模式下同样产出文件", False, "测试视频未生成")

        _failure_checks(tmp, video)
        _static_checks()
    except Exception as exc:  # noqa: BLE001
        record("自检过程未抛异常", False, f"{type(exc).__name__}: {exc}")
    finally:
        after = _fingerprint()
        record(
            "真实 data/memory.db 与 data/evidence 指纹不变",
            before == after,
            _diff(before, after),
        )
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n自检结果：{passed}/{total} 通过，{total - passed} 失败")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())