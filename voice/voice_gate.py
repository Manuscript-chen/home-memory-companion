"""按住说话的采集窗口（项目说明书.md:888、924）。

语义只做四件事，别的一概不管：
- 按下：开窗、清空上一次的采样；已经按着时再来一次按下，不重开、不清空。
- 按住期间：把音频块按顺序收进来（门限判定留到松手时做，免得吃掉弱起的字）。
- 松开：窗口里这一段交出去一次，带本轮 request_id；没按下就松开，什么都不交。
- 取消 / 设备断开：这一段作废，松手时不交半句。

本模块不碰模型、不碰数据库、不碰设备；它只认识数组和计数。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

from dataclasses import dataclass, field

import numpy as np

# 片段结果：reason 是 ok 时才算可以提交的一段话。
CLIP_OK = "ok"
CLIP_EMPTY = "empty"
CLIP_TOO_SHORT = "too_short"
CLIP_TOO_LONG = "too_long"
CLIP_SILENT = "silent"
CLIP_DROPPED = "dropped"


@dataclass
class Clip:
    request_id: int
    samples: np.ndarray
    duration_s: float
    reason: str
    blocks: int = 0
    peak: float = 0.0

    @property
    def ok(self):
        return self.reason == CLIP_OK

    def __len__(self):
        return int(self.samples.size)


@dataclass
class GateStats:
    presses: int = 0
    repeat_presses: int = 0
    outside_blocks: int = 0
    unpaired_releases: int = 0
    cancelled: int = 0
    device_lost: int = 0
    released: int = 0
    released_ok: int = 0
    dropped_blocks: int = 0


class PushToTalk:
    """一个按键一个窗口。重复按下只计数，不改窗口内容。"""

    def __init__(
        self,
        *,
        sample_rate=16000,
        min_speech_s=0.30,
        max_speech_s=20.0,
        energy_floor=0.005,
        clock=None,
    ):
        self.sample_rate = int(sample_rate)
        self.min_speech_s = float(min_speech_s)
        self.max_speech_s = float(max_speech_s)
        self.energy_floor = float(energy_floor)
        self._clock = clock
        self.holding = False
        self.request_id = 0
        self.stats = GateStats()
        self._chunks = []
        self._frames = 0
        self._drop_reason = ""
        self._blocks = 0

    # ---- 窗口 ----------------------------------------------------------
    def press(self, request_id=None):
        """开窗。返回 True 表示真的开了一个新窗口。"""
        self.stats.presses += 1
        if self.holding:
            # 按住期间的重复按下：不重开窗口、不清采样（项目说明书.md:888）。
            self.stats.repeat_presses += 1
            return False
        self.request_id = int(request_id) if request_id is not None else self.request_id + 1
        self.holding = True
        self._chunks = []
        self._frames = 0
        self._blocks = 0
        self._drop_reason = ""
        return True

    def push_audio(self, block):
        """收一块音频。窗口没开时丢外来的声音，并计数（窗口外声音不得自动开轮）。"""
        if not self.holding:
            self.stats.outside_blocks += 1
            return False
        array = np.asarray(block, dtype=np.float32).reshape(-1)
        if array.size == 0:
            return False
        limit = int(self.max_speech_s * self.sample_rate)
        if self._frames + array.size > limit:
            # 超过上限：整段作废，不留半句（配置可调，见 config/voice.yaml 注释）。
            self._drop_reason = CLIP_TOO_LONG
            self.stats.dropped_blocks += 1
            return False
        self._chunks.append(array)
        self._frames += int(array.size)
        self._blocks += 1
        return True

    def cancel(self):
        """老人/程序取消这一轮：整段作废。"""
        self.stats.cancelled += 1
        self.holding = False
        self._chunks = []
        self._frames = 0
        self._drop_reason = CLIP_DROPPED

    def device_lost(self):
        """采集中途设备断开：丢弃不完整采样（项目说明书.md:888）。"""
        self.stats.device_lost += 1
        self.holding = False
        self._chunks = []
        self._frames = 0
        self._drop_reason = CLIP_DROPPED

    def release(self):
        """松手。返回 Clip；没开着窗口时返回 None（不发起提问）。"""
        if not self.holding:
            self.stats.unpaired_releases += 1
            return None
        self.holding = False
        rid = self.request_id
        blocks = self._blocks
        if self._drop_reason:
            reason = self._drop_reason
            samples = np.zeros(0, dtype=np.float32)
            duration = 0.0
            peak = 0.0
        else:
            samples = (
                np.concatenate(self._chunks).astype(np.float32, copy=False)
                if self._chunks
                else np.zeros(0, dtype=np.float32)
            )
            duration = float(samples.size) / float(self.sample_rate) if self.sample_rate else 0.0
            peak = float(np.max(np.abs(samples))) if samples.size else 0.0
            if samples.size == 0:
                reason = CLIP_EMPTY
            elif duration < self.min_speech_s:
                reason = CLIP_TOO_SHORT
            elif self._rms(samples) < self.energy_floor:
                reason = CLIP_SILENT
            else:
                reason = CLIP_OK
        self._chunks = []
        self._frames = 0
        self._blocks = 0
        self._drop_reason = ""
        self.stats.released += 1
        if reason == CLIP_OK:
            self.stats.released_ok += 1
        return Clip(rid, samples, duration, reason, blocks=blocks, peak=peak)

    @staticmethod
    def _rms(samples):
        array = np.asarray(samples, dtype=np.float32).reshape(-1)
        if array.size == 0:
            return 0.0
        return float(np.sqrt(np.mean(np.square(array))))

    # ---- 观测 ----------------------------------------------------------
    def snapshot(self):
        return {
            "holding": self.holding,
            "request_id": self.request_id,
            "frames": self._frames,
            "stats": dict(self.stats.__dict__),
        }