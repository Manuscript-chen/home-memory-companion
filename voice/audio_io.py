"""麦克风与喇叭的薄封装（sounddevice），不落盘麦克风原始波形。

约束（项目说明书.md:906、918）：
- 麦克风与喇叭属于登录会话，服务进程不占用；这里只在控制台进程里临时开。
- 原始波形只在内存里，默认不写盘；只有调用方显式给 wav_path 才写，
  而且那个路径必须先过 isolation.assert_isolated（见 voice/console.py）。
- 导入本模块不加载 sounddevice，也不打开设备。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import threading
import time
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000


def rms(block):
    """一段采样的均方根。空块返回 0.0。"""
    array = np.asarray(block, dtype=np.float32).reshape(-1)
    if array.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(array))))


def resample(samples, rate, target):
    """把任意采样率整成 target（识别窗口要 16 kHz）。

    melo 合成出来是 44.1 kHz，不重采样会把人声拉慢，认出来的字跟说的
    不是一回事（合成回环里实测过）。没有 scipy 时用线性插值兜底，
    效果差一点，但不静默丢音。
    """
    array = np.asarray(samples, dtype=np.float32).reshape(-1)
    rate = int(rate)
    target = int(target)
    if array.size == 0 or rate == target or rate <= 0:
        return array
    try:
        from math import gcd

        from scipy.signal import resample_poly

        factor = gcd(rate, target)
        return resample_poly(array, target // factor, rate // factor).astype(np.float32)
    except Exception:
        length = max(1, int(round(array.size * target / float(rate))))
        source = np.linspace(0.0, 1.0, array.size, endpoint=False)
        dest = np.linspace(0.0, 1.0, length, endpoint=False)
        return np.interp(dest, source, array).astype(np.float32)


def list_devices():
    """枚举输入/输出设备；返回 {"input": [...], "output": [...], "error": str|None}。"""
    result = {"input": [], "output": [], "error": None}
    try:
        import sounddevice as sd

        for index, device in enumerate(sd.query_devices()):
            row = {
                "index": index,
                "name": device.get("name", ""),
                "channels": int(device.get("max_input_channels") or 0),
                "output_channels": int(device.get("max_output_channels") or 0),
                "default_rate": device.get("default_samplerate"),
            }
            if row["channels"] > 0:
                result["input"].append(row)
            if row["output_channels"] > 0:
                result["output"].append(row)
    except Exception as exc:  # 没有声卡、没有驱动、非交互会话
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def input_available():
    devices = list_devices()
    return bool(devices["input"]), devices.get("error")


def output_available():
    devices = list_devices()
    return bool(devices["output"]), devices.get("error")


class AudioInput:
    """按块回调的输入流。打开失败抛 RuntimeError，由控制台显示中文错误。"""

    def __init__(self, samplerate=SAMPLE_RATE, device=None, blocksize=1024, on_block=None, wav_path=None):
        self.samplerate = int(samplerate)
        self.device = device
        self.blocksize = int(blocksize)
        self.on_block = on_block
        self.wav_path = Path(wav_path) if wav_path else None
        self._stream = None
        self._wav = None
        self.blocks = 0

    def open(self):
        if self._stream is not None:
            return self
        import sounddevice as sd

        if self.wav_path is not None:
            import wave

            self._wav = wave.open(str(self.wav_path), "wb")
            self._wav.setnchannels(1)
            self._wav.setsampwidth(2)
            self._wav.setframerate(self.samplerate)

        def callback(indata, frames, time_info, status):  # noqa: ARG001 - sounddevice 的签名
            block = indata[:, 0].copy()
            self.blocks += 1
            if self._wav is not None:
                self._wav.writeframes((np.clip(block, -1.0, 1.0) * 32767).astype("<i2").tobytes())
            if self.on_block is not None:
                self.on_block(block)

        try:
            self._stream = sd.InputStream(
                samplerate=self.samplerate,
                channels=1,
                dtype="float32",
                blocksize=self.blocksize,
                device=self.device,
                callback=callback,
            )
            self._stream.start()
        except Exception as exc:
            self._close_wav()
            self._stream = None
            raise RuntimeError(f"打不开麦克风：{exc}") from exc
        return self

    def close(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None
        self._close_wav()

    def _close_wav(self):
        if self._wav is not None:
            try:
                self._wav.close()
            finally:
                self._wav = None

    @property
    def opened(self):
        return self._stream is not None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc_info):
        self.close()


class AudioOutput:
    """整段播放。play() 阻塞到播完或被 stop() 打断，供 barge-in 使用。

    出声起点用 first_block_at 记录：只有真的把第一块送去声卡才置位，
    合成返回、写 wav 都不算出声（项目说明书.md:918）。
    """

    def __init__(self, device=None, samplerate=SAMPLE_RATE):
        self.device = device
        self.samplerate = int(samplerate)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.last_start_time = None
        self.last_error = None

    def play(self, samples, rate=None):
        """播放一段采样。返回 True 表示确实开始出声；False 表示被打断/失败。"""
        import sounddevice as sd

        array = np.asarray(samples, dtype=np.float32).reshape(-1)
        rate = int(rate or self.samplerate)
        if array.size == 0:
            self.last_error = "空音频"
            return False

        with self._lock:
            self._stop.clear()
            self.last_start_time = None
            self.last_error = None
        try:
            sd.play(array, rate, device=self.device, blocking=False)
            # sd.play 已经在往下送，但“开始出声”以这里置位为近似；真实声学起点
            # 需要第二路参考麦克风，本轮没有做，不得据此签时限（项目说明书.md:918）。
            self.last_start_time = time.monotonic()
            while sd.get_stream().active:
                if self._stop.wait(0.02):
                    sd.stop()
                    return False
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            try:
                import sounddevice as sd_stop

                sd_stop.stop()
            except Exception:
                pass
            return False

    def stop(self):
        """barge-in：立刻停掉正在播的这一段。"""
        self._stop.set()
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass

    def close(self):
        self.stop()