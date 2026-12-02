"""薄入口：松手 → 识别 → ask_once → 合成播放（项目说明书.md:924）。

这一层只做接线，判断都在 voice_session 里：
- 真实组件（Transcriber / Synthesizer / ask_once）在这里组装；
- 会话库只从 isolation.prepare_run() 拿，越界写真实库直接拒绝；
- 语音层对记忆库只读：不写事件、不写口述列、不写召回日志
  （项目说明书.md:904 的“找物品只读”）。旧 voice.py 调 log_recall，
  以及在没有扬声器时把回答写 data/reply.wav 的做法都不搬过来。

`python -m voice.voice --text "钥匙在哪"` 可以不开麦走一遍问答，
方便看“会念出来的那句话”是什么。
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

if __package__ in (None, ""):  # 支持 python voice/voice.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import isolation
import memory
from voice import config as vconfig
from voice import voice_gate
from voice import voice_session


def connect_isolated(tag="voice", db=None, evidence=None):
    """只在隔离库里开会话库：返回 (conn, db_path, evidence_dir)。"""
    db_path, evidence_dir = isolation.prepare_run(tag, db=db, evidence=evidence)
    isolation.assert_isolated(db_path)
    return memory.connect(db_path), Path(db_path), Path(evidence_dir)


def load_vocab(path=None):
    from voice import hotwords as hotwords_module

    return hotwords_module.load_vocab(path)


def make_responder(conn, vocab):
    """把 ask_once 包成 session 认识的两参函数。只读库。"""

    def respond(text, last_object_id):
        from ask import ask_once

        return ask_once(conn, vocab, text, last_object_id)

    return respond


def build_runtime(
    config=None,
    *,
    db=None,
    evidence=None,
    tag="voice",
    allow_unapproved_prompts=False,
    responder=None,
    transcriber=None,
    speaker=None,
    on_log=None,
    clock=None,
):
    """组装一套可用的会话。传进来的假对象优先（自测用）。"""
    config = config if config is not None else vconfig.load_config()
    conn = db_path = evidence_dir = None
    if responder is None:
        conn, db_path, evidence_dir = connect_isolated(tag, db=db, evidence=evidence)
        responder = make_responder(conn, load_vocab())

    gate = voice_gate.PushToTalk(
        sample_rate=int(config.get("sample_rate", 16000)),
        min_speech_s=float(config.get("min_speech_s", 0.30)),
        max_speech_s=float(config.get("max_speech_s", 20.0)),
        energy_floor=float(config.get("energy_floor", 0.005)),
        clock=clock,
    )
    if transcriber is None:
        from voice import asr

        transcriber = asr.Transcriber(config)
    if speaker is None:
        from voice import tts

        speaker = tts.Synthesizer(config)

    session = voice_session.VoiceSession(
        gate=gate,
        transcriber=transcriber,
        responder=responder,
        speaker=speaker,
        prompts=vconfig.load_prompts(config),
        clock=clock,
        allow_unapproved_prompts=allow_unapproved_prompts,
        on_log=on_log,
    )
    session.conn = conn
    session.db_path = db_path
    session.evidence_dir = evidence_dir
    return session


def seed_demo_events(conn, ts="2026-11-29T10:00:00"):
    """在隔离库里写两条演示事件，便于 --text 试问答。只用于隔离库。"""
    memory.apply_event(conn, ts, "keys", "entry.cabinet.top", "placed", 0.92, "cam_entry", "")
    memory.apply_event(conn, ts, "glasses_case", "living.coffee.top", "placed", 0.90, "cam_living", "")
    return conn


def answer_text(session, text, synthesizer=None):
    """不开麦的一轮：按下 → 推入音频 → 松开，走同一条状态机。

    给了 synthesizer 就用它把这句话合成出来当“说话人”：这样识别、问答、
    朗读都是真的，只差麦克风与喇叭。说话的是合成器不是人，所以这仍然只是
    开发自测（项目说明书.md:946 的真人 20 轮另做）。
    """
    import numpy as np

    from voice import audio_io

    rate = session.gate.sample_rate
    if synthesizer is not None:
        samples, out_rate = synthesizer.synthesize(text)
        samples = audio_io.resample(samples, out_rate, rate)
    else:
        # 没有合成器时只推一段静音：状态机应当按“空识别”处理，不编造文本。
        samples = np.zeros(int(rate * 0.5), dtype=np.float32)

    session.on_press("text")
    step = int(rate * 0.5)
    for offset in range(0, len(samples), step):
        session.push_audio(samples[offset : offset + step])
    return session.on_release("text")


def main(argv=None):
    parser = argparse.ArgumentParser(description="节点 I 语音入口（开发级）")
    parser.add_argument("--text", help="不开麦：用合成音代替这句话走一遍真识别+问答")
    parser.add_argument("--db", help="隔离库路径（默认用 isolation.prepare_run 新建）")
    parser.add_argument("--evidence", help="隔离证据目录（默认跟库一起新建）")
    parser.add_argument("--tag", default="voice", help="隔离目录前缀")
    parser.add_argument("--seed", action="store_true", help="写两条演示事件到隔离库再问")
    parser.add_argument("--speak", action="store_true", help="真的合成并播放（否则只打印要念的句子）")
    parser.add_argument("--allow-unapproved-prompts", action="store_true", help="开发自测：允许朗读未批准候选句")
    parser.add_argument("--list-devices", action="store_true", help="列出输入/输出设备")
    args = parser.parse_args(argv)

    if args.list_devices:
        from voice import audio_io

        devices = audio_io.list_devices()
        print(f"输入设备：{len(devices['input'])} 个")
        for row in devices["input"]:
            print(f"  [{row['index']}] {row['name']}（{row['channels']} 通道，默认 {row['default_rate']}）")
        print(f"输出设备：{len(devices['output'])} 个")
        for row in devices["output"]:
            print(f"  [{row['index']}] {row['name']}")
        if devices["error"]:
            print(f"设备枚举有问题：{devices['error']}")
        return 0

    session = build_runtime(
        db=args.db,
        evidence=args.evidence,
        tag=args.tag,
        allow_unapproved_prompts=args.allow_unapproved_prompts,
        on_log=print,
    )
    print(f"隔离库：{session.db_path}")
    print(f"隔离证据目录：{session.evidence_dir}")
    if args.seed:
        seed_demo_events(session.conn)
        print("已写入两条演示事件（只在隔离库）")

    if args.text:
        if not args.speak:
            session.speaker = _DrySpeaker()
        from voice import tts as tts_module

        synthesizer = tts_module.Synthesizer(vconfig.load_config())
        print("（这一轮用合成音代替说话人：识别与问答是真的，没有经过麦克风）")
        trace = answer_text(session, args.text, synthesizer)
        print("---- 本轮 ----")
        print(f"辨识原文：{trace.heard!r}")
        print(f"回答原文：{trace.reply!r}")
        print(f"要念的句子：{trace.spoken!r}（{trace.speech_reason}）")
        print(f"结果：{trace.result}")
        print(f"上一件物品：{session.last_object_id}")
        if trace.prompt_key:
            print(f"候选句：{trace.prompt_key} -> {trace.prompt_text}（已念={trace.prompt_spoken}）")
        return 0
    parser.print_help()
    return 0


class _DrySpeaker:
    """不发声的朗读器：只记录要念什么，用于 --text 试跑。"""

    def __init__(self):
        self.said = []
        self.last_start_time = None

    def say(self, text):
        self.said.append(text)
        return True

    def stop(self):
        return None


if __name__ == "__main__":
    raise SystemExit(main())