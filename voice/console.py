"""桌面控制台：一个“按住说话”的大按钮（项目说明书.md:924、946）。

- 鼠标按住/松开 + 空格按住/松开，都走同一条状态机（voice_session）。
- 屏幕上显示状态、本轮 request_id、识别原文、回答原文、要念的句子、每轮耗时。
- 退出时释放麦克风与喇叭。
- 没有显示（远程会话、没装 tkinter）时给一句清楚的中文错误，不抛栈。
- `--trace` 不用显示、不用设备：用假识别/假问答/假朗读跑两条完整轨迹，
  这是“不接硬件的自测”入口。

开发级输入：Q-I-02（USB 按钮/脚踏）未裁定，本控制台不代表真机按钮已通过。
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
import sys
from pathlib import Path

if __package__ in (None, ""):  # 支持 python voice/console.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice import config as vconfig
from voice import voice_gate
from voice import voice_session

BUTTON_TEXT = "按住说话（空格也可以）"


class TraceSpeaker:
    """只记录不发声，给 --trace 和单测用。"""

    def __init__(self, ok=True):
        self.said = []
        self.stopped = 0
        self.ok = ok
        self.last_start_time = None

    def say(self, text):
        self.said.append(text)
        if self.ok:
            self.last_start_time = __import__("time").monotonic()
        return self.ok

    def stop(self):
        self.stopped += 1


class ScriptedTranscriber:
    """按脚本返回识别结果；脚本用完就返回空串。"""

    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = 0

    def transcribe(self, samples):
        self.calls += 1
        if not self.texts:
            return ""
        return self.texts.pop(0)


class ScriptedResponder:
    def __init__(self, replies, raise_at=None):
        self.replies = list(replies)
        self.calls = 0
        self.raise_at = raise_at
        self.seen = []

    def __call__(self, text, last_object_id):
        self.calls += 1
        self.seen.append((text, last_object_id))
        if self.raise_at is not None and self.calls == self.raise_at:
            raise RuntimeError("问答模块没有就绪（模拟故障）")
        if not self.replies:
            return ("我没有这个物品的记录。", last_object_id, "")
        reply = self.replies.pop(0)
        if isinstance(reply, tuple):
            return reply
        return (reply, last_object_id, "")


def demo_session(prompts, allow_unapproved_prompts=False):
    """一套全假的会话，专给 --trace 与单测：不连库、不加载模型、不开麦。"""
    gate = voice_gate.PushToTalk(sample_rate=16000, min_speech_s=0.30)
    transcriber = ScriptedTranscriber(["钥匙在哪", ""])
    responder = ScriptedResponder(
        [
            ("摄像头看到钥匙在玄关柜。", "keys", ""),
            ("这件东西现在尚未分开记，我把已经记下的都留着，先不挑其中一件。", "keys", ""),
        ]
    )
    speaker = TraceSpeaker()
    session = voice_session.VoiceSession(
        gate=gate,
        transcriber=transcriber,
        responder=responder,
        speaker=speaker,
        prompts=prompts,
        allow_unapproved_prompts=allow_unapproved_prompts,
    )
    return session, transcriber, responder, speaker


def run_trace(config=None, *, stream=None):
    """不用显示、不用设备的一条自测轨迹；返回退出码。"""
    import numpy as np

    out = stream or sys.stdout
    config = config if config is not None else vconfig.load_config()
    prompts = vconfig.load_prompts(config)
    session, _, _, speaker = demo_session(prompts)

    def line(text):
        out.write(text + "\n")

    block = np.full(16000, 0.05, dtype=np.float32)

    line("=== 假设备轨迹（不加载模型、不连库、不开麦；仿真，不是验收） ===")
    line("[1] 窗口外的声音：没有按下就送音频")
    for _ in range(3):
        session.push_audio(block)
    line(f"    状态={session.state} 丢掉块数={session.stats['outside_blocks']}")

    line("[2] 一按一松：只提交一次，正常朗读")
    session.on_press("trace")
    for _ in range(2):
        session.push_audio(block)
    trace = session.on_release("trace")
    line(f"    状态={session.state} request_id={trace.request_id} 结果={trace.result}")
    line(f"    识别={trace.heard!r} 回答={trace.reply!r}")
    line(f"    要念={trace.spoken!r} 念出次数={len(speaker.said)}")

    line("[3] 空识别：不提交问答、不说成成功")
    before = session.stats["submitted"]
    session.on_press("trace")
    session.push_audio(block)
    trace = session.on_release("trace")
    line(f"    状态={session.state} 结果={trace.result} 送识别次数增量={session.stats['submitted'] - before}")
    line(f"    候选句={trace.prompt_key}（已念={trace.prompt_spoken}；Q-I-05 未定，默认不念）")

    line("[4] 取消：半句丢弃，不提交")
    before = session.stats["submitted"]
    session.on_press("trace")
    session.push_audio(block)
    session.on_cancel("trace")
    trace = session.on_release("trace")
    line(
        f"    状态={session.state} 松开返回={trace} 送识别次数增量={session.stats['submitted'] - before}"
    )

    line("[5] 设备断开：丢弃不完整采样")
    session.on_press("trace")
    session.push_audio(block)
    session.on_device_lost()
    trace = session.on_release("trace")
    line(f"    状态={session.state} 松开返回={trace}")

    line(f"=== 轨迹结束：{len(session.traces)} 轮，念出 {len(speaker.said)} 句 ===")
    return 0


def gui_available():
    """试着建一个 Tk 根窗口；失败返回中文原因。"""
    try:
        import tkinter as tk
    except Exception as exc:
        return False, f"没有可用的 tkinter：{type(exc).__name__}: {exc}"
    try:
        root = tk.Tk()
    except Exception as exc:
        return False, f"打不开窗口（可能没有图形界面）：{type(exc).__name__}: {exc}"
    try:
        root.destroy()
    except Exception:
        pass
    return True, ""


def run_gui(config=None, *, allow_unapproved_prompts=False, save_wav=None, tag="voice-console"):
    import tkinter as tk
    from tkinter import messagebox

    from voice import audio_io
    from voice import voice as voice_entry

    config = config if config is not None else vconfig.load_config()
    prompts = vconfig.load_prompts(config)
    session = voice_entry.build_runtime(
        config,
        tag=tag,
        allow_unapproved_prompts=allow_unapproved_prompts,
        on_log=lambda text: None,
    )

    root = tk.Tk()
    root.title("节点 I 语音入口（开发控制台）")
    root.geometry("560x460")
    root.attributes("-topmost", True)

    status = tk.Label(root, text="状态：idle", font=("Microsoft YaHei", 14))
    status.pack(pady=6)
    heard = tk.Label(root, text="识别：", wraplength=520, justify="left")
    heard.pack()
    reply = tk.Label(root, text="回答：", wraplength=520, justify="left")
    reply.pack()
    spoken = tk.Label(root, text="要念：", wraplength=520, justify="left")
    spoken.pack()
    timing = tk.Label(root, text="耗时：", wraplength=520, justify="left")
    timing.pack()
    prompt_line = tk.Label(root, text="候选句：", wraplength=520, justify="left", fg="#8a4b00")
    prompt_line.pack(pady=4)

    button = tk.Button(root, text=BUTTON_TEXT, font=("Microsoft YaHei", 20), height=4, width=24)
    button.pack(pady=12)
    hint = tk.Label(root, text="Q-I-02 未定：这里只是开发级输入，不代表老人按钮已通过", fg="#666666")
    hint.pack()

    microphone = {"input": None}

    def refresh():
        snapshot = session.snapshot()
        status.config(text=f"状态：{snapshot['state']}（第 {snapshot['request_id']} 轮）")
        heard.config(text=f"识别：{snapshot['last_heard']}")
        reply.config(text=f"回答：{snapshot['last_reply']}")
        spoken.config(text=f"要念：{snapshot['last_spoken']}")
        key = snapshot.get("last_prompt_key")
        entry = (prompts or {}).get(key) if key else None
        prompt_line.config(
            text=f"候选句：{entry.get('text') if entry else ''}（未批准，不念）" if entry else "候选句："
        )
        trace = session.last_trace
        if trace and trace.timings:
            pieces = []
            if "held_s" in trace.timings:
                pieces.append(f"按住 {trace.timings['held_s']:.3f}s")
            if "asr_done_at" in trace.timings and "release_at" in trace.timings:
                pieces.append(f"识别 {trace.timings['asr_done_at'] - trace.timings['release_at']:.3f}s")
            if "ask_done_at" in trace.timings and "asr_done_at" in trace.timings:
                pieces.append(f"问答 {trace.timings['ask_done_at'] - trace.timings['asr_done_at']:.3f}s")
            if "to_first_sound_s" in trace.timings:
                pieces.append(f"松手到出声 {trace.timings['to_first_sound_s']:.3f}s")
            pieces.append(f"结果 {trace.result}")
            timing.config(text="耗时：" + "，".join(pieces))
        root.update_idletasks()

    def close_microphone():
        if microphone["input"] is not None:
            microphone["input"].close()
            microphone["input"] = None

    def open_microphone():
        if microphone["input"] is not None:
            return
        try:
            microphone["input"] = audio_io.AudioInput(
                samplerate=int(config.get("sample_rate", 16000)),
                device=config.get("input_device"),
                on_block=session.push_audio,
                wav_path=save_wav,
            ).open()
        except Exception as exc:
            microphone["input"] = None
            messagebox.showerror("打不开麦克风", f"{exc}\n\n检查一下麦克风是不是被别的程序占着。")
            session.on_device_lost("console")

    def on_event(event):
        if event.kind == "press":
            session.on_press(event.source)
            open_microphone()
        elif event.kind == "release":
            close_microphone()
            session.on_release(event.source)
        elif event.kind == "cancel":
            close_microphone()
            session.on_cancel(event.source)
        elif event.kind == "device_lost":
            close_microphone()
            session.on_device_lost(event.source)
        refresh()

    from voice import input_adapter

    keyboard = input_adapter.KeyboardAdapter(root, on_event, key="space").bind()
    mouse = input_adapter.KeyboardAdapter(button, on_event, key="space", source="mouse").bind_mouse()

    def on_close():
        close_microphone()
        try:
            session.speaker.stop()
        except Exception:
            pass
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.focus_force()
    refresh()
    root.mainloop()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="节点 I 桌面控制台（开发级）")
    parser.add_argument("--trace", action="store_true", help="不用显示、不用设备，跑假会话轨迹")
    parser.add_argument("--check", action="store_true", help="只检查有没有图形界面/设备")
    parser.add_argument("--allow-unapproved-prompts", action="store_true", help="开发自测：允许朗读未批准候选句")
    parser.add_argument("--save-wav", help="调试用：把麦克风原始波形写到这个路径（必须已隔离）")
    args = parser.parse_args(argv)

    config = vconfig.load_config()
    if args.trace:
        return run_trace(config)

    if args.check or args.save_wav:
        if args.save_wav:
            import isolation

            isolation.assert_isolated(args.save_wav)
        ok, reason = gui_available()
        print(f"图形界面：{'可用' if ok else '不可用'}" + (f"（{reason}）" if reason else ""))
        from voice import audio_io

        devices = audio_io.list_devices()
        print(f"输入设备 {len(devices['input'])} 个，输出设备 {len(devices['output'])} 个")
        if devices["error"]:
            print(f"设备枚举有问题：{devices['error']}")
        if not ok:
            print("用不了图形界面时可以跑：python -m voice.console --trace（不接设备），")
            print("或 python -m voice.voice --text \"钥匙在哪\"（不开麦）。")
            return 2
        return 0

    ok, reason = gui_available()
    if not ok:
        print(f"打不开控制台：{reason}", file=sys.stderr)
        print("没有图形界面时，请用 python -m voice.console --trace 做不接设备的自测，", file=sys.stderr)
        print("或 python -m voice.voice --text \"钥匙在哪\" 单独看问答与要念的句子。", file=sys.stderr)
        return 2
    return run_gui(config, allow_unapproved_prompts=args.allow_unapproved_prompts, save_wav=args.save_wav)


if __name__ == "__main__":
    raise SystemExit(main())