"""把“真实的按下/松开”变成事件，只处理指定的那一个键。

项目说明书.md:886、924：真按钮必须有按下和松开两个信号；只读字符、
再按一次切换状态都不能替代松开。Q-I-02（USB 按钮/脚踏型号）未裁定，
所以本模块只提供开发级输入：
- KeyboardAdapter：绑 tkinter 控件的 <KeyPress>/<KeyRelease>（默认空格），
  自己抑制系统自动重复，保证一次按住只发一个 press、松开发一个 release；
  没有按下的 release 一律丢掉并计数，不发起提问。
- FakeAdapter：给纯测试用，脚本化发事件，不碰任何设备。

导入本模块不 import tkinter，也不打开设备。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import time
from dataclasses import dataclass

KIND_PRESS = "press"
KIND_RELEASE = "release"
KIND_CANCEL = "cancel"
KIND_DEVICE_LOST = "device_lost"


@dataclass(frozen=True)
class InputEvent:
    kind: str
    at: float
    source: str = ""
    key: str = ""

    def __str__(self):
        return f"{self.kind}@{self.at:.3f}"


class KeyboardAdapter:
    """开发级键盘输入。只认 key（默认 space），别的键不动。"""

    def __init__(self, widget, on_event, key="space", clock=None, source="keyboard", emit_cancel_on_escape=True):
        self.widget = widget
        self.on_event = on_event
        self.key = str(key)
        self._clock = clock or time.monotonic
        self.source = source
        self.emit_cancel_on_escape = emit_cancel_on_escape
        self.down = False
        self.repeats_suppressed = 0
        self.unpaired_releases = 0
        self.bound = False

    def bind(self):
        if self.bound or self.widget is None:
            return self
        self.widget.bind("<KeyPress>", self._on_key_press, add="+")
        self.widget.bind("<KeyRelease>", self._on_key_release, add="+")
        self.bound = True
        return self

    def bind_mouse(self):
        """大按钮上的鼠标按下/松开，和键盘走同一套语义。"""
        if self.bound or self.widget is None:
            return self
        self.widget.bind("<ButtonPress-1>", self._on_mouse_press, add="+")
        self.widget.bind("<ButtonRelease-1>", self._on_mouse_release, add="+")
        self.bound = True
        return self

    # ---- 事件源 --------------------------------------------------------
    def _emit(self, kind, key=None):
        event = InputEvent(kind, self._clock(), self.source, key or self.key)
        if self.on_event is not None:
            self.on_event(event)
        return event

    def _on_key_press(self, event):
        keysym = getattr(event, "keysym", "")
        if keysym == "Escape" and self.emit_cancel_on_escape:
            # 开发时用 Esc 取消这一轮；真机不预选取消方式（Q-I-02 未定）。
            self.down = False
            self._emit(KIND_CANCEL, key="Escape")
            return "break"
        if keysym != self.key:
            return None
        if self.down:
            # 系统自动重复：按住期间会连发 KeyPress，不重开窗口也不清采样。
            self.repeats_suppressed += 1
            return "break"
        self.down = True
        self._emit(KIND_PRESS)
        return "break"

    def _on_key_release(self, event):
        if getattr(event, "keysym", "") != self.key:
            return None
        if not self.down:
            # 没有按下的松开：不发起提问（项目说明书.md:888）。
            self.unpaired_releases += 1
            return "break"
        self.down = False
        self._emit(KIND_RELEASE)
        return "break"

    def _on_mouse_press(self, event):  # noqa: ARG002 - tkinter 回调签名
        if self.down:
            self.repeats_suppressed += 1
            return "break"
        self.down = True
        self._emit(KIND_PRESS, key="mouse")
        return "break"

    def _on_mouse_release(self, event):  # noqa: ARG002
        if not self.down:
            self.unpaired_releases += 1
            return "break"
        self.down = False
        self._emit(KIND_RELEASE, key="mouse")
        return "break"

    def stats(self):
        return {
            "down": self.down,
            "repeats_suppressed": self.repeats_suppressed,
            "unpaired_releases": self.unpaired_releases,
        }


class FakeAdapter:
    """脚本化输入，给单测和自测轨迹用（不碰设备、不碰 tkinter）。"""

    def __init__(self, on_event=None, clock=None, source="fake"):
        self.on_event = on_event
        self._clock = clock or time.monotonic
        self.source = source
        self.log = []

    def _emit(self, kind, key=""):
        event = InputEvent(kind, self._clock(), self.source, key)
        self.log.append(event)
        if self.on_event is not None:
            self.on_event(event)
        return event

    def press(self, key=""):
        return self._emit(KIND_PRESS, key)

    def release(self, key=""):
        return self._emit(KIND_RELEASE, key)

    def cancel(self, key="fake"):
        return self._emit(KIND_CANCEL, key)

    def device_lost(self):
        return self._emit(KIND_DEVICE_LOST)

    def script(self, kinds, gap=0.0):
        """按给定顺序发事件，例如 ["press", "release"]。"""
        for kind in kinds:
            getattr(self, kind)()
            if gap:
                time.sleep(gap)
        return self.log