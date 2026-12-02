# 节点 I：语音入口（`voice/` 包）

按住开窗、松开提交一次、识别 → `ask.ask_once` → 朗读前过滤 → 合成播放；6 态状态机 + `request_id` 三处核对 + 播放中打断（barge-in）。

| 文件 | 作用 |
| --- | --- |
| `__init__.py` | 惰性导出子模块（导入不加载模型、不开麦、不连库） |
| `voice.py` | 薄入口：组装运行时、`--text` 试跑、`--list-devices` |
| `voice_gate.py` | `PushToTalk` 采样窗口（按下开窗、松开产出 `Clip`） |
| `voice_session.py` | 6 态状态机、`request_id` 核对、`safe_for_speech` 过滤与打断 |
| `input_adapter.py` | 开发级输入适配（空格/鼠标左键/Esc + `FakeAdapter`；Q-I-02 真机按钮未定） |
| `asr.py` / `tts.py` / `audio_io.py` | sherpa-onnx 2.0.1 识别、melo 合成与设备枚举 |
| `hotwords.py` / `config.py` / `prompts.yaml` | 词表生成热词、配置解析与 6 句未批准候选话术（Q-I-05 未定） |
| `console.py` | 开发期桌面控制台与 `--trace` 假轨迹 |
| `acceptance.py` / `acceptance_cases.json` | `preflight`/`fake`/`session` 离线验证（`human`/`tv`/`compare` 记未执行） |
| `test_voice.py` | 38 条纯测试（假识别/假问答/假朗读/假时钟） |

模型目录见 `config/voice.yaml` 与 `docs/weights.md`。详细边界见 `docs/VOICE.md`。
