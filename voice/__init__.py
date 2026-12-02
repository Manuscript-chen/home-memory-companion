"""节点 I 语音入口包（项目说明书.md:924）。

只做“按住说话”这一条路的接线：
    voice/input_adapter.py   把真实按下/松开变成事件（开发级键盘输入）
    voice/voice_gate.py      采集窗口：开窗、收块、松开交一段、取消丢弃
    voice/asr.py             sherpa-onnx 识别（懒加载）
    voice/voice_session.py   6 态状态机 + request_id + 朗读前过滤
    voice/tts.py             melo 整句合成与播放（可被 barge-in 停）
    voice/voice.py           薄入口：松手 → 识别 → ask_once → 合成播放
    voice/console.py         桌面控制台（大按钮 + 空格）
    voice/acceptance.py      预检查与假设备自测（A3/A4 的正式验收不在本轮）

导入本包不加载模型、不开麦、不连库（项目说明书.md:974）：下面的导出
全部是惰性的，只有真正取某个名字时才 import 对应子模块。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

from importlib import import_module

__version__ = "0.1.0"

_SUBMODULES = {
    "audio_io",
    "asr",
    "config",
    "console",
    "hotwords",
    "input_adapter",
    "tts",
    "voice",
    "voice_gate",
    "voice_session",
}

__all__ = ["__version__", *sorted(_SUBMODULES)]


def __getattr__(name):  # PEP 562：惰性取出子模块，导入包本身没有副作用
    if name in _SUBMODULES:
        module = import_module(f"{__name__}.{name}")
        globals()[name] = module
        return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(__all__)