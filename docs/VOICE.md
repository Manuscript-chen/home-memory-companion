# 语音入口（计划书节点 I）——落位、用法与边界

- 版本：v2.1（2026-11-29，Asia/Shanghai）。
- 依据：`项目说明书.md` 节点 I（874–1024 行）、第 12 章语音验收、Q-I-02/03/05（2281–2315 行）；`实施规格-v2.md` 的语音部分。
- 一句话：本轮把节点 I 的**软件骨架**落到 `参考实现/voice/` 包——按住开窗、松开提交一次、识别→`ask_once`→过滤→朗读，6 态状态机 + `request_id` 三处核对 + 播放中打断。**没有**真人验收、出声时限、电视混响、USB 按钮，也没有 A3–A5；`preflight` 退出 0（14 项 pass + 1 项 pending：USB/脚踏按钮未接，Q-I-02 未定），`human`/`tv` 记 `not_run`（退出 3）。

## 1. 文件落位

全部在 `参考实现/voice/` 下；命令都在 `参考实现/` 下执行。

| 路径 | 职责 | 会不会碰真实库/证据 |
| --- | --- | --- |
| `voice/__init__.py` | 只导出惰性子模块（PEP 562），`import voice` 不加载模型、不开麦、不连库 | 不碰 |
| `voice/voice.py` | 薄入口：组装运行时、进程级参数、`--text` 试跑、`--list-devices` | 只打开隔离库（只读） |
| `voice/voice_gate.py` | `PushToTalk` 采样窗口：按下清空开窗、按住收采样、松开出 `Clip`；`min_speech_s=0.30`、`max_speech_s=20.0`、能量门限 `0.005` | 不碰 |
| `voice/input_adapter.py` | 开发级输入适配：空格按下/松开、Esc 取消、鼠标左键按下/松开、`FakeAdapter`；抑制系统自动重复 | 不碰 |
| `voice/asr.py` | sherpa-onnx 识别：默认 paraformer（`asr.dir`），备选 transducer（`asr.transducer_dir`）；`ensure_ready()` 先按词表重生成热词 | 不碰 |
| `voice/tts.py` | melo VITS 合成与播放；`last_start_time` 记录喇叭真正出声的时刻 | 不碰 |
| `voice/voice_session.py` | 6 态状态机、`request_id` 三处核对、`safe_for_speech()` 过滤、打断 | 不碰（库操作全在 `ask_once`） |
| `voice/hotwords.py` | 由 `config/vocab.yaml` 的 objects + slots 叫法去重排序生成 `config/hotwords.txt` | 写 `config/hotwords.txt` |
| `voice/config.py` | 读 `config/voice.yaml` 与 `voice/prompts.yaml`（`prompts_file` 指定） | 只读 |
| `voice/prompts.yaml` | 6 句候选提示（没听清/没声音/太长/故障/未就绪/取消），**全部 `approved: false`**（Q-I-05 未定） | 不碰 |
| `voice/console.py` | 开发控制台：tkinter 大按钮 + 空格 + Esc；`--trace` 假轨迹；`--check` 设备检查 | 不碰 |
| `voice/acceptance.py` | `preflight` / `fake` / `session` / `loopback` 四个可跑子命令；`human`/`tv` 记 `not_run`（退出 3），`compare` 未执行 | 只用隔离库与隔离证据目录 |
| `voice/test_voice.py` | 38 条标准库 `unittest`：假识别、假问答、假朗读、假时钟 | 不碰 |
| `voice/audio_io.py` | `rms`、`resample`、`list_devices`、输入/输出可用性、`AudioInput`/`AudioOutput` | 不碰 |
| `config/voice.yaml` | 采样率、模型目录、热词开关、线程数、`prompts_file` | 只读 |

另有一个 v1 遗留文件 `参考实现/voice_gate.py`（根目录，656 B，旧的扁平 `PushToTalk`）。它**不是**包内那份，入口脚本不引用它；`docs/XIAOZHI-BORROW.md` §1 引用的就是这份旧文件的行号。包内实现才参与本轮运行。

## 2. 一轮语音的生命周期

1. **按下**（空格 / 鼠标左键）：`on_press` 自增 `request_id`，状态 `idle → listening`，`gate.press()` 开采样窗；重复按下只记 `repeat_presses`，不重开窗。
2. **松开**：`gate.release()` 返回 `Clip`，`reason` 是 `ok` / `empty` / `too_short` / `too_long` / `silent` / `dropped` 之一。只有 `ok` 继续；其余按 `DROP_PROMPTS` 念“没听清/没声音/太长”的候选句（未批准时只记 trace）。
3. **识别**（`listening → recognizing`）：`Transcriber.transcribe()`；空音频返回 `""`，按 `empty_asr` 处理。
4. **核对** `request_id`：识别回来时第一次 `_is_current()`。
5. **问答**（`recognizing → answering`）：`ask_once(conn, vocab, text, last_object_id)`，只读隔离库；问句**不**改写成口述，也**不**写事件/状态/`recall_log`。
6. **核对**：问答回来时第二次 `_is_current()`。
7. **过滤**（`answering → speaking`）：`safe_for_speech(reply)` 决定“念什么”。
8. **核对**：开口前第三次 `_is_current()`，然后 `speaker.say(text)`。
9. **回 idle**：`last_object_id` 只在真正念出答案时回填。

提交点钉死在 `release`：按住期间不向问答提交任何文本，所以取消是“本轮作废”，不是“已经送出去再撤回”。

## 3. 状态机与 `request_id` 三处核对

状态共 6 个：`idle`、`listening`、`recognizing`、`answering`、`speaking`、`cancelled`。

| 迁移 | 触发 | 副作用 |
| --- | --- | --- |
| `idle → listening` | 按下 | `request_id += 1`，开采样窗 |
| `listening → recognizing` | 松开且 `Clip.reason == ok` | 提交识别 |
| `listening → idle` | 松开但段太短/太吵/空 | 按 `DROP_PROMPTS` 念候选句 |
| `recognizing → answering` | 识别文本非空且 `_is_current()` | 调 `ask_once` |
| `answering → speaking` | 回答非空且 `_is_current()` | 过滤后 `speaker.say` |
| `speaking → idle` | 播放结束 | `last_object_id` 回填 |
| 任意 → `cancelled` | Esc / `session.cancel()` | 本轮作废，不念 |
| 任意 → `idle` | 设备断开（只在 `listening` 生效） | 不提交 |

三处核对缺一处就等于没实现“旧答不得再播放”：过期结果记 `result="stale"`，既**不朗读**，也**不回填** `last_object_id`。

## 4. 打断（barge-in）

本机没有回声消除，所以**不做**“播放中自动开麦识别”，也不做唤醒词——窗口外的电视声不会自己开始一轮。规则是：`speaking`/`recognizing`/`answering` 期间再次按下，立刻 `_invalidate()` 让在途结果作废并 `speaker.stop()`，计 `stats["barged_in"]`，随后按新的一轮走。

## 5. 隔离：语音轮不写库

- `python -m voice.voice` 只走 `isolation.prepare_run(tag="voice")`，默认落在 `参考实现/data/acceptance/voice-<stamp>/`。
- 手给 `--db` / `--evidence` 时先过 `assert_isolated()`：只认 `data/acceptance/` 下或系统临时目录；指向 `data/memory.db`、`data/evidence/` 直接返回 2。
- 语音层对记忆库**只读**：不写 `events`、`object_states`、`recall_log`。`ask.py:180` 的 `log_recall` 只在 `ask.py` 自己的命令行入口调用，语音轮次不经过那一行。
- `voice.acceptance` 的 `--output` 同样要求隔离路径；`fake` 的明细写在隔离证据目录，不写 `data/evidence/`。

## 6. 怎么跑

命令都在 `参考实现/` 下执行，解释器 `.\.venv\Scripts\python.exe`（3.13.10）。

| 命令 | 作用 | 本轮实测 |
| --- | --- | --- |
| `.\.venv\Scripts\python.exe -m unittest discover -s voice -t .` | 纯测试，不加载模型、不开麦 | `Ran 38 tests`，OK，退出 0 |
| `.\.venv\Scripts\python.exe -m voice.console --trace` | 不接硬件的 5 段假轨迹：窗口外声音、一按一松、空识别、取消、设备断开 | 退出 0，末行 `=== 轨迹结束：2 轮，念出 1 句 ===` |
| `.\.venv\Scripts\python.exe -m voice.console --check` | 检查图形界面与输入/输出设备 | 可用返回 0；缺 tkinter/设备时中文提示并返回 2 |
| `.\.venv\Scripts\python.exe -m voice.acceptance preflight` | 预检查（P1–P15）：sherpa-onnx、识别/合成模型、热词、提示句批准状态、设备、CPU 与线程、模型能否真的加载、配置/词表哈希、USB/脚踏按钮 | 退出 0，结论 `pass_with_pending`：14 项 pass + 1 项 pending（P13 USB/脚踏 Q-I-02） |
| `.\.venv\Scripts\python.exe -m voice.acceptance fake` | 假识别 + 真 `ask_once`（隔离库）+ 假朗读，20 条用例 | 20/20 通过，退出 0；summary 写 `--output` 指定目录（默认隔离证据目录） |
| `.\.venv\Scripts\python.exe -m voice.acceptance session` | 会话状态机 14 条用例（`request_id` 过期、打断、取消、设备断开） | 14/14 通过，退出 0 |
| `.\.venv\Scripts\python.exe -m voice.acceptance loopback` | 真合成 → 真识别 → 真 `ask_once`，默认 3 问 | 仿真回路，不是识别准确率证据 |
| `.\.venv\Scripts\python.exe -m voice.acceptance human`（或 `tv`） | 真人 20 轮 / 电视混响 | `not_run`，退出 3——没有做，不得写成通过 |
| `.\.venv\Scripts\python.exe -m voice.acceptance compare` | 两种识别器对照 | Q-I-03 未定，未执行 `--execute`；记 `not_run`（5 条），退出 3 |
| `.\.venv\Scripts\python.exe -m voice.voice --text "钥匙在哪"` | 不开麦：合成音代替说话人，走同一状态机 | 退出 0；本机实测短句会被识别成别的字（“钥匙在哪”→“那要”），所以只看“会念什么” |
| `.\.venv\Scripts\python.exe -m voice.voice` | 打印帮助 | 退出 0 |
| `.\.venv\Scripts\python.exe -m voice.voice --list-devices` | 列输入/输出设备 | 退出 0 |
| `.\.venv\Scripts\python.exe voice\acceptance.py fake` | 文件方式跑同一套用例（`sys.path` 兜底） | 20/20 通过，退出 0 |

`voice.acceptance fake` 的首行和末行都写明这是仿真：`仿真：假识别、真 ask_once（隔离库）、假朗读；不是老人验收，也不是出声时限验收。`

本轮总验收用 `checks\accept_v2.py`（13 条命令 + 4 条隔离反向检查），结果写在 `参考实现/data/acceptance-logs/v2.1-20261129-214228/summary.json`；语音各子命令另有自己的 `voice/preflight/summary.json`、`voice/fake/summary.json`、`voice/session/summary.json`。

## 7. 念出来之前被改掉的东西（`safe_for_speech`）

| 输入特征 | 处理 | 原因 |
| --- | --- | --- |
| 含盘符/反斜杠/`/`、或 `.jpg` `.db` `.onnx` 这类扩展名 | 整段不念 | 不把路径念给老人 |
| 含 `unseparated` / `conflict` / `instance_id` / `object_id` / `分记编号` | 只念 `answer.UNSEPARATED_TEMP`（“这件东西现在尚未分开记……”） | Q-MEM-4 未定，临时句 |
| 含“请查看该时刻保存的照片”之类 | 去掉这些句子；去完为空则念“我不能确定。” | 老人没有屏幕 |
| 提示句未批准（`approved: false`） | 只写 trace（`prompt_spoken=False`），不朗读 | Q-I-05 未定 |

## 8. 未定与未做（不得写成已通过）

- **Q-I-02 按键形态**：预检查把"USB/脚踏按钮未接"记为 **pending**（P13），所以 `preflight` 退出 0、结论 `pass_with_pending`；开发期只用空格/鼠标，不写"老人按钮已通过"。
- **Q-I-03 默认识别器**：paraformer 与 zipformer 未裁定；默认 paraformer，配置里可切 transducer，但切换未验收；`compare --execute` 未运行。热词文件生成 ≠ 偏置生效。
- **Q-I-05 话术**：`voice/prompts.yaml` 6 句全 `approved: false`，只能算候选。
- **Q-V-01 / Q-V-02 / Q-V-04**：细位置提出程序（`demo/propose_fine_location.py`）是假提出器，默认不启用，不加载视觉语言模型。
- **未做**：真人 20 轮、出声时限 2.0 s、电视混响、USB 按钮、回声消除/唤醒词、云端语音（Q-PE-1）、A3–A5（单路真机、三路 24 h + 夜间、住宅试点）。
- `voice.acceptance` 的 `human`、`tv` 记 `not_run`（退出 3），`compare` 未执行（退出 3）——它们**不返回"通过"**，也不得被引用成通过。

## 9. 与计划书原文的差异

1. 计划书写 `voice/voice.py` 单文件，本轮落成 `voice/` 包（薄入口 `voice/voice.py` + 其余模块），扁平 `参考实现/voice.py` 已删除以免遮蔽。
2. 计划书的 `voice/acceptance_cases.json` 已保留为独立用例目录（preflight 15、fake 20、session 14、compare 5、human/tv 各 20 条）；`voice/acceptance.py` 从该文件读取用例并逐条记录状态，计划书的单文件 `voice/voice.py` 改成了包。
3. 计划书第 12 章的 `python voice/acceptance.py preflight|fake|human|compare` 中，`preflight`、`fake` 可跑（另有规格外的 `session`、`loopback`）；`human`/`tv` 记 `not_run`（退出 3），`compare` 未执行。
4. 上述差异只影响“跑法”，不改写计划书的验收结论；A3/A4 的真机与语音验收仍未开始。