# 小智 Flutter 客户端借鉴分析（T8）

- 参考对象：`工具\reference\xiaozhi-client-flutter`，HEAD `4ca5088a52c007cb4519cb54b6178ccd3b8587b4`（浅克隆）。
- 本文只做**静态阅读**：本机没有 Flutter/Dart 工具链，**没有**运行 `flutter pub get`、`flutter analyze`、`flutter build`、`flutter run`，也**没有**任何真机或 Windows 桌面构建。下文所有“原做法”都来自源码阅读，行号对应上述 HEAD。
- 本文唯一产物是 `docs/XIAOZHI-BORROW.md`，不改代码。本文给出的 T9 蓝图是**建议落地形态**，不是已实现事实；T10 的验收映射是**待建测试的对应关系**，不是已通过记录。
- 结论先说：小智这套东西能借的是**交互语义、会话状态机、编号丢弃规则、错误恢复姿态**；不能借的是**Opus 分帧、云端 WS 协议、AEC、句子级 TTS 事件、多智能体/鉴权**。我们的链路是“本机按住松开 + sherpa-onnx 识别 + `ask.ask_once` + melo 整句合成”。

---

## 1. 逐条机制表

约定：`原实现位置` 均为相对 `工具\reference\xiaozhi-client-flutter\` 的路径；`本项目适配` 指 `参考实现/` 下与计划书节点 I（`项目说明书.md:874-1024`）对齐的行为。

| # | 机制 | 原实现位置（文件:行） | 原做法 | 本项目适配（Python 模块/行为） | 不采用或降级的理由 |
|---|---|---|---|---|---|
| 1 | 按住说话生命周期 | `lib/presentation/pages/chat/widgets/voice_record_button.dart:61-66`、`:156-173`、`:185-225` | `GestureDetector` 的 `onLongPressStart/End/MoveUpdate` 驱动；长按约 500 ms 才触发 start，start 里震动 20 ms→回调 `onRecordStart`→订阅音频流逐块回调 `onAudioSend`→`AudioUtil.startRecording()`；end 里先判断是否取消，回调后 `_stopRecording()` 取消订阅 | `参考实现/voice_gate.py:9-25`（`PushToTalk.press/push_audio/release`）管“按下清空开窗、按住收采样、松手取段”；T9 扩成 `press/push_audio/release/cancel/drop`。识别只在 `release` 之后发生一次 | **不采用长按手势**：长按有 500 ms 判定延迟，且计划书要求“真实按下/松开”这一对信号、老人决定按多久（`项目说明书.md:874-1024`）。我们只借“按下开窗、按住采集、松开一次性提交”的语义；开发期用空格，正式按键待 Q-I-02 |
| 2 | 上滑取消 | `voice_record_button.dart:176-182`；`lib/presentation/pages/chat/chat_page.dart:304-306` | 手指相对控件上移超过 100 px 置 `_isCancelling=true`（只改标志，**不停止录音**）；松手时调 `onRecordCancel`，`chat_page` 里只弹一句 Toast“已取消录音”，**没有发 `abort`，也没有丢弃已经边按边发出去的音频** | 本机没有触摸面，取消改由 Esc/再次按下/新一轮开始触发（话术按 Q-I-05，未裁定）；`voice_gate` 的 `cancel` 必须让本轮采样与本轮结果一起作废，且不向 `ask_once` 提交 | **不采用上滑手势**；但借用其“取消=本轮作废”的意图。原实现的取消是**假取消**（音频已上行、服务端仍会答），这正是计划书 `项目说明书.md:890` 要防的“旧答不得再播放、不得改状态”，必须反向实现 |
| 3 | 持续监听 + AEC | `voice_record_button.dart:253-333`（`:290` 传 `enableAEC: true`）；`lib/core/utils/audio_util.dart:207-290`；`:367-409` | 按钮切换“持续监听”模式，录音时开系统回声消除/降噪/自动增益（`RecordConfig` 的 `echoCancel/noiseSuppress/autoGain`）；桌面平台 `checkAudioCapabilities` 一律返回 `aecSupported=false` | **不做**。节点 I 只允许“按下开窗、松开提交一次”，窗口外的电视声不得自动开始一轮（`项目说明书.md:888`） | **不采用**：没有 AEC（本机 `sounddevice` 无回声消除），也没有唤醒词；持续监听会把电视声当输入，直接违反 `项目说明书.md:888`。AEC 属“未测、未做”，不得写成能力 |
| 4 | 会话状态 / 通话模式切换 | `lib/core/network/xiaozhi_service.dart:89-107`、`:110-129` | `switchToVoiceCallMode()`：停播→`initRecorder`→`initPlayer`→置 `_isVoiceCallActive=true`；`switchToChatMode()`：`stopListeningCall`→`stopPlaying`→置 false。模式标志决定 `hello`/`start` 之后是否自动开录（`:596-610`） | `参考实现/voice/session.py` 的 6 态机：`idle/listening/recognizing/answering/speaking/cancelled`（见 §3.2）。没有“通话/聊天”两种模式，只有“本轮在哪个阶段” | **部分采用**：借“模式切换必须先停播、必须清订阅”的顺序纪律；**不采用**“通话模式自动开录”——自动开录等于免按键，计划书表 14 把免按键唤醒列为备选且未裁定（`项目说明书.md:952-968`） |
| 5 | abort / 打断 | `xiaozhi_service.dart:492-511`（上滑取消发 `{session_id,type:abort}`，无 `reason`）；`:778-799`（`sendAbortMessage` 发 `reason:'wake_word_detected'`，若在“说话”则 `stopListeningCall`→等 500 ms→`startListeningCall` 立刻重听） | 打断=发 abort + 停采 + 500 ms 后自动重开一轮 | 用 `request_id`（轮编号）作废在途结果：`session.epoch += 1`，旧轮结果在识别返回、`ask_once` 返回、播放前三处核对编号（§3.3）。播放中“按下”触发 `sd.stop()` 并开新轮（§3.5） | **不采用**其 `reason` 语义与“500 ms 后自动重听”：我们没有唤醒词，自动重听等于免按键；且 500 ms 硬等是拍脑袋常数，判据应是“按下”这一真实事件 |
| 6 | TTS start/stop 事件 | `xiaozhi_service.dart:612-623`（只处理 `state=='sentence_start'` 且有 text）；`chat_page.dart:595-658`（只认 `sentence_start` 与 `end`，靠 `end` 把 `_isAiPlaying=false`） | 服务端流式下发句子；客户端按句子追加气泡；**协议文档写 `stop`，客户端认 `end`**，两边不一致；`tts start` 无人处理 | 本机是**整句合成**（`参考实现/voice.py:107-132` 建 melo VITS，`:135-148` `speak()`），没有句子级流式事件；出声计时以“喇叭真正出声”为准（`项目说明书.md:918`） | **不采用**句子级事件：`项目说明书.md:918` 明确“调用播放接口的返回时间、写 wav 的时间都不算出声”，句子流式在这里既不适用也无从核对。另外这条实现缺陷本身可作反例：**不要依赖对端未定义的事件名** |
| 7 | WS hello 与 session_id | `lib/core/network/xiaozhi_websocket_manager.dart:157-159`（连上 200 ms 后发 hello）、`:189-204`（hello 体：`version:1`、`features.mcp`、`transport:websocket`、`audio_params{opus,16000,1,60}`）；`xiaozhi_service.dart:46`、`:589-592`（**任何**带 `session_id` 的消息都直接覆盖，不校验是否同一会话） | 会话身份由服务端在 hello 里下发，客户端只引用；客户端从不在本地生成会话号 | 本机没有服务端。用 `isolation.prepare_run()` 生成的一轮目录名（`<tag>-<YYYYmmdd-HHMMSS>`）当 `run_id`，`request_id` 在 `run_id` 内单调递增（`参考实现/isolation.py:78-105`） | **借纪律、不借协议**：借“会话身份由外部给、客户端不自己造”；不借 hello/Opus/10 s 超时。并**明确反向要求**：不得像 `:589-592` 那样无条件覆盖会话号 |
| 8 | 3 秒重连与退避 | `xiaozhi_websocket_manager.dart:27`（`RECONNECT_DELAY = 3000`）、`:270-289` | 断线后 `Timer(3000)` 重连**一次**；无指数退避、无次数上限、无抖动；`_isReconnecting` 只在 timer 回调里复位 | **不采用**（本机链路无网络段）。若日后接云端语音（Q-PE-1 未定），必须先补：指数退避+上限+抖动，并区分“握手未完成”与“已连上” | **不采用**：3 秒常量、只重连一次、`isConnected` 只看 channel 非空（`:300-302`，不代表握手成功）这三处都是缺陷；把缺陷抄进无网络的本机链路只会增加状态 |
| 9 | device-id / client-id / Authorization 头 | `xiaozhi_websocket_manager.dart:100-113`（`device-id`/`client-id` 同为 deviceId、`protocol-version: '1'`、`Authorization: Bearer <token>`，**token 缺省时硬编码 `'Bearer test-token'`**）；`:116`；`:119-140`（`IOWebSocketChannel.connect` 抛错后回退普通连接，再在 100 ms 后用**文本帧**补发 `Authorization` 与 `Device-ID`） | 用 MAC 当设备号、UUID 当客户端号；token 可空则用测试 token；头传不进去就退化到消息体里补 | **不采用**。本机无鉴权、无设备注册、无 OTA（`chat_page.dart:406-469` 的 OTA 取地址同样不采用），`config/voice.yaml` 只有模型路径与采样参数（`参考实现/config/voice.yaml:1-14`） | **不采用**：硬编码 `test-token` 与“文本帧补头”都是协议外私货，服务器未必认；照搬到本机只会让人误以为有鉴权。安全侧本机明确“未登录记不适用”（`项目说明书.md:892`） |
| 10 | 音频分帧与采样率 | `lib/app/config/app_config.dart:34-36`（`sampleRate=16000`、`channels=1`、`frameDuration=60`，**可变 static**）；`audio_util.dart:33-41`（Opus 编码器，`Application.voip`）、`:317-357`（`samplesPerFrame=(16000*60)/1000=960`；不足补静音，**超出只编首帧、`sublist(0,960)` 丢掉余量**） | 16 kHz 单声道，60 ms 一帧=960 样本，Opus 编码后二进制上行；长块丢余量 | 本机 16 kHz 单声道浮点，**不分帧、不编码**：`参考实现/voice.py:193` 用 `sounddevice.InputStream(blocksize=1024)` 整块进 `chunks`，`:211` `np.concatenate` 后整段送识别；`:93-104` 用 `resample_poly` 处理合成器 44.1 kHz | **不采用 Opus 与 60 ms 帧**：没有 Opus 依赖也不需要降码率。**但“丢余量”这条要作为反例收进单测**：我们的窗口必须“按下期间一个采样都不丢”，`sublist(0,960)` 式的截断在我们的 gate 里就是失败 |
| 11 | 振幅波形 | `audio_util.dart:252-259`（`onAmplitudeChanged(100ms)`，`((amp.current + 50) / 50).clamp(0,1)`）；`lib/presentation/pages/chat/widgets/voice_wave_visualizer.dart:96-107`（5 根条，`0.15+amp*0.7+rand*0.15*amp+offset*amp`，`.clamp(0.1,1.0)`） | 录音期每 100 ms 取一次 dBFS，归一化后推广播流，UI 画 5 根随机抖动的条；取消态变红 | **降级为控制台单行诊断**（可选）：按压期间打印峰值 dBFS 与已采样本数，**只在内存**，不落盘、不上传（对齐 `项目说明书.md:918` 末句“参考波形只留在内存中”） | **不采用 UI 波形**：本机没有图形界面，且波形与位置回答无关。保留“振幅只用于本地诊断、绝不保存”的纪律 |
| 12 | 错误提示与状态恢复 | `chat_page.dart:114-179`（红/橙/绿连接状态条 + “重连”按钮）、`:182-194`（`_reconnect` 防重入后 cleanup+initialize）、`:393-399`/`voice_record_button.dart:335-344`（SnackBar 2 s）；`xiaozhi_service.dart:722-726`（`sessionId` 为空**直接 return**：不排队、不报错、不提示） | 连接态可视化 + 手动重连 + 轻提示；个别失败路径静默 | `voice/voice.py` 的失败必须**显式**：退出码非零或 stderr 一行原因（库打不开/模型未就绪/设备断开），且**不得**把故障读成“我没有记录”（`项目说明书.md:904`）。失败与取消轮次不写物品状态（`项目说明书.md:926`） | **借姿态、不借文案**：借“显式状态 + 可重试动作 + 防重入”；**不采用** SnackBar/Toast 文案（话术属 Q-I-05，未批准不得作正式用语）；`:722-726` 的静默 return 是反面教材，验收里要变成“必须非零退出” |
| 13 | 配置存储 | `app_config.dart:5-37`（纯编译期常量：baseUrl、超时 30 s、SharedPreferences key、pageSize、图片/音频上限）；`lib/core/storage/storage_service.dart:16-18`（SharedPreferences + Hive box `app_storage`）、`:22-77`（扁平 get/set，无加密、无版本、无 schema）；`lib/data/providers/local/agent_local_storage.dart:13-27`（agent 列表整体 JSON 存一个 key） | 常量硬编码在 Dart 里；用户配置进 SharedPreferences；复杂对象进 Hive；列表用“整串 JSON 覆盖写” | 配置用 YAML：`参考实现/config/voice.yaml`（`asr_type/asr_dir/asr_transducer_dir/asr_quant/tts_dir/hotwords_score/sample_rate/num_threads`），模型与热词路径都从这里读（`参考实现/voice.py:22-32`）。运行期状态（`request_id`、`chunks`、`last_object`）一律只在内存/库，不进配置 | **不采用** SharedPreferences/Hive：多一套运行时与迁移面。**不采用** `app_config.dart:34-36` 那种“可变 static 采样率”：进程内可被任意改写且无来源。借“配置与状态分离、列表整体覆盖写”这一层，但我们的列表（叫法/热词）由 `vocab.yaml` 生成，不另存副本（`参考实现/hotwords.py:18-23`） |
| 14 | 多智能体切换 | `lib/presentation/pages/conversation/conversation_page.dart:128-132`（点卡片 `push('/chat?agentId=..&agentName=..')`）；`lib/app/routes/app_pages.dart:26-31`（从 query 取 `agentId`）；`chat_page.dart:360-383`（按 id 取 agent，取不到就 `go('/home')`）；`lib/data/models/agent_model.dart:9-20`（`id/name/url/token/otaUrl/avatar/description/isActive`） | 每个 agent 一条 URL+token；切换=退回列表→点另一个→**新建** ChatPage→新建 WS 连接；没有“通话中切换”，旧连接靠 `dispose` 清理（`xiaozhi_service.dart:708-713`） | **不采用多智能体**：本机只有一个问答入口 `ask.ask_once`（`参考实现/ask.py:76-139`）。但把“切换即重建、旧会话结果不得写入新会话”映射成 `run_id`/`request_id` 递增：新 `prepare_run` = 新 `run_id`，旧 `run_id` 的在途结果一律丢弃 | **不采用**：多入口会让老人分不清对谁说；计划书表 14 明确**不采用**“把家庭里的另一套语音助手当作问答入口”（`项目说明书.md:966`） |
| 15 | 文本输入伪装成语音 | `xiaozhi_websocket_manager.dart:231-251` | 文本消息发 `{type:listen,state:detect,text,source:text}`，让服务端把它当一次“唤醒检测”处理 | 本机若保留文本调试入口，必须**显式标注**为“开发用文本轮”，与语音轮分开计数，不得冒充语音轮 | **不采用**“文本伪装成语音事件”：计划书要求每轮有请求编号、语音不得把问句自行改写成口述（`项目说明书.md:890`、`:926` 末段）；伪装会让两条通道的成绩混在一起 |

补充两条只读结论（不进上表，但影响取舍）：

- `xiaozhi_service.dart:802`：`bool get _isSpeaking => _audioStreamSubscription != null;`——“在说话”实际是“在录音”。**命名与语义错位**会让打断逻辑写错；我们的状态机里 `speaking` 只表示“正在出声”，`listening` 只表示“窗口开着”。
- `chat_page.dart:661-680`：AI 播放期间 `if (_isAiPlaying) return;` 直接**丢弃**麦克风数据，但**录音并未停止**（`_handleAudioSend` 只是不发）。这既挡不住回声（只是不上行），又会让人误以为有 AEC；我们不做这种“半吊子半双工”。

---

## 2. 本项目的本地化结论

1. **没有 Flutter/Dart 工具链**。仓库里只有源码与 `pubspec.yaml`；其多媒体依赖是 `record`、`opus_dart`、`opus_flutter`、`flutter_pcm_sound`、`audio_session`、`vibration`（`pubspec.yaml:72-78`）。这些在本机一个都不装、也不用。本文**没有**运行任何 Flutter 命令。
2. **没有云端 ASR/LLM/TTS**。小智的整条链路是“端上采集→Opus 上行→服务端 ASR/LLM/TTS→下行 Opus”，我们一条都不具备，也不允许（云端语音见 Q-PE-1，未裁定前默认关闭，`项目说明书.md:1545`）。
3. 我们实际拥有的是三件本机能力：
   - 识别：`参考实现/voice/asr.py:26` 的 `Transcriber`（`transcribe()` 在 `:115`；T9 前是扁平 `参考实现/voice.py:42-73`，该文件已删，行号仅历史对照），sherpa-onnx 2.0.1，默认 paraformer（`config/voice.yaml:7`，该接口**不吃热词**），备选 zipformer transducer（吃热词，`hotwords_score: 1.5` 为临时值）；
   - 问答：`参考实现/ask.py:76-139` 的 `ask_once(conn, vocab, text, last_object_id)` → `(回答原文, 新的上一件物品, 路径)`；
   - 合成：`参考实现/voice/tts.py:23` 的 `Synthesizer`（`synthesize()` 在 `:85`、`say()` 在 `:94`；T9 前是扁平 `参考实现/voice.py:107-132`/`:135-148`，已删）。
4. 所以可借的**只有交互与状态机**这一层：
   - 能借：按下/松开/取消的事件语义、6 态状态机、轮编号与旧答丢弃、失败显式化与恢复、配置与状态分离、“切换即重建”的清理纪律。
   - 不能借：Opus 分帧与 60 ms 帧、WS 握手头与 session 协议、hello/OTA 鉴权、AEC/持续监听/休眠唤醒、句子级 TTS 事件、多智能体与多 URL。
5. 一处**关键差异**必须在 T9 里说清：小智是“边按边发流、服务端做端点与识别”，我们是“**松手才提交一次**”。计划书允许按住期间流式送识别，但**只有松开后向问答提交一次**（`项目说明书.md:898`）。这意味着“取消”在我们这里天然更便宜（还没提交），但也更容易写错——一旦在按住期间就把文本送进 `ask_once`，取消就再也收不回来。T9 的 gate 必须把“提交点”钉死在 `release`。

---

## 3. 给 T9 的落地蓝图

### 3.1 包与文件划分（以计划书原文为准）

计划书“程序编写方式”写的是 `voice/voice.py`、`voice/voice_gate.py`、`voice/input_adapter.py`、`voice/hotwords.py`、`voice/test_voice.py`、`voice/acceptance.py`、`voice/acceptance_cases.json`、`voice/prompts.yaml`（`项目说明书.md:924`、`:928`、`:944`）。建议落成：

| 文件 | 职责 | 约束 |
|---|---|---|
| `参考实现/voice/__init__.py` | 只导出符号，**不 import sherpa_onnx / sounddevice / numpy 之外的重物** | 导入 `voice` 不得加载模型、不得开麦（`项目说明书.md:974`） |
| `参考实现/voice/voice.py` | **薄入口**：`main()`/CLI，串“松手→识别→`ask_once`→合成播放” | 计划书 924 点名的入口名；Console 与测试都走它 |
| `参考实现/voice/voice_session.py` | `VoiceSession`：6 态机 + `request_id` + `last_object` 保管（蓝图原写 `voice/session.py`，实际文件名带 `voice_` 前缀，见 §3.7.1 第 3 条） | 纯逻辑，不 import 模型；可在单测里用假时钟假识别 |
| `参考实现/voice/voice_gate.py` | 采样窗口：`press/push_audio/release/cancel/drop`；`release` 返回一段采样或 `None`（蓝图原写 `voice/gate.py`，实际文件名带 `voice_` 前缀） | 由现 `参考实现/voice_gate.py:9-25`（v1 遗留，入口不引用）迁入并扩取消/丢弃；**不丢采样** |
| `参考实现/voice/asr.py` | `build_recognizer()`/`transcribe(recognizer, samples)`；`import sherpa_onnx` 放在函数内 | 首次调用才加载（974 行） |
| `参考实现/voice/tts.py` | `build_tts()`/`speak(tts, text)`；`sounddevice` 函数内 import | 播放失败必须报错，**不得**改写成“把回答存成 wav”就算过（`项目说明书.md:926`） |
| `参考实现/voice/prompts.yaml` | 未批准话术候选（听不清/故障/忙时），每条标“尚未批准” | 计划书 944 行指定此路径；**未批准不得作正式用语** |
| `参考实现/voice/acceptance.py` | 子命令 `preflight/fake/tv/session/human/compare` | 计划书 930/932 写法为 `python voice/acceptance.py preflight`（从 `参考实现` 根运行）；T10 会用 `python -m voice.acceptance`，故文件内需 `sys.path` 兜底，两种调用都要能跑 |
| `参考实现/voice/hotwords.py` | 由 `vocab.yaml` 生成 `config/hotwords.txt` | 现 `参考实现/hotwords.py:6-23` 迁入；不手写第二份名单 |
| `参考实现/voice/test_voice.py` | 标准库 `unittest` 纯测试（假识别/假问答/假朗读/假时钟） | 不加载模型、不调 Windows 按键、不连在用库（`项目说明书.md:926`） |
| `参考实现/voice/input_adapter.py` | Windows 真实按下/松开 + 假设备 | **Q-I-02 未裁定前不写真机按钮**（`docs/IMPLEMENTATION-MAP.md` §1.7 的 `voice/input_adapter.py` 行） |

**必须先解决的一个硬冲突**（我已实测，见 §7 证据）：`参考实现/voice.py` 与 `参考实现/voice/` 同名时，Python 会优先当**包**导入——在临时目录用本仓库 venv 验证，`import voice` 拿到的是 `voice\__init__.py`，扁平 `voice.py` 变成不可达。所以 T9 不能“既留 `参考实现/voice.py` 又加 `参考实现/voice/`”。建议：把扁平 `voice.py` 的内容移进 `voice/voice.py`，删除扁平文件，并同步更新 `docs/IMPLEMENTATION-MAP.md` 的 §1.7 表与 `参考实现` 内所有 `from voice import ...` 的调用点；若暂不想动 import 面，则包名改 `voicekit/`，但那会偏离计划书 924 的路径，须队长定。

### 3.2 状态机

```
idle ──press(真实按下)──► listening ──release(有采样)──► recognizing ──text 非空──► answering ──ask_once 返回──► speaking ──播放结束──► idle
  ▲                          │                              │                        │                          │
  │                          │cancel/设备断开                │空识别                   │ask_once 异常              │按下(打断)
  │                          ▼                              ▼                        ▼                          ▼
  └──────────────────── cancelled ◄────────────────────── cancelled ◄─────────────── cancelled ◄──────────── speaking→sd.stop()
```

| 迁移 | 守卫 | 副作用 | 对应反例（`项目说明书.md:926`） |
|---|---|---|---|
| `idle→listening` | 真实按下，且当前不在 `listening` | `epoch+=1`；`rid=session 新轮编号`；`chunks=[]`；打印“在听” | 重复按下**不**重开窗口、不清采样；窗口外声音零调用 |
| `listening→listening` | 按住期间再次收到按下信号（键盘连发/重复 down） | **无**（不重开窗、不清 `chunks`） | “重复的按下不重新打开窗口” |
| `listening→recognizing` | 真实松开，且本轮曾 `press` | 关窗；取整段；`t_release=monotonic()` | 松开只提交一次 |
| `listening→idle`（不发起） | `chunks` 为空 | 清窗口；**不**调 `ask_once` | “没有按下的松开不发起提问” |
| `listening→cancelled` | 取消（Esc/再按/新一轮）或设备断开（`InputStream` 回调 `status` 非零/异常） | `epoch+=1`；丢弃 `chunks`；不提交 | “设备断开不提交半句”；“取消/再按后旧答播放 0 次、状态写入 0 次” |
| `recognizing→cancelled` | 识别返回时 `rid != session.rid` | 丢弃文本，不 `ask_once` | 同上 |
| `recognizing→idle` | 文本为空 | 不编造、不说成功，仅 stderr/诊断一行 | “空识别不编造原文” |
| `recognizing→answering` | 文本非空且 `rid` 仍当前 | 只去首尾空白后交 `ask_once`（不判问句/陈述，不译“第一个”） | “不把第一个译成物品编号” |
| `answering→cancelled` | `ask_once` 抛异常 | 记失败，**不得**走“我没有记录” | “调用异常不得走没有记录这句” |
| `answering→speaking` | 返回三元组且 `rid` 仍当前 | 只取 `reply[0]`；路径/分隔符/文件名命中则整段不送朗读；送朗读前再核对 `rid` | “回答原文逐字送去朗读”“送去朗读的文本里没有路径” |
| `speaking→idle` | 播放结束 | 期间不写物品状态；`last_object` 用 `ask_once` 第二项更新（由问答侧负责） | “失败与取消轮次不写物品状态” |
| `speaking→listening` | **真实按下**（barge-in） | `sd.stop()`；丢弃当前回复；`epoch+=1`；开新窗 | “取消/再按后旧答播放 0 次” |

### 3.3 `request_id` 与旧答丢弃规则

- `session.round_id`：进程内单调递增整数，**只在“有效 press”时 +1**，起点为 1；`run_id` 来自 `isolation.prepare_run()` 的目录名（`参考实现/isolation.py:84-93`）。
- `epoch` 与 `round_id` 同源：作废 = 把 `session.round_id` 推到一个新值（或在取消时 +1 并标记本轮 `dropped`），使在途结果携带的旧 `rid` 永不等于当前值。
- **三处核对**（缺一处即视为未实现 `项目说明书.md:890`）：
  1. 识别返回后：`rid != session.round_id` → 丢弃文本；
  2. `ask_once` 返回后：丢弃回答，且**不回填** `last_object`；
  3. 播放开始前：再核对一次（识别与合成之间可能又按了一次）。
- 播放失败/取消/设备断开：`状态写入次数 == 0`，`旧答播放次数 == 0`，这两个计数应能被测试直接读出（例如 `session.stats`）。
- 反面参照（不要照搬）：`xiaozhi_service.dart:589-592` 无条件覆盖 `session_id`；`:722-726` 会话号空就静默 `return`。前者让“旧会话结果”能写进新会话，后者让失败不可见。

### 3.4 事件顺序（按下/松开/取消/设备断开）

```
press         : epoch+=1 → rid=n → chunks.clear() → state=listening → (确保 InputStream 已起)
press(重复)   : 忽略，不改任何状态
release       : 关窗 → state=recognizing → samples=concat(chunks) → 空? 不提交 : transcribe
cancel        : epoch+=1 → chunks.clear() → state=cancelled → state=idle（不发请求、不播放）
device_down   : epoch+=1 → chunks.clear() → state=cancelled → 本轮丢弃 → 记一行原因（stderr）
ask_once 返回 : rid 核对 → 通过则（可选）更新 last_object → 进 speaking
play 开始前   : rid 再核对 → sd.play → 出声时刻 t_first_audio（monotonic，未四舍五入）
play 结束     : state=idle
```

计时口径：`t_release→t_first_audio` 才是计划书要的那个数（`项目说明书.md:918`）；`tts.generate()` 返回、写 wav 完成都**不算**出声。

### 3.5 barge-in（本机规则，无 AEC）

- 只允许**真实按下**触发打断；播放中收到 press → `sd.stop()` → 丢弃当前回复 → `epoch+=1` → 进 `listening`。
- 不实现“播放中自动开麦识别”（无 AEC、无唤醒词；`项目说明书.md:888` 禁止窗口外自动开始）。
- 不实现“播放中继续录音但不上行”这种半双工（小智 `chat_page.dart:661-680` 的做法）；我们直接**不采**，成本更低、也更诚实。
- 忙时再按的两种处理（等本轮读完 / 取消上一轮再开新轮）是 Q-I-05 的甲/乙，**未裁定**；T9 只实现机械部分（`sd.stop()` + `rid` 递增），**不选话术**。

### 3.6 与 `isolation.prepare_run` 的接法

现状是**不合规**的，T9 必须改掉（行号即 `参考实现/voice.py`；该扁平文件已在 T9 删除，**下表行号只作历史对照**，落地结果见 §3.7.1 第 2 条）：

| 现状 | 行 | 问题 | 改法 |
|---|---|---|---|
| `conn = connect(ROOT / "data" / "memory.db")` | `:184` | 直接写真实库 | `db, evidence = isolation.prepare_run("node-I-interactive")`；`conn = connect(db)` |
| 回环库 `data/voice_roundtrip.db` | `:278` | 落在 `data/` 下，`is_isolated()` 判否 | 同上，用 `prepare_run("node-I-roundtrip")` |
| 证据目录 `data/voice_roundtrip_evidence` | `:279-281` | 同上 | 用返回的 `evidence` |
| 无扬声器时写 `data/reply.wav` | `:144` | 真实目录落盘，且“播放失败→存 wav”会被误当通过 | 改写到 `evidence/"reply.wav"` 并经 `assert_isolated`；默认**不**落盘，播放失败直接非零 |
| 回环明细写 `实验/results/voice_roundtrip.json` | `:331` | 默认命令就写 `实验/`，验收/演示会污染结果目录 | 默认写进 `evidence/roundtrip.json`；`实验/results/node-I/` 只在验收子命令显式 `--output` 时写（计划书 928 允许该路径） |
| `answer_text()` 调 `log_recall` | `:164-170` | 问答侧写 `recall_log` | 保留（`ask.py:180` 同款），但**绝不**写事件表/述列；问位置轮结束后事件行数与述列不变（`项目说明书.md:904`、`:926`） |

日常模式（老人家里）只读打开真实库、只调 `ask_once`，并**不**接受 `--acceptance` 之外的写操作；测试/回放/验收一律走 `prepare_run`，禁止 `data/memory.db`、禁止符号链接与 Windows 短路径绕过（`项目说明书.md:906`、`参考实现/isolation.py:47-70`）。

（上表最后一行在 T9 落地时改成了更严的做法：语音轮次**不**调 `log_recall`，对库零写入，见 §3.7.1 第 2 条。）

### 3.7 已核定的文件落位（队长 2026-11-29 消息，T9 照此执行）

1. 提示句放 `参考实现/voice/prompts.yaml`（计划书 944 行），**不放** `config/prompts.yaml`；`config/voice.yaml` 仍在 `config/` 下。
2. `config/voice.yaml` 增 `prompts:` 字段指向 `voice/prompts.yaml`。
3. `voice/voice.py` 必须是薄入口，Console 与测试都走它（计划书 924）。
4. `voice/acceptance.py` 同时支持 `python voice/acceptance.py preflight` 与 `python -m voice.acceptance`（文件内 `sys.path` 兜底）。
5. 导入 `voice` 包不得加载模型/开麦；`sherpa_onnx` 只在 `transcribe`/`synthesize` 首次调用时 import（计划书 974）。
6. 单测另需覆盖：没有上一件物品时代词句不由语音猜（交给 `ask`）；同一次按下混入电视声只在松开提交一次；取消后事件行/述列零写入。

（第 3 条与 §3.1 的“同名冲突”是同一件事的两面：要么删扁平 `voice.py`，要么包改名。这条冲突我已在临时目录实测，见 §7。）

#### 3.7.1 T9 实际落地结果（2026-11-29，与上面 6 条逐条对账）

1. 提示句在 `参考实现/voice/prompts.yaml`，**没有**建 `config/prompts.yaml`；`config/voice.yaml` 里字段名是 `prompts_file: voice/prompts.yaml`（不是第 2 条写的 `prompts:`），`voice/config.py` 按这个名字读。
2. 扁平 `参考实现/voice.py` **已删除**（`Test-Path` 为 False）。§3.6 表里那 6 处不合规写法随文件一起消失；`answer_text()` 不再调 `log_recall`——`参考实现/ask.py:180` 的 `log_recall` 只在 `ask.py` 自己的命令行入口里调，语音轮次对库零写入（`项目说明书.md:904` 找物品只读）。
3. 包内文件：`voice/{__init__,config,hotwords,audio_io,asr,tts,voice_gate,input_adapter,voice_session,voice,console,acceptance,test_voice}.py` + `voice/prompts.yaml`。`voice/__init__.py` 用 PEP 562 惰性导入，导入包不加载模型、不开麦（`项目说明书.md:974`）。
4. 两种跑法都验过：`python -m voice.acceptance fake` 与 `python voice/acceptance.py fake` 各 15/15、退出码 0（文件内 `sys.path` 兜底，见 `参考实现/voice/acceptance.py:28-29`）。
5. `voice/voice.py` 是薄入口：真实组件（`Transcriber`/`Synthesizer`/`ask_once`）在 `build_runtime()` 里组装，判断全在 `voice_session.py`；`--text` 一轮用合成音代替说话人，识别与问答都是真的，**没有**经过麦克风（不是真人）。
6. 额外补的两条（计划书 928 里点名、原蓝图没写细）：`loopback` 子命令（melo 合成→sherpa-onnx 识别→`ask_once`，隔离库，仍标仿真）；`preflight` 除模型文件外真的加载一次识别与合成模型，并把“真实按下/松开未接（Q-I-02）”记为阻断项，故本机 preflight 退出码是 1——这是如实报告，不是故障。

---

## 4. 给 T10 的验收映射

计划书节点 I 的反例清单在 `项目说明书.md:926`（纯测试）与 `:940`（SESSION 套件）、`:974`（不依赖外设的检查）。映射如下（测试名是**建议名**，当前均**未建**）：

| # | 反例/要求 | 出处 | 测试（`voice/test_voice.py::…`） | 验收子命令/产物 |
|---|---|---|---|---|
| 1 | 窗口之外的声音不会送去提问 | 926 | `test_outside_window_never_calls_ask`（窗口未开时 `push_audio` 全丢，`ask_once` 调用数 0） | `fake` 汇总“窗口外调用 0 次” |
| 2 | 按住期间混入电视声，只在松开提交一次 | 926 | `test_mixed_audio_submits_once_on_release` | `fake`：`ask_once` 调用数恰 1 |
| 3 | 重复的按下不重新打开窗口、不清采样 | 926 | `test_repeated_press_keeps_buffer` | `fake` |
| 4 | 没有按下的松开不发起提问 | 926 | `test_release_without_press_no_request` | `fake` |
| 5 | 设备断开不提交半句 | 926 | `test_device_drop_discards_round`（`drop(reason)` 后 `rid` 作废、0 提交） | `fake` |
| 6 | 空识别不编造原文 | 926 | `test_empty_asr_no_fabrication`（`ask_once` 不被调用） | `fake` |
| 7 | 物品编号不对即使文本非空也算失败 | 926 | `test_wrong_object_id_fails_round`（断言第二项与预期不符即 fail） | `fake`/`session` |
| 8 | 没有上一件物品时，代词句不由语音猜 | 926 | `test_pronoun_without_last_goes_to_ask`（`last_object_id=None` 原样透传） | `session` |
| 9 | 回答原文逐字送去朗读 | 926 | `test_reply_passed_verbatim_to_tts` | `fake` |
| 10 | 播放失败不得改写成“保存了回答音频” | 926 | `test_playback_failure_is_failure`（不得返回 0/不得写 wav 当成功） | `fake` |
| 11 | 送朗读文本里没有路径、没有“请看照片” | 926 | `test_no_path_in_spoken_text`（绝对路径/分隔符/文件名命中即整段不读） | `fake` |
| 12 | 分不开时说“尚未分开”，不读 `unseparated/conflict`、不读分记编号 | 926 | `test_unseparated_wording_no_internal_tokens` | `fake`/`session` |
| 13 | 不把“第一个”译成物品编号 | 926 | `test_first_one_not_translated_to_id`（`ask_once` 入参即原文） | `fake` |
| 14 | 取消/再按后旧答播放 0 次、状态写入 0 次 | 926/940 | `test_cancel_drops_late_answer`（`session.stats.played==0 and writes==0`） | `session` |
| 15 | 调用异常不得走“我没有记录” | 926 | `test_ask_exception_not_no_record` | `fake` |
| 16 | 问位置轮结束后事件行数与述列不变 | 926/940 | `test_query_round_readonly`（隔离库前后 `COUNT(*)` 比对） | `fake` + 隔离库 |
| 17 | 未确认陈述/说不是这样/改口未再确认，不写口述 | 926/940 | `test_unconfirmed_speech_not_written` | `session` |
| 18 | 取消/再按/新一轮后未确认的陈述、叫法、用药不入库 | 926 | `test_cancel_drops_pending_speech` | `session` |
| 19 | 确认后语音侧不得再写一笔 | 926/940 | `test_voice_never_double_writes_after_confirm` | `session` |
| 20 | 语音不得把问句改写成口述 | 926 | `test_question_not_turned_into_speech` | `session` |
| 21 | 未确认叫法不进热词文件 | 926 | `test_hotwords_only_from_confirmed_vocab`（对照 `hotwords.py:6-23`） | `preflight` 核词表/哈希 |
| 22 | 失败与取消轮次不写物品状态 | 926 | `test_failed_round_no_state_write` | `fake` |
| 23 | 出声时限以喇叭真正出声为准，>2.0 s 或误差未知不得签字 | 918/926 | 纯测试只验“计时起点=松开、终点=首帧出声”；真实时限**不测** | `preflight` 只核设备就绪；`human`（A3）才计时 |
| 24 | 预检查：sherpa-onnx 版本、模型/词表名与哈希、CPU/线程、输入输出设备、真实按下松开、模型可加载 | 928 | — | `python voice/acceptance.py preflight --config config/voice.yaml --output experiments/results/node-I/preflight` |
| 25 | 假设备自动反例（不接麦克风喇叭、汇总标“仿真”） | 928 | 上述 1–22 的编排 | `python voice/acceptance.py fake --output experiments/results/node-I/cloud` |
| 26 | SESSION 套件（无上文代词、继承、新会话、晚到旧答） | 940 | 上述 7/8/14 的组合 | `python voice/acceptance.py session` → `experiments/results/node-I/session` |
| 27 | TV 套件（与安静分开，不合并） | 928 | 上述 1/2 的本机变体 | `python voice/acceptance.py tv` → `experiments/results/node-I/tv` |
| 28 | 两识别器对照，不得自动改默认 | 928 | — | `python voice/acceptance.py compare --models paraformer,transducer` |
| 29 | 真机安静 20 轮（I03-I04） | 928/表 15 | **不做**（A3，需真人、需硬件） | `human --suite I03-I04` 仅列为未做 |

T10 的判定口径：**只有 1–22 + 24–28 在隔离库上通过，且 `accept_v2.py` 退出码为 0**，才算 A0/A1/A2 里语音这一格做完；23、29 属真机/真人，本轮**不得**写成通过。

---

## 5. 不采用 / 降级清单（汇总）

| 项 | 处理 | 理由（对应计划书） |
|---|---|---|
| Opus 编解码、60 ms 960 样本分帧 | **不采用** | 无降码率需求；且原实现丢余量（`audio_util.dart:317-357`）是缺陷 |
| WebSocket / hello / session 协议 / 10 s 握手超时 | **不采用** | 本机无服务端；无网络段 |
| 3 秒重连、单次重试、`isConnected` 粗判 | **不采用** | 缺陷级实现（`xiaozhi_websocket_manager.dart:27`、`:270-289`、`:300-302`） |
| `device-id`/`client-id`/`Authorization`/OTA/`test-token` | **不采用** | 无鉴权；硬编码 token 与文本帧补头是私货（`:100-140`） |
| AEC / 降噪 / 自动增益 / 持续监听 / 唤醒词 | **不采用**（唤醒词为备选，未裁定） | 无 AEC 能力；会违反“窗口外不得自动开始”（888）、“不采用再按切换录音”（968） |
| 上滑取消手势、长按 500 ms 起录 | **不采用** | 无触摸面；长按延迟违背“真实按下/松开” |
| 句子级 TTS 事件（`sentence_start`/`stop`/`end`） | **不采用** | 本机整句合成；且协议与实现事件名不一致 |
| SnackBar/Toast 提示文案 | **降级为** stderr 一行 + 非零退出码 | 话术属 Q-I-05，未批准不得作正式用语（944） |
| SharedPreferences / Hive / 编译期常量配置 / 可变 static 采样率 | **不采用** | 配置走 `config/voice.yaml`；避免第二套存储与迁移 |
| 多智能体、多 URL、音色/情绪（`emotion`）、MCP 工具调用 | **不采用** | 单入口 `ask_once`；表 14 不采用第二套语音助手（966） |
| 文本输入伪装成 `listen:detect` | **不采用** | 会让文本轮冒充语音轮（890/926） |
| 播放期“继续录音但不上行”的半双工 | **不采用** | 既非 AEC 也挡不住回声，只是掩盖问题（`chat_page.dart:661-680`） |

**保留但降级的**：振幅可视化 → 仅控制台诊断、只留内存；连接态可视化 → 一行状态打印；手动重连 → 显式失败退出码。

---

## 6. 未做 / 不能做（不得写成已通过）

1. **Flutter 构建**：未运行 `flutter pub get/analyze/build/run`，本机无 Flutter/Dart；本文不构成任何构建结论。
2. **AEC**：未实现、未测。小智的 `enableAEC` 在桌面平台本身也不支持（`audio_util.dart:367-409`）。
3. **Opus**：未接、未测，也不需要。
4. **真机按住按钮**：Q-I-02 未裁定（`项目说明书.md:2281-2291`）。开发期只用空格；只发一次点击、没有松开信号的按钮，预检查**应拒绝**当按住设备。空格成绩不得写成老人按钮已通过。
5. **云端语音**：Q-PE-1 未裁定，默认关闭（`项目说明书.md:1545`）。
6. **默认识别器是否改 zipformer**：Q-I-03 未裁定（`项目说明书.md:2293-2301`）；热词文件生成 ≠ 偏置生效，不得当通过条件。
7. **提示/听不清/忙时话术、默认音量语速**：Q-I-05 未裁定（`项目说明书.md:2303-2315`）；`voice/prompts.yaml` 里只能是“尚未批准”的候选。
8. **真人 20 轮（I03-I04）、电视套件听感、出声时限签字**：属 A3，本轮不做；没有真人 20 轮，也没有 A3–A5。
9. **性能数字**：本文没有任何时延实测；v1 扁平 `voice.py:224-229`（文件已在 T9 删除，行号仅历史对照）打印的分段耗时是 v1 的软件耗时，不能当作出声时限依据（918 明确“写 wav 不算出声”）。
10. **多智能体切换**：未实现，也不计划实现（表 14 不采用第二套语音入口）。

---

## 7. 证据与复现

- 读取范围（`工具\reference\xiaozhi-client-flutter`，HEAD `4ca5088a`）：`小智websocket协议.md`；`lib/core/network/xiaozhi_websocket_manager.dart`（303 行）、`lib/core/network/xiaozhi_service.dart`（803 行）、`lib/core/utils/audio_util.dart`（410 行）、`lib/presentation/pages/chat/widgets/voice_record_button.dart`（345 行）、`lib/presentation/pages/chat/chat_page.dart`（775 行）、`lib/app/config/app_config.dart`（37 行）、`lib/core/storage/storage_service.dart`（78 行）、`lib/data/providers/local/agent_local_storage.dart`（74 行）、`lib/data/models/agent_model.dart`（24 行）、`lib/core/providers/agent_provider.dart`（73 行）、`lib/presentation/pages/chat/widgets/voice_wave_visualizer.dart`（173 行）、`lib/presentation/pages/conversation/conversation_page.dart`、`lib/app/routes/app_pages.dart`、`pubspec.yaml`。
- 唯一执行过的命令（用于证实“包与同名模块”冲突，未触碰仓库数据）：

```
# 在系统临时目录建 voice/__init__.py 与 voice.py，用本仓库 venv 导入
& '...\参考实现\.venv\Scripts\python.exe' -c "import voice; print(voice.__file__)"
# 输出：<tmp>\voice\__init__.py   → 包优先，扁平 voice.py 不可达  (exit 0)
```

- 计划书侧引用：节点 I 见 `项目说明书.md:874-1024`；反例清单 `:926`；SESSION 套件 `:940`；出声计时 `:918`；表 14 取舍 `:952-968`（`:966` 不采用第二套语音助手、`:967` 不采用大模型直接说位置、`:968` 不采用再按切换作为验收）；无外设检查 `:974`；Q-I-02 `:2281-2291`、Q-I-03 `:2293-2301`、Q-I-05 `:2303-2315`；云端语音未裁定 `:1545`。
- 本地模块事实（T9 后按实际文件；扁平 `参考实现/voice.py` 已删除，凡引用它的行号只作历史对照）：识别器 `参考实现/voice/asr.py:26`（`Transcriber`）、`:115`（`transcribe`）；合成与播放 `参考实现/voice/tts.py:23`（`Synthesizer`）、`:85`（`synthesize`）、`:94`（`say`）；空格/鼠标交互 `参考实现/voice/console.py:266`（`on_event`）与 `参考实现/voice/input_adapter.py:36`（`KeyboardAdapter`，`:59` 绑鼠标）；回环 `参考实现/voice/acceptance.py:1464`（`cmd_loopback`）；隔离接法 `参考实现/voice/voice.py:30`（`connect_isolated` 只走 `prepare_run`，§3.6 的 6 处违规点随扁平文件删除，无遗留）；采样窗口 `参考实现/voice/voice_gate.py:9-25`（包内版本，根目录同名 656 B 文件是 v1 遗留、入口不引用）；热词生成 `参考实现/voice/hotwords.py`；`参考实现/isolation.py:47-70`、`:78-105`；`参考实现/ask.py:76-139`、`:158-162`；`docs/IMPLEMENTATION-MAP.md` §1.7（voice/ 包逐文件落位）。

---

## 8. 给队长的一句话

能借的是“按住/松开/取消 + 6 态机 + 轮编号丢弃 + 失败显式化”，这四条正好覆盖计划书 888/890/904/926 的核心反例；Opus、WS、AEC、多智能体、云端链路全部不借，理由逐条见 §1、§5。另有一处必须先解决的落位冲突：`参考实现/voice.py` 与 `参考实现/voice/` 同名时包会胜出（已实测），T9 需二选一后再改 `docs/IMPLEMENTATION-MAP.md`。