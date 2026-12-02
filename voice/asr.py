"""sherpa-onnx 2.0.1 的本机识别（项目说明书.md:896-898）。

- 默认 paraformer，模型 models/asr-paraformer-zh-en；这一路接口不吃热词偏置。
- 备选 zipformer transducer，模型 models/asr-zipformer-zh-14m，吃热词。
- CPU、int8、2 线程；模型懒加载：导入本模块不加载 onnx，也不读音频设备。
- 默认识别器是否改，属 Q-I-03，未裁定；这里只按配置选，不替用户决定。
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

from voice import config as vconfig
from voice import hotwords as hotwords_module

# 句尾补一段静音：按键已经决定了句尾，这里只是让模型把最后一个字收完。
TAIL_SILENCE_S = 0.4


class AsrError(RuntimeError):
    """模型目录不完整或 sherpa_onnx 不可用。"""


class Transcriber:
    def __init__(self, config=None, root=None):
        self.config = config if config is not None else vconfig.load_config()
        self.asr = dict(self.config.get("asr") or {})
        self.sample_rate = int(self.config.get("sample_rate", 16000))
        self.root = Path(root) if root else vconfig.ROOT
        self._recognizer = None
        self.hotwords_lines = []
        self.hotwords_path = None
        self.last_error = None

    # ---- 配置 ----------------------------------------------------------
    @property
    def engine(self):
        return str(self.asr.get("engine") or "paraformer")

    def model_dir(self):
        key = "transducer_dir" if self.engine == "transducer" else "dir"
        value = self.asr.get(key)
        if not value:
            raise AsrError(f"config/voice.yaml 的 asr.{key} 没有填")
        return vconfig.path_of(value, base=self.root)

    def model_files(self):
        """预检查要用到的文件清单；只拼路径，不读模型。"""
        directory = self.model_dir()
        quant = str(self.asr.get("quant") or "")
        suffix = ".int8" if quant == "int8" else ""
        files = {"tokens": directory / "tokens.txt"}
        if self.engine == "transducer":
            files["encoder"] = directory / f"encoder-epoch-99-avg-1{suffix}.onnx"
            files["dir"] = directory
        else:
            files["encoder"] = directory / f"encoder{suffix}.onnx"
            files["decoder"] = directory / f"decoder{suffix}.onnx"
        files["dir"] = directory
        return files

    def hotwords_file(self):
        value = self.asr.get("hotwords_file") or "config/hotwords.txt"
        path = Path(str(value))
        return path if path.is_absolute() else self.root / path

    # ---- 加载与识别 ----------------------------------------------------
    def ensure_ready(self):
        if self._recognizer is not None:
            return self._recognizer
        try:
            import sherpa_onnx
        except Exception as exc:  # 没装 sherpa_onnx
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise AsrError(f"没有加载到 sherpa_onnx：{exc}") from exc

        # 热词文件每次加载前按词表重生成：不手写第二份名单（项目说明书.md:896）。
        self.hotwords_lines, self.hotwords_path = hotwords_module.ensure_hotwords(self.config)

        quant = str(self.asr.get("quant") or "")
        suffix = ".int8" if quant == "int8" else ""
        threads = int(self.asr.get("threads", 2))
        directory = self.model_dir()
        if not (directory / "tokens.txt").exists():
            raise AsrError(f"识别模型目录不完整：{directory} 缺少 tokens.txt")

        if self.engine == "transducer":
            names = sorted(directory.glob(f"encoder-epoch*{suffix}.onnx"))
            if not names:
                raise AsrError(f"没有找到 zipformer 的 encoder：{directory}")
            encoder = names[0]
            stem = encoder.name.split("encoder-")[1]
            hotwords = self.hotwords_file()
            self._recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                encoder=str(encoder),
                decoder=str(directory / f"decoder-{stem}"),
                joiner=str(directory / f"joiner-{stem}"),
                tokens=str(directory / "tokens.txt"),
                hotwords_file=str(hotwords) if hotwords.exists() else "",
                hotwords_score=float(self.asr.get("hotwords_score", 1.5)),
                decoding_method="modified_beam_search",
                num_threads=threads,
            )
        else:
            self._recognizer = sherpa_onnx.OnlineRecognizer.from_paraformer(
                encoder=str(directory / f"encoder{suffix}.onnx"),
                decoder=str(directory / f"decoder{suffix}.onnx"),
                tokens=str(directory / "tokens.txt"),
                num_threads=threads,
            )
        return self._recognizer

    def transcribe(self, samples, sample_rate=None):
        """整段采样送一次识别。空音频返回 ""，不编造文本。"""
        array = np.asarray(samples, dtype=np.float32).reshape(-1)
        if array.size == 0:
            return ""
        rate = int(sample_rate or self.sample_rate)
        array = self._to_model_rate(array, rate)
        rate = self.sample_rate
        recognizer = self.ensure_ready()
        stream = recognizer.create_stream()
        stream.accept_waveform(rate, array)
        stream.accept_waveform(rate, np.zeros(int(TAIL_SILENCE_S * rate), dtype=np.float32))
        stream.input_finished()
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        return (recognizer.get_result(stream) or "").strip()

    def _to_model_rate(self, array, rate):
        """把任意采样率整成识别模型的采样率（实现见 audio_io.resample）。"""
        from voice import audio_io

        return audio_io.resample(array, rate, self.sample_rate)