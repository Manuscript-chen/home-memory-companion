r"""节点 I 语音入口的纯测试：只用标准库 unittest（项目说明书.md:974）。

这里不加载识别/合成模型、不开麦克风与喇叭、不连 data/memory.db：
识别、问答、朗读、时钟全是假的。真机与真人 20 轮不在本文件里。

跑法（在 参考实现 下）：
    .\.venv\Scripts\python.exe -m unittest discover -s voice -p "test_*.py" -v

注意：`discover -s voice` 会把 voice/ 目录本身塞进 sys.path，那里有一个
voice.py，`import voice` 会被它挡住（当成同名单文件模块）。下面先把这一项
从 sys.path 里剔掉，保证导入的是 voice/ 包。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = _REPO_ROOT
PACKAGE_DIR = Path(__file__).resolve().parent
sys.path = [str(ROOT)] + [
    entry for entry in sys.path if Path(entry or ".").resolve() != PACKAGE_DIR
]

from answer import UNSEPARATED_TEMP  # noqa: E402
from voice import config as vconfig  # noqa: E402
from voice import hotwords as hotwords_module  # noqa: E402
from voice import input_adapter  # noqa: E402
from voice import voice_gate  # noqa: E402
from voice import voice_session  # noqa: E402

BLOCK = np.full(1600, 0.05, dtype=np.float32)  # 0.1 s @16 kHz


class Clock:
    def __init__(self, start=1000.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


class FakeAsr:
    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = 0
        self.seconds = []

    def transcribe(self, samples):
        self.calls += 1
        self.seconds.append(len(samples) / 16000)
        return self.texts.pop(0) if self.texts else ""


class FakeResponder:
    def __init__(self, replies=None, error=None):
        self.replies = list(replies or [])
        self.error = error
        self.seen = []

    def __call__(self, text, last_object_id):
        self.seen.append((text, last_object_id))
        if self.error is not None:
            raise self.error
        if not self.replies:
            return ("我没有这个物品的记录。", last_object_id, "")
        reply = self.replies.pop(0)
        if isinstance(reply, tuple):
            return reply
        return (reply, last_object_id, "")


class FakeSpeaker:
    def __init__(self, ok=True, on_say=None):
        self.said = []
        self.stopped = 0
        self.ok = ok
        self.on_say = on_say
        self.last_start_time = None

    def say(self, text):
        self.said.append(text)
        if self.on_say is not None:
            self.on_say(self, text)
        self.last_start_time = 2000.0
        return self.ok

    def stop(self):
        self.stopped += 1


def build(texts, *, replies=None, error=None, prompts=None, clock=None, speaker=None):
    gate = voice_gate.PushToTalk(sample_rate=16000, min_speech_s=0.30, energy_floor=0.005, clock=clock)
    asr = FakeAsr(texts)
    responder = FakeResponder(replies=replies, error=error)
    speaker = speaker if speaker is not None else FakeSpeaker()
    session = voice_session.VoiceSession(
        gate=gate,
        transcriber=asr,
        responder=responder,
        speaker=speaker,
        prompts=prompts if prompts is not None else vconfig.load_prompts(),
        clock=clock,
    )
    return session, asr, responder, speaker


def hold(session, blocks=4):
    session.on_press("test")
    for _ in range(blocks):
        session.push_audio(BLOCK)


class ImportHygieneTest(unittest.TestCase):
    def test_import_does_not_pull_models_or_audio(self):
        for module in ("sherpa_onnx", "sounddevice", "tkinter"):
            self.assertNotIn(module, sys.modules, f"导入 voice 后不该已经加载 {module}")

    def test_package_exports_are_lazy(self):
        import voice

        for name in ("voice_gate", "voice_session", "input_adapter", "asr", "tts", "hotwords"):
            self.assertTrue(hasattr(voice, name), name)


class GateTest(unittest.TestCase):
    def test_press_clears_previous_window(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.1)
        gate.press(1)
        gate.push_audio(BLOCK)
        gate.cancel()
        gate.press(2)
        gate.push_audio(BLOCK)
        clip = gate.release()
        self.assertEqual(clip.request_id, 2)
        self.assertAlmostEqual(len(clip.samples), len(BLOCK))

    def test_repeat_press_keeps_samples(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.1)
        gate.press(1)
        gate.push_audio(BLOCK)
        self.assertFalse(gate.press(1))
        gate.push_audio(BLOCK)
        clip = gate.release()
        self.assertTrue(clip.ok)
        self.assertEqual(len(clip.samples), 2 * len(BLOCK))
        self.assertEqual(gate.stats.repeat_presses, 1)

    def test_release_without_press_submits_nothing(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.1)
        self.assertIsNone(gate.release())
        self.assertEqual(gate.stats.unpaired_releases, 1)

    def test_cancel_discards_half_sentence(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.1)
        gate.press(1)
        gate.push_audio(BLOCK)
        gate.cancel()
        self.assertIsNone(gate.release())

    def test_device_lost_discards_half_sentence(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.1)
        gate.press(1)
        gate.push_audio(BLOCK)
        gate.device_lost()
        self.assertIsNone(gate.release())
        self.assertEqual(gate.stats.device_lost, 1)

    def test_outside_blocks_are_dropped(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.1)
        self.assertFalse(gate.push_audio(BLOCK))
        self.assertEqual(gate.stats.outside_blocks, 1)

    def test_short_and_silent_are_rejected(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.3, energy_floor=0.005)
        gate.press(1)
        gate.push_audio(np.full(1600, 0.5, dtype=np.float32))  # 0.1 s
        self.assertEqual(gate.release().reason, voice_gate.CLIP_TOO_SHORT)

        gate.press(2)
        gate.push_audio(np.zeros(16000, dtype=np.float32))
        self.assertEqual(gate.release().reason, voice_gate.CLIP_SILENT)

    def test_too_long_is_dropped_whole(self):
        gate = voice_gate.PushToTalk(min_speech_s=0.1, max_speech_s=0.5)
        gate.press(1)
        self.assertTrue(gate.push_audio(BLOCK))
        self.assertFalse(gate.push_audio(np.full(16000, 0.05, dtype=np.float32)))
        self.assertEqual(gate.release().reason, voice_gate.CLIP_TOO_LONG)


class SessionTest(unittest.TestCase):
    def test_release_without_press_does_not_ask(self):
        session, asr, responder, _ = build([])
        self.assertIsNone(session.on_release("test"))
        self.assertEqual(asr.calls, 0)
        self.assertEqual(responder.seen, [])

    def test_one_press_one_submit(self):
        session, asr, responder, speaker = build(["钥匙在哪"], replies=["摄像头看到钥匙在玄关柜。"])
        hold(session)
        trace = session.on_release("test")
        self.assertEqual(asr.calls, 1)
        self.assertEqual(len(responder.seen), 1)
        self.assertEqual(trace.result, "ok")
        self.assertEqual(speaker.said, ["摄像头看到钥匙在玄关柜。"])

    def test_empty_asr_does_not_ask(self):
        session, asr, responder, speaker = build([""])
        hold(session)
        trace = session.on_release("test")
        self.assertEqual(trace.result, "empty_asr")
        self.assertEqual(responder.seen, [])
        self.assertEqual(speaker.said, [])
        self.assertEqual(trace.prompt_key, "not_heard")
        self.assertFalse(trace.prompt_spoken)

    def test_stale_answer_is_dropped(self):
        holder = {}

        def responder(text, last_object_id):
            holder["session"].on_press("test")  # 问答期间又按下了
            return ("摄像头看到钥匙在玄关柜。", "keys", "")

        gate = voice_gate.PushToTalk(min_speech_s=0.1)
        speaker = FakeSpeaker()
        session = voice_session.VoiceSession(
            gate=gate, transcriber=FakeAsr(["钥匙在哪"]), responder=responder, speaker=speaker, prompts={}
        )
        holder["session"] = session
        hold(session)
        trace = session.on_release("test")
        self.assertEqual(trace.result, "stale")
        self.assertEqual(speaker.said, [])
        self.assertIsNone(session.last_object_id)

    def test_barge_in_stops_playback_and_keeps_new_round(self):
        holder = {}

        def on_say(spk, text):
            if not holder.get("done"):
                holder["done"] = True
                holder["session"].on_press("test")

        speaker = FakeSpeaker(on_say=on_say)
        session, _, _, _ = build(
            ["钥匙在哪"], replies=["摄像头看到钥匙在玄关柜。"], speaker=speaker
        )
        holder["session"] = session
        hold(session)
        trace = session.on_release("test")
        self.assertEqual(trace.result, "barged_in")
        self.assertGreaterEqual(speaker.stopped, 1)
        self.assertEqual(session.state, voice_session.STATE_LISTENING)

    def test_answer_with_path_is_not_spoken(self):
        session, _, _, speaker = build(
            ["钥匙在哪"], replies=[(r"钥匙在玄关柜，图见 data\evidence\keys.jpg", "keys", "data/evidence/keys.jpg")]
        )
        hold(session)
        trace = session.on_release("test")
        self.assertTrue(trace.result.startswith("speech_skipped"))
        self.assertEqual(speaker.said, [])
        self.assertEqual(session.stats["speech_skipped"], 1)

    def test_unseparated_reads_remaining_chinese(self):
        session, _, _, speaker = build(
            ["钥匙在哪"], replies=[("状态 unseparated，instance_id=2，编号 7", "keys", "")]
        )
        hold(session)
        session.on_release("test")
        self.assertEqual(speaker.said, ["状态，编号 7"])
        self.assertNotIn("unseparated", speaker.said[0])
        self.assertNotIn("instance_id", speaker.said[0])
        self.assertNotEqual(speaker.said[0], UNSEPARATED_TEMP)

    def test_ask_error_reads_fault_not_no_record(self):
        session, _, _, speaker = build(["钥匙在哪"], error=RuntimeError("库打不开（模拟）"))
        hold(session)
        trace = session.on_release("test")
        self.assertEqual(trace.result, "ask_error")
        self.assertEqual(trace.prompt_key, "service_error")
        self.assertEqual(speaker.said, [])
        self.assertNotIn("的记录", trace.prompt_text or "")

    def test_playback_failure_is_not_success(self):
        session, _, _, _ = build(
            ["钥匙在哪"], replies=["摄像头看到钥匙在玄关柜。"], speaker=FakeSpeaker(ok=False)
        )
        hold(session)
        trace = session.on_release("test")
        self.assertEqual(trace.result, "playback_failed")
        self.assertEqual(trace.spoken, "摄像头看到钥匙在玄关柜。")
        self.assertEqual(session.state, voice_session.STATE_IDLE)

    def test_last_object_is_carried_and_updated(self):
        session, _, responder, _ = build(
            ["钥匙在哪", "它呢"],
            replies=[("摄像头看到钥匙在玄关柜。", "keys", ""), ("摄像头看到钥匙在茶几垫。", "keys", "")],
        )
        hold(session)
        session.on_release("test")
        self.assertEqual(session.last_object_id, "keys")
        hold(session)
        session.on_release("test")
        self.assertEqual(responder.seen[1][1], "keys")

    def test_stale_round_does_not_update_last_object(self):
        holder = {}

        def responder(text, last_object_id):
            holder["session"].on_cancel("test")
            return ("摄像头看到钥匙在玄关柜。", "keys", "")

        session = voice_session.VoiceSession(
            gate=voice_gate.PushToTalk(min_speech_s=0.1),
            transcriber=FakeAsr(["钥匙在哪"]),
            responder=responder,
            speaker=FakeSpeaker(),
            prompts={},
        )
        holder["session"] = session
        hold(session)
        trace = session.on_release("test")
        self.assertEqual(trace.result, "stale")
        self.assertIsNone(session.last_object_id)

    def test_cancel_stops_playback_and_discards_round(self):
        session, _, _, speaker = build(["钥匙在哪"], replies=["摄像头看到钥匙在玄关柜。"])
        hold(session)
        session.on_cancel("test")
        self.assertEqual(session.state, voice_session.STATE_CANCELLED)
        self.assertEqual(speaker.stopped, 1)
        self.assertIsNone(session.on_release("test"))

    def test_device_lost_while_listening(self):
        session, asr, _, _ = build(["钥匙在哪"])
        hold(session)
        self.assertTrue(session.on_device_lost())
        self.assertIsNone(session.on_release("test"))
        self.assertEqual(asr.calls, 0)
        self.assertEqual(session.state, voice_session.STATE_CANCELLED)

    def test_timing_is_monotonic_and_unrounded(self):
        clock = Clock()
        session, _, _, _ = build(["钥匙在哪"], replies=["摄像头看到钥匙在玄关柜。"], clock=clock)
        session.on_press("test")
        for _ in range(4):
            clock.advance(0.1)
            session.push_audio(BLOCK)
        clock.advance(0.2)
        trace = session.on_release("test")
        self.assertAlmostEqual(trace.timings["held_s"], 0.6, places=6)
        self.assertIn("to_first_sound_s", trace.timings)


class SpeechFilterTest(unittest.TestCase):
    def test_plain_text_passes(self):
        speech = voice_session.safe_for_speech("摄像头看到钥匙在玄关柜。")
        self.assertEqual(speech.reason, "ok")
        self.assertEqual(speech.text, "摄像头看到钥匙在玄关柜。")

    def test_path_text_is_skipped_whole(self):
        self.assertEqual(voice_session.safe_for_speech(r"看 data\evidence\a.jpg").text, "")
        self.assertEqual(voice_session.safe_for_speech("C:/home/a.png").reason, "path")

    def test_photo_hint_is_removed(self):
        speech = voice_session.safe_for_speech("我不能确定。请查看该时刻保存的照片。")
        self.assertEqual(speech.text, "我不能确定。")
        self.assertEqual(speech.reason, "ok")

    def test_internal_values_are_stripped(self):
        speech = voice_session.safe_for_speech("conflict；instance_id=2")
        self.assertEqual(speech.text, "")
        self.assertEqual(speech.reason, "internal")
        original = voice_session.safe_for_speech("这两件还没有分开。")
        # 若问答原文本身已是中文原句，照读，不另换一句。
        self.assertEqual(original.reason, "ok")
        self.assertEqual(original.text, "这两件还没有分开。")

    def test_empty_reply(self):
        self.assertEqual(voice_session.safe_for_speech("").reason, "empty")


class HotwordsTest(unittest.TestCase):
    def test_dedup_and_sorted_and_excluded(self):
        vocab = {
            "objects": [
                {"id": "keys", "aliases": ["钥匙", "钥匙串", "钥匙"]},
                {"id": "glasses_case", "aliases": ["眼镜盒", "看报纸的眼镜"]},
            ],
            "slots": [{"id": "a", "aliases": ["茶几垫", "钥匙"]}],
        }
        lines = hotwords_module.alias_lines(vocab, exclude=["看报纸的眼镜"])
        self.assertEqual(lines, sorted(lines))
        self.assertEqual(lines.count("钥匙"), 1)
        self.assertNotIn("看报纸的眼镜", lines)
        self.assertEqual(len(lines), 4)  # 钥匙 钥匙串 眼镜盒 茶几垫

    def test_write_is_stable(self):
        vocab = hotwords_module.load_vocab()
        first = hotwords_module.alias_lines(vocab)
        second = hotwords_module.alias_lines(vocab)
        self.assertEqual(first, second)

    def test_config_excludes_unconfirmed_alias(self):
        config = vconfig.load_config()
        exclude = (config.get("asr") or {}).get("hotwords_exclude") or []
        lines = hotwords_module.alias_lines(hotwords_module.load_vocab(), exclude=exclude)
        self.assertNotIn("看报纸的眼镜", lines)


class PromptsTest(unittest.TestCase):
    def test_every_phrase_is_unapproved(self):
        table = vconfig.load_prompts()
        self.assertTrue(table)
        for key, entry in table.items():
            self.assertFalse(entry.get("approved"), key)
            self.assertEqual(entry.get("pending"), "Q-I-05", key)
            self.assertTrue(str(entry.get("text")).strip(), key)

    def test_fault_phrase_is_not_no_record(self):
        table = vconfig.load_prompts()
        self.assertNotIn("的记录", table["service_error"]["text"])


class InputAdapterTest(unittest.TestCase):
    def test_keyboard_press_release_pair(self):
        clock = Clock()
        events = []

        class FakeWidget:
            def bind(self, sequence, handler, add=None):
                self.handlers = getattr(self, "handlers", {})
                self.handlers[sequence] = handler

        widget = FakeWidget()
        adapter = input_adapter.KeyboardAdapter(widget, events.append, key="space", clock=clock).bind()

        class Key:
            def __init__(self, keysym):
                self.keysym = keysym

        adapter._on_key_press(Key("space"))
        adapter._on_key_press(Key("space"))  # 系统自动重复
        adapter._on_key_release(Key("space"))
        self.assertEqual([event.kind for event in events], [input_adapter.KIND_PRESS, input_adapter.KIND_RELEASE])
        self.assertEqual(adapter.repeats_suppressed, 1)

    def test_keyboard_ignores_unpaired_release_and_other_keys(self):
        events = []
        adapter = input_adapter.KeyboardAdapter(None, events.append, key="space")
        adapter.down = False

        class Key:
            def __init__(self, keysym):
                self.keysym = keysym

        adapter._on_key_release(Key("space"))
        adapter._on_key_press(Key("a"))
        self.assertEqual(events, [])
        self.assertEqual(adapter.unpaired_releases, 1)

    def test_fake_adapter_script(self):
        events = []
        adapter = input_adapter.FakeAdapter(events.append)
        adapter.script(["press", "release"])
        self.assertEqual([event.kind for event in events], ["press", "release"])


class IsolationGuardTest(unittest.TestCase):
    def test_real_database_is_refused(self):
        import isolation

        real = ROOT / "data" / "memory.db"
        self.assertFalse(isolation.is_isolated(real))
        with self.assertRaises(Exception):
            isolation.assert_isolated(real)


if __name__ == "__main__":
    unittest.main(verbosity=2)