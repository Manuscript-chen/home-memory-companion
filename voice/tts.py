"""sherpa-onnx + melo 的整句合成与播放（项目说明书.md:914-920）。

- 整句合成，不做流式；模型 models/tts-melo-zh_en。
- 播放可被 barge-in 停止：stop() 立刻掐掉这一段。
- 播放失败不得写成“已保存音频”当回答（项目说明书.md:926 的反例）。
  旧 voice.py 在没有扬声器时把回答写 data/reply.wav，本模块不做这件事。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

from pathlib import Path

import numpy as np

from voice import audio_io
from voice import config as vconfig


class TtsError(RuntimeError):
    """合成模型不完整或 sherpa_onnx 不可用。"""


class Synthesizer:
    def __init__(self, config=None, output=None, root=None):
        self.config = config if config is not None else vconfig.load_config()
        self.tts = dict(self.config.get("tts") or {})
        self.root = Path(root) if root else vconfig.ROOT
        self.output = output if output is not None else audio_io.AudioOutput()
        self._engine = None
        self.last_error = None
        self.last_text = None

    def model_dir(self):
        value = self.tts.get("dir")
        if not value:
            raise TtsError("config/voice.yaml 的 tts.dir 没有填")
        return vconfig.path_of(value, base=self.root)

    def model_files(self):
        directory = self.model_dir()
        return {
            "dir": directory,
            "lexicon": directory / "lexicon.txt",
            "tokens": directory / "tokens.txt",
            "dict": directory / "dict",
        }

    def ensure_ready(self):
        if self._engine is not None:
            return self._engine
        try:
            import sherpa_onnx
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise TtsError(f"没有加载到 sherpa_onnx：{exc}") from exc

        directory = self.model_dir()
        # 压缩包里的 model.int8.onnx 可能是 133 字节的占位指针，只认 1 KB 以上的。
        candidates = [path for path in directory.glob("*.onnx") if path.stat().st_size > 1024]
        if not candidates:
            raise TtsError(f"合成模型目录里没有可用的 onnx（要大于 1 KB）：{directory}")
        model = max(candidates, key=lambda path: path.stat().st_size)
        lexicon = directory / "lexicon.txt"
        tokens = directory / "tokens.txt"
        dict_dir = directory / "dict"
        rule_fsts = ",".join(
            str(directory / name)
            for name in ("number.fst", "date.fst", "new_heteronym.fst")
            if (directory / name).exists()
        )
        vits = sherpa_onnx.OfflineTtsVitsModelConfig(
            model=str(model),
            lexicon=str(lexicon) if lexicon.exists() else "",
            tokens=str(tokens) if tokens.exists() else "",
            data_dir="",
            dict_dir=str(dict_dir) if dict_dir.exists() else "",
        )
        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(vits=vits),
            rule_fsts=rule_fsts,
        )
        self._engine = sherpa_onnx.OfflineTts(config)
        return self._engine

    def synthesize(self, text):
        """返回 (samples, sample_rate)。文本为空直接报错，不合成一句空白。"""
        clean = (text or "").strip()
        if not clean:
            raise TtsError("要合成的文本是空的")
        engine = self.ensure_ready()
        audio = engine.generate(clean)
        return np.asarray(audio.samples, dtype=np.float32), int(audio.sample_rate)

    def say(self, text):
        """合成并播放。返回 True 表示真的开始出声；False 表示失败或被打断。"""
        try:
            samples, rate = self.synthesize(text)
        except Exception as exc:
            self.last_error = f"合成失败：{type(exc).__name__}: {exc}"
            return False
        self.last_text = (text or "").strip()
        ok = self.output.play(samples, rate)
        if not ok and self.output.last_error:
            self.last_error = f"播放失败：{self.output.last_error}"
        return ok

    @property
    def last_start_time(self):
        return self.output.last_start_time

    def stop(self):
        self.output.stop()

    def close(self):
        self.output.close()