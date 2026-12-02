"""一次“按住说话”的会话状态机（项目说明书.md:884-928）。

状态：idle → listening → recognizing → answering → speaking → idle，
另有 cancelled（这一次不要了）。规则只有几条，其余都靠别处：

- 每轮给一个 request_id；识别回来、问答回来、开口之前各核对一次，
  编号不是当前轮就整轮丢掉：不朗读、不回填上一件物品、不写任何状态
  （项目说明书.md:890）。
- speaking 期间新的按下 = barge-in：先停播、把旧轮作废，再开新窗口。
- 识别为空不编造，只说“没听清/这一段没有声音”这类候选句，且候选句
  未批准（Q-I-05）时默认不朗读，只在控制台显示。
- 问答抛异常只读故障句，绝不读成“没有这件东西的记录”（项目说明书.md:904）。
- 朗读前过 safe_for_speech()：带路径/文件名整段不念；屏幕提示语去掉；
  内部取值从原文里抠掉，剩下的中文原句照读。不另写成“尚未分开”，
  也不另编“我不能确定。”。抠完若只剩标点，就不送朗读。

本模块不加载模型、不开麦、不连库：识别/问答/朗读都是注入的对象，
单测里全用假的（项目说明书.md:974）。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import re
import time
from dataclasses import dataclass, field

STATE_IDLE = "idle"
STATE_LISTENING = "listening"
STATE_RECOGNIZING = "recognizing"
STATE_ANSWERING = "answering"
STATE_SPEAKING = "speaking"
STATE_CANCELLED = "cancelled"
STATES = (
    STATE_IDLE,
    STATE_LISTENING,
    STATE_RECOGNIZING,
    STATE_ANSWERING,
    STATE_SPEAKING,
    STATE_CANCELLED,
)

# 只有屏幕上说得通的提示语，朗读时整句去掉（项目说明书.md:902）。
PHOTO_HINTS = (
    "请查看该时刻保存的照片",
    "请查看那一刻保存的照片",
    "请查看照片",
    "请看照片",
    "请看保存的照片",
)

# 内部取值：从朗读文本里去掉这些词及其赋值，剩下的中文原句照读。
INTERNAL_VALUES = ("unseparated", "conflict", "instance_id", "object_id", "分记编号")
INTERNAL_TOKEN_RE = re.compile(
    r"(?:unseparated|conflict|instance_id|object_id|分记编号)"
    r"(?:\s*=\s*[A-Za-z0-9_.-]+)?",
    re.IGNORECASE,
)
PUNCT_ONLY_RE = re.compile(r"^[\s。．，,、；;：:！!？?·…\-—–]*$")

ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/]|\\\\|/")
FILE_EXT_RE = re.compile(r"\.(?:jpe?g|png|bmp|wav|onnx|db|sqlite3?)\b", re.IGNORECASE)

# 片段被丢弃时用哪句候选话术；空识别/太短/静音各自对应一句。
DROP_PROMPTS = {
    "empty": "heard_nothing",
    "too_short": "heard_nothing",
    "silent": "heard_nothing",
    "too_long": "too_long",
    "dropped": None,
}


@dataclass(frozen=True)
class Speech:
    """送朗读的最终文本，以及它为什么变成这样。"""

    text: str
    reason: str
    original: str = ""


def _strip_internal_tokens(text: str) -> str:
    """去掉内部取值，保留剩下的中文；不另写一句。"""
    cleaned = INTERNAL_TOKEN_RE.sub("", text)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"(?:\s*[，,；;、]\s*)+", "，", cleaned)
    cleaned = cleaned.strip()
    cleaned = cleaned.strip("，,；;、 ")
    if not cleaned or PUNCT_ONLY_RE.match(cleaned):
        return ""
    return cleaned


def safe_for_speech(reply):
    """把问答原文变成可以念出口的一句话。

    reason: ok / path / photo / internal / empty。
    朗读只用第一项原文。位置、动作和来源这些事实用语，送去朗读之前不改写。
    不得把 unseparated 或 conflict 读给老人听，也不得读出分记编号这类内部名字。
    不整句换成尚未分开的临时句，也不另编“我不能确定。”。
    """
    original = "" if reply is None else str(reply)
    text = original.strip()
    if not text:
        return Speech("", "empty", original)
    if ABS_PATH_RE.search(text) or FILE_EXT_RE.search(text):
        # 带绝对路径、分隔符或文件名：整段不送朗读。
        return Speech("", "path", original)
    for hint in PHOTO_HINTS:
        text = text.replace(hint, "")
    # 去掉提示语后可能留下连着的标点，压成一个；不改动位置事实本身。
    text = re.sub(r"([。，、,])\1+", r"\1", text).strip()
    had_internal = any(token in text for token in INTERNAL_VALUES)
    if had_internal:
        text = _strip_internal_tokens(text)
        if not text or PUNCT_ONLY_RE.match(text):
            return Speech("", "internal", original)
        return Speech(text, "ok", original)
    if not text or PUNCT_ONLY_RE.match(text) or text in {"。", ".", "，", ","}:
        return Speech("", "photo" if any(hint in original for hint in PHOTO_HINTS) else "empty", original)
    return Speech(text, "ok", original)


@dataclass
class RoundTrace:
    """一轮的轨迹：给控制台、单测和证据用。只放内存。"""

    request_id: int
    events: list = field(default_factory=list)
    heard: str = ""
    reply: str = ""
    spoken: str = ""
    speech_reason: str = ""
    result: str = ""
    prompt_key: str = ""
    prompt_text: str = ""
    prompt_spoken: bool = False
    timings: dict = field(default_factory=dict)

    def note(self, text):
        self.events.append(text)
        return self


class VoiceSession:
    def __init__(
        self,
        *,
        gate,
        transcriber,
        responder,
        speaker,
        prompts=None,
        clock=None,
        last_object_id=None,
        allow_unapproved_prompts=False,
        on_log=None,
    ):
        self.gate = gate
        self.transcriber = transcriber
        self.responder = responder
        self.speaker = speaker
        self.prompts = prompts or {}
        self._clock = clock or time.monotonic
        self.last_object_id = last_object_id
        self.allow_unapproved_prompts = bool(allow_unapproved_prompts)
        self.on_log = on_log

        self.state = STATE_IDLE
        self.request_id = 0
        self.heard = ""
        self.reply = ""
        self.spoken = ""
        self.last_heard = ""
        self.last_reply = ""
        self.last_spoken = ""
        self.last_prompt_key = None
        self.last_trace = None
        self.traces = []
        self.logs = []
        self._cancelled = set()
        self._press_at = None
        self.stats = {
            "rounds": 0,
            "submitted": 0,
            "outside_blocks": 0,
            "empty_asr": 0,
            "stale": 0,
            "ask_error": 0,
            "speech_skipped": 0,
            "played": 0,
            "playback_failed": 0,
            "barged_in": 0,
            "cancelled": 0,
            "device_lost": 0,
            "prompts_shown": 0,
        }

    # ---- 小工具 --------------------------------------------------------
    def _log(self, message):
        line = f"[{self.state}] {message}"
        self.logs.append(line)
        if self.on_log is not None:
            self.on_log(line)

    def _is_current(self, request_id):
        return request_id == self.request_id and request_id not in self._cancelled

    def _invalidate(self):
        self._cancelled.add(self.request_id)

    def _stop_speaking(self):
        stopper = getattr(self.speaker, "stop", None)
        if callable(stopper):
            try:
                stopper()
            except Exception as exc:  # 停播失败不该让状态机崩掉
                self._log(f"停播失败：{type(exc).__name__}: {exc}")

    def _set_state(self, state):
        if state not in STATES:
            raise ValueError(f"未知状态：{state!r}")
        self.state = state

    def _prompt(self, trace, key):
        """取候选话术。未批准时默认不朗读，只在轨迹与控制台里留痕。"""
        entry = (self.prompts or {}).get(key) if key else None
        if not isinstance(entry, dict):
            return
        text = str(entry.get("text") or "").strip()
        approved = entry.get("approved") is True
        trace.prompt_key = key
        trace.prompt_text = text
        self.last_prompt_key = key
        self.stats["prompts_shown"] += 1
        if not approved and not self.allow_unapproved_prompts:
            trace.note(f"候选句 {key} 尚未批准（pending={entry.get('pending')}），不朗读")
            self._log(f"候选句 {key} 未批准，只在屏幕上显示：{text}")
            return
        if not text or not self._is_current(trace.request_id):
            return
        try:
            spoke = self.speaker.say(text)
        except Exception as exc:
            trace.note(f"候选句朗读失败：{type(exc).__name__}: {exc}")
            return
        trace.prompt_spoken = bool(spoke)
        if not approved:
            trace.note(f"开发模式：读了未批准候选句 {key}")

    # ---- 输入事件 ------------------------------------------------------
    def on_press(self, source="key"):
        """按下。重复按下不重开窗口；忙时按下先作废旧轮（barge-in）。"""
        if self.state == STATE_LISTENING:
            self.gate.press(self.request_id)
            self._log("重复按下：不重开窗口、不清采样")
            return False
        if self.state in (STATE_RECOGNIZING, STATE_ANSWERING, STATE_SPEAKING):
            self._invalidate()
            self._stop_speaking()
            self._log(f"打断第 {self.request_id} 轮：旧答与旧状态一律丢弃")
            if self.state == STATE_SPEAKING:
                self.stats["barged_in"] += 1
            else:
                self.stats["stale"] += 1
        self.request_id += 1
        self._cancelled.discard(self.request_id)
        self._set_state(STATE_LISTENING)
        self.gate.press(self.request_id)
        self._press_at = self._clock()
        self.heard = ""
        self.reply = ""
        self.spoken = ""
        self._log(f"按下（{source}）：开窗，第 {self.request_id} 轮")
        return True

    def push_audio(self, block):
        if self.state != STATE_LISTENING:
            # 窗口没开时送进来的声音：丢掉并计数，不自动开轮（项目说明书.md:888）。
            self.stats["outside_blocks"] += 1
            return False
        return self.gate.push_audio(block)

    def on_release(self, source="key"):
        """松开：把窗口里这一段走完一遍。返回本轮轨迹（或 None）。"""
        if self.state != STATE_LISTENING:
            self._log("松开时没有打开的窗口：不发起提问")
            return None
        released_at = self._clock()
        clip = self.gate.release()
        if clip is None:
            self._set_state(STATE_IDLE)
            return None

        request_id = clip.request_id
        trace = RoundTrace(request_id)
        trace.timings["release_at"] = released_at
        if self._press_at is not None:
            trace.timings["held_s"] = released_at - self._press_at
        self.traces.append(trace)
        self.last_trace = trace
        self.stats["rounds"] += 1

        if not clip.ok:
            self._set_state(STATE_IDLE)
            trace.result = clip.reason
            trace.note(f"片段丢弃：{clip.reason}")
            self._log(f"第 {request_id} 轮丢弃：{clip.reason}")
            self._prompt(trace, DROP_PROMPTS.get(clip.reason))
            return trace

        # 1) 识别
        self._set_state(STATE_RECOGNIZING)
        self.stats["submitted"] += 1
        try:
            text = self.transcriber.transcribe(clip.samples)
        except Exception as exc:
            self._set_state(STATE_IDLE)
            trace.result = "asr_error"
            trace.note(f"识别异常：{type(exc).__name__}: {exc}")
            self._log(f"识别异常：{type(exc).__name__}: {exc}")
            self._prompt(trace, "service_error")
            return trace
        trace.timings["asr_done_at"] = self._clock()
        if not self._is_current(request_id):
            trace.result = "stale"
            self.stats["stale"] += 1
            trace.note("识别回来时已不是当前轮：丢弃")
            return trace

        heard = (text or "").strip()
        trace.heard = heard
        self.heard = heard
        self.last_heard = heard
        if not heard:
            self._set_state(STATE_IDLE)
            trace.result = "empty_asr"
            self.stats["empty_asr"] += 1
            self._log("识别结果为空：不提交问答，也不说成成功")
            self._prompt(trace, "not_heard")
            return trace

        # 2) 问答
        self._set_state(STATE_ANSWERING)
        try:
            reply, new_last, path = self.responder(heard, self.last_object_id)
        except Exception as exc:
            self._set_state(STATE_IDLE)
            trace.result = "ask_error"
            self.stats["ask_error"] += 1
            trace.note(f"问答异常：{type(exc).__name__}: {exc}（不得读成“没有记录”）")
            self._log(f"问答异常：{type(exc).__name__}: {exc}")
            self._prompt(trace, "service_error")
            return trace
        trace.timings["ask_done_at"] = self._clock()
        if not self._is_current(request_id):
            # 旧答：不朗读，也不把上一件物品改成旧值。
            trace.result = "stale"
            self.stats["stale"] += 1
            trace.note("问答回来时已不是当前轮：旧答丢弃，不回填上一件物品")
            return trace

        self.reply = str(reply or "")
        self.last_reply = self.reply
        trace.reply = self.reply
        trace.answer_path = str(path) if path else ""
        if new_last:
            # 会话里的“上一件物品”按问答返回值更新（项目说明书.md:900）。
            self.last_object_id = new_last

        # 3) 朗读
        speech = safe_for_speech(self.reply)
        trace.speech_reason = speech.reason
        if not speech.text:
            self._set_state(STATE_IDLE)
            trace.result = f"speech_skipped:{speech.reason}"
            self.stats["speech_skipped"] += 1
            if speech.reason == "path":
                message = "回答含路径或文件名：整段不送朗读"
            elif speech.reason == "internal":
                message = "去掉内部取值后没有剩下可念的中文：不送朗读，也不另编一句"
            elif speech.reason == "photo":
                message = "去掉屏幕提示语后没有剩下可念的中文：不送朗读，也不另编一句"
            else:
                message = "朗读文本为空：不送朗读，也不另编一句"
            trace.note(message)
            self._log(message)
            return trace

        self._set_state(STATE_SPEAKING)
        if not self._is_current(request_id):
            trace.result = "stale"
            self.stats["stale"] += 1
            return trace
        self.spoken = speech.text
        self.last_spoken = speech.text
        trace.spoken = speech.text
        trace.timings["speak_start_at"] = self._clock()
        try:
            played = self.speaker.say(speech.text)
        except Exception as exc:
            played = False
            trace.note(f"朗读异常：{type(exc).__name__}: {exc}")
        trace.timings["speak_end_at"] = self._clock()
        if not self._is_current(request_id):
            trace.result = "barged_in"
            trace.note("朗读期间被打断：不算本轮说完了")
            return trace
        if not played:
            self._set_state(STATE_IDLE)
            trace.result = "playback_failed"
            self.stats["playback_failed"] += 1
            trace.note("播放失败：不改写成“已保存音频”")
            self._log("播放失败：不把回答改成“已保存音频”")
            return trace
        self._set_state(STATE_IDLE)
        trace.result = "ok"
        self.stats["played"] += 1
        start = getattr(self.speaker, "last_start_time", None)
        if start is not None:
            trace.timings["first_sound_at"] = start
            if self._press_at is not None:
                trace.timings["to_first_sound_s"] = start - released_at
        self._log(f"第 {request_id} 轮说完：{self.spoken}")
        return trace

    def on_cancel(self, source="key"):
        """取消：丢弃半句，旧答不播放、不改状态。"""
        self._invalidate()
        self._stop_speaking()
        if self.state == STATE_LISTENING:
            self.gate.cancel()
        self.stats["cancelled"] += 1
        self._set_state(STATE_CANCELLED)
        self._log(f"取消（{source}）：这一轮不要了")
        return True

    def on_device_lost(self, source="device"):
        """采集中途设备断开：不提交半句（项目说明书.md:888）。"""
        if self.state == STATE_LISTENING:
            self.gate.device_lost()
            self.stats["device_lost"] += 1
            self._set_state(STATE_CANCELLED)
            self._log("设备断开：丢弃不完整采样")
            return True
        return False

    # ---- 观测 ----------------------------------------------------------
    def snapshot(self):
        return {
            "state": self.state,
            "request_id": self.request_id,
            "last_object_id": self.last_object_id,
            "last_heard": self.last_heard,
            "last_reply": self.last_reply,
            "last_spoken": self.last_spoken,
            "last_prompt_key": self.last_prompt_key,
            "stats": dict(self.stats),
        }