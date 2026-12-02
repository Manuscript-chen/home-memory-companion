r"""节点 B 抽帧工具：从 RTSP 或本地视频取第一帧，存成一张 JPG。

用法（在 参考实现/ 下）：

    .\.venv\Scripts\python.exe capture\grab.py --url <RTSP地址或视频文件> --out <jpg路径>

约束：
- 不写数据库、不写 data/evidence、不改 config；
- 只抽一帧，不建轨迹、不做识别；
- RTSP 分支与 run_camera 一样走 TCP，本机没有真机时不实测。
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
import json
import math
import os
import threading
from pathlib import Path

# 必须在 import cv2 之前设置，FFMPEG 后端在初始化时读取该变量。
os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"

import cv2

ROOT = _REPO_ROOT
REAL_EVIDENCE = ROOT / "data" / "evidence"

NETWORK_PREFIXES = (
    "rtsp://",
    "rtmp://",
    "http://",
    "https://",
    "rtp://",
)


class UsageError(Exception):
    """参数或输出路径不允许。"""


class FrameReader:
    """后台只留第一帧的读取器。

    与 run_camera.LatestFrame 一样，打开和读取放在守护线程里，主线程只等
    ``Event``，避免 VideoCapture 卡住时整个脚本无法返回。
    """

    def __init__(self, url: str) -> None:
        self.url = url
        self.frame = None
        self.error: str | None = None
        self.cap = None
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, name="grab-reader", daemon=True)
        self._thread.start()

    def _open(self):
        cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        # 本地文件在 FFMPEG 打不开时回退默认后端；网络地址不回退，避免误连。
        if not cap.isOpened() and not _is_network_url(self.url):
            cap.release()
            cap = cv2.VideoCapture(self.url)
        return cap

    def _run(self) -> None:
        try:
            self.cap = self._open()
            if not self.cap.isOpened():
                self.error = f"打不开来源：{self.url}"
                return
            ok, frame = self.cap.read()
            if ok and frame is not None:
                self.frame = frame
            else:
                self.error = "来源已打开，但没有读到第一帧"
        except Exception as exc:  # noqa: BLE001 - 错误要原样报给使用者
            self.error = f"读帧异常：{type(exc).__name__}: {exc}"
        finally:
            self._done.set()

    def wait(self, timeout: float):
        self._done.wait(timeout)
        if self.frame is not None:
            return self.frame
        if not self._done.is_set():
            self.error = f"在 {timeout:g} 秒内没有读到第一帧"
        return None

    def close(self) -> None:
        cap = self.cap
        if cap is not None:
            try:
                cap.release()
            except Exception:  # noqa: BLE001 - 清理失败不影响退出码
                pass


def _is_network_url(url: str) -> bool:
    return url.lower().startswith(NETWORK_PREFIXES)


def _resolve_out(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    evidence = REAL_EVIDENCE.resolve()
    try:
        path.relative_to(evidence)
    except ValueError:
        return path
    raise UsageError(f"--out 不能落在真实证据目录里：{evidence}")


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("必须是数字") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("必须是大于 0 的有限数字")
    return number


def _report(
    *,
    ok: bool,
    url: str,
    out: Path,
    frame,
    error: str | None,
    as_json: bool,
) -> None:
    height = width = channels = None
    if frame is not None:
        height, width = int(frame.shape[0]), int(frame.shape[1])
        channels = 1 if frame.ndim == 2 else int(frame.shape[2])

    payload = {
        "ok": ok,
        "url": url,
        "out": str(out),
        "width": width,
        "height": height,
        "channels": channels,
        "error": error,
    }

    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
        return

    if ok:
        print(f"抽帧成功：{out}")
        print(f"高={height} 宽={width} 通道={channels}")
    else:
        print(f"抽帧失败：{error}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 RTSP 或本地视频抽取第一帧，保存为 JPG。")
    parser.add_argument("--url", required=True, help="RTSP 地址或本地视频文件")
    parser.add_argument("--out", required=True, help="输出 JPG 路径（不能在 data/evidence 下）")
    parser.add_argument("--timeout", type=positive_float, default=10.0, help="等第一帧的秒数，默认 10")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args(argv)

    try:
        out = _resolve_out(args.out)
    except UsageError as exc:
        _report(ok=False, url=args.url, out=Path(args.out), frame=None, error=str(exc), as_json=args.json)
        return 2

    reader = FrameReader(args.url)
    try:
        frame = reader.wait(args.timeout)
        if frame is None:
            _report(
                ok=False,
                url=args.url,
                out=out,
                frame=None,
                error=reader.error or "没有读到第一帧",
                as_json=args.json,
            )
            return 2

        ok, buffer = cv2.imencode(".jpg", frame)
        if not ok:
            _report(
                ok=False,
                url=args.url,
                out=out,
                frame=frame,
                error="JPEG 编码失败",
                as_json=args.json,
            )
            return 1

        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(buffer.tobytes())
        except OSError as exc:
            _report(
                ok=False,
                url=args.url,
                out=out,
                frame=frame,
                error=f"写盘失败：{exc}",
                as_json=args.json,
            )
            return 1

        _report(ok=True, url=args.url, out=out, frame=frame, error=None, as_json=args.json)
        return 0
    finally:
        reader.close()


if __name__ == "__main__":
    raise SystemExit(main())