# 计划书目录 ↔ 本地路径对照（v2 实施映射）

- 来源：根目录 `家庭视觉记忆与语音陪伴系统-项目计划书.docx`（正文快照见根目录 `项目说明书.md`，逐段逐表导出）、`计划书-锁定表.md`、`实施规格-v2.md`。
- 生成时间：2026-11-29（Asia/Shanghai）。
- 用途：说明计划书正文里出现的 `demo/`、`config/`、`qa/`、`memory/`、`capture/`、`voice/` 等目录，在本仓库落到哪一个文件；给出本轮**不搬家**的理由与风险；把每条验收命令翻成本地真实路径。
- 判定口径：本文件只解释**路径与落点**，不是验收证据。某个文件是否已经落盘、某条命令是否退出 0，一律以 `参考实现/` 的实际文件和 `验收报告-v2.md` 为准；本文件不把任何未做项写成已通过。

## 0. 一句话结论

计划书按 `demo/ config/ qa/ memory/ common/ capture/ gating/ voice/ reminders/ state_machine/ experiments/ docs/` 分包描述；本仓库把可运行程序**平铺在 `参考实现/` 一层**，只保留 `config/ data/ assets/ checks/ tools/ .venv/` 这些子目录。本轮只按“最近同名文件”落地，**不把 v1 的扁平业务文件搬进计划书的子包**；唯一的例外是语音：v2.1 已把节点 I 落成 `参考实现/voice/` 包（见 1.7，扁平 `参考实现/voice.py` 已删除）。计划书里本轮不做的目录（`experiments/` 计时脚本、`docs/compliance/` 等）保持未建，并在第 6 节逐条列明。

## 1. 目录布局逐项对照

表列说明：**本轮动作**只有四种——`沿用`（文件在，本轮不按 v2 改）、`改写`（本轮按 v2 语义改）、`新增`（本轮新文件）、`未建`（本轮不做，附原因）。落盘状态由 `验收报告-v2.md` 复核。

### 1.1 demo/（演示与线束）

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| demo/run_demo.py | 第 8、14 章；附录 A | `参考实现/run_demo.py` | 改写（改走隔离库，打印“演示通过”） |
| demo/harness.py | 第 14 章操作顺序；第 16 章 | `参考实现/harness.py` | 改写（不再清真实库） |
| demo/replay_demo.py | 第 14 章；附录 A | `参考实现/replay_demo.py` | 改写（`--reset` 只清隔离库） |
| demo/run_h2.py | 节点 H2（问句向量） | `参考实现/run_h2.py` | 改写（向量写 `recall_vectors`） |
| demo/run_camera.py | 第 14 章第三步；节点 B–F | `参考实现/run_camera.py` | 改写（开机过 `check_config --phase 2`） |
| demo/propose_fine_location.py | 节点 B“细位置怎样先提出” | `参考实现/demo/propose_fine_location.py` | 新增（假提出器：只在显式请求、`fine_location_text` 为空、证据图可读时提一句；不加载视觉语言模型、不写库；Q-V-01/02/04 未定） |
| demo/privacy_audit.py | 第 16 章安装范围核对 | 无 | 未建（本轮隐私只做到配置与隔离，不做现场审计脚本） |

### 1.2 config/（配置与配置检查）

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| config/sites.yaml | 节点 A；附录 C | `参考实现/config/sites.yaml` | 改写（双距离、`measured_px_far` 留空） |
| config/vocab.yaml | 节点 A；附录 C | `参考实现/config/vocab.yaml` | 改写（每项 ≥3 叫法） |
| config/privacy.yaml | 第 16 章；附录 C | `参考实现/config/privacy.yaml` | 改写（不因卧室/卫生间判失败） |
| config/bytetrack.yaml | 节点 E；附录 C | `参考实现/config/bytetrack.yaml` | 改写（`fuse_score: false`、`track_buffer` 按 1.5 s） |
| config/recall.yaml | 节点 H2；附录 C | `参考实现/config/recall.yaml` | 改写（七字段，默认 `enabled: true`） |
| config/voice.yaml | 节点 I；附录 C | `参考实现/config/voice.yaml` | 沿用（语音只做接口适配，不换识别器） |
| config/check_config.py | 节点 A；第 14 章；附录 C | `参考实现/check_config.py` | 改写（`--phase 1/2`、`--json`） |
| config/pixel_budget.py | 节点 A“规划用的公式” | `参考实现/pixel_budget.py` | 改写（`evaluate_site(..., which="far")`） |
| config/positions.yaml | 附录 C“位置信息文件与数据库” | `参考实现/config/positions.yaml` | 新增（责任人 config-engineer） |
| config/hotwords.txt | 节点 I；附录 C | `参考实现/config/hotwords.txt` | 沿用（仍由词表生成） |
| config/sites.local.yaml | 附录 C 本地覆盖 | 无 | 未建（本轮不引入本地覆盖文件，直接改 `sites.yaml`） |

### 1.3 qa/（问答、消歧、向量召回）

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| qa/ask.py | 节点 H；第 14 章第五步 | `参考实现/ask.py` | 改写（`--db`、`--acceptance`，多实例“尚未分开”句） |
| qa/answer.py | 节点 H“怎样说出位置” | `参考实现/answer.py` | 改写（细位置、无照片话术、`unseparated`） |
| qa/vec_memory.py | 节点 H2 | `参考实现/vec_memory.py` | 改写（`recall_vectors`、七字段配置） |
| qa/regress_questions.py | 节点 H“固定的书面问法回归” | `参考实现/checks/check_qa_v2.py` | 新增（按实施规格并入 `checks/`，不另建 `qa/regress_questions.py`） |
| （无计划书路径） | 附录 C“词表叫法的学习与撤回” | `参考实现/vocab_ops.py` | 新增（责任人 qa-engineer） |

### 1.4 memory/（事件、状态、隔离、位置、证据）

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| memory/memory.py | 节点 G；附录 C | `参考实现/memory.py` | 改写（`instance_id`、`unseparated`、口述确认、删除记录） |
| （无计划书路径） | 实施规格 §4 隔离合同 | `参考实现/isolation.py` | 新增（`prepare_run`/`assert_isolated`） |
| （无计划书路径） | 附录 C“位置信息文件与数据库” | `参考实现/positions.py` | 新增（附录文件与 `positions` 表对账） |
| （无计划书路径） | 附录 C“证据图文件名与路径” | `参考实现/evidence.py` | 新增（`cam_<id>-<object>-<action>-<ts>.jpg`，同秒 `-02`） |
| （无计划书路径） | 节点 E“多件相同物品怎样分记” | `参考实现/instances.py` | 新增（`InstanceMap`） |
| （无计划书路径） | 第 16 章隔离与残留检查 | `参考实现/checks/accept_v2.py` | 新增（跑前跑后核对真实库与证据哈希） |
| （无计划书路径） | 节点 J“抽屉、窗和门”与“吃药”追问 | `参考实现/memory.py` 的 `accept_reed`、`add_medication`、`list_medications`、`medications_due`、`mark_medication_review`、`mark_medication_taken` | 新增（`open_close_events` 只按 `home/{room}/{device}/{state}` 追加、不去重，行数≠开合次数；服药“已吃”只认 `self_report`） |
| （无计划书路径） | 节点 J 自检 | `参考实现/checks/check_memory_j.py` | 新增（8 项，只写系统临时目录的隔离库，开始/结束各取一次真实数据指纹） |

### 1.5 common/（公共计算）

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| common/pixel_budget.py（实施规格 §2 写法）；config/pixel_budget.py（计划书节点 A 写法） | 节点 A | `参考实现/pixel_budget.py` | 改写（两处写法指同一模块，见第 5 节第 1 条） |

`common/` 在计划书里只对应 `pixel_budget.py` 一个模块；本轮新增的 `checks/check_memory_v2.py`、`checks/check_config_v2.py`、`checks/check_vision_v2.py`、`checks/check_qa_v2.py`、`checks/check_memory_j.py`、`checks/check_proposer.py`、`checks/check_grab.py`、`checks/accept_v2.py` 是实施规格 §7 与 v2.1 的验收入口，计划书没有对应目录，统一放 `参考实现/checks/`。

### 1.6 capture/（采集、码流、门控、状态机）

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| capture/run_camera.py | 节点 B–F；第 14 章 | `参考实现/run_camera.py` | 改写（见 1.1） |
| capture/streams.py | 节点 B“采集窗口” | `参考实现/streams.py` | 改写（尾巴 3.0 s、最短 4.0 s、`first_main`） |
| capture/trigger.py；gating/trigger.py | 节点 C“四条规则” | `参考实现/trigger.py` | 沿用（阈值与冷却本轮未改） |
| capture/state_machine.py；state_machine/state_machine.py | 节点 F | `参考实现/state_machine.py` | 改写（`update_tracks` 返回 `unseparated`，不再写 `conflict`） |
| capture/grab.py | 节点 B；第 14 章第二步 | `参考实现/capture/grab.py` | 新增（只取第一帧存 JPG，打印高/宽/通道；不写库、不写证据目录、不改配置；离线自检 `checks/check_grab.py` 22 项，**未连真实 RTSP**） |

### 1.7 voice/（语音入口）

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| voice/voice.py | 节点 I；第 12 章 | `参考实现/voice/voice.py` | 改写（薄入口：松开→识别→`ask_once`→合成；扁平 `参考实现/voice.py` 已删，避免与包同名遮蔽） |
| voice/voice_gate.py | 节点 I | `参考实现/voice/voice_gate.py` | 改写进包（按下清空开窗/按住收集/松开提交一次/取消与断开丢弃半句） |
| voice/hotwords.py | 节点 I；附录 C | `参考实现/voice/hotwords.py` | 改写进包（`config/vocab.yaml` 叫法去重排序→`config/hotwords.txt`） |
| voice/input_adapter.py | 节点 I“程序编写方式” | `参考实现/voice/input_adapter.py` | 新建**开发级**适配器（键盘空格/鼠标 + 假设备）；Q-I-02 未裁定，不做真机按钮 |
| voice/test_voice.py | 节点 I“纯测试” | `参考实现/voice/test_voice.py` | 新建（38 条，假识别/假问答/假朗读/假时钟，不加载模型、不连在用库） |
| voice/acceptance.py、voice/prompts.yaml | 第 12 章验收；第 14 章第六步 | `参考实现/voice/acceptance.py`、`参考实现/voice/prompts.yaml` | 新建（preflight/fake/session/loopback 可跑；human/tv 记 not_run（退出 3）、compare 未执行，属 A3/A4；提示句全标“未批准”） |
| voice/asr.py | 节点 I“识别” | `参考实现/voice/asr.py` | 新建（sherpa-onnx；默认 paraformer，备选 transducer；Q-I-03 未裁定，默认不动） |
| voice/tts.py | 节点 I“合成与播放” | `参考实现/voice/tts.py` | 新建（melo VITS；`last_start_time` 取喇叭真正出声时刻） |
| voice/voice_session.py | 节点 I“旧答不得再播放”“出声计时” | `参考实现/voice/voice_session.py` | 新建（6 态状态机、`request_id` 三处核对、打断、`safe_for_speech` 过滤） |
| voice/console.py | 节点 I 开发期调试 | `参考实现/voice/console.py` | 新建（tkinter 大按钮 + 空格 + Esc；`--trace` 假轨迹；`--check` 设备检查） |
| voice/config.py | 节点 I 配置装载 | `参考实现/voice/config.py` | 新建（读 `config/voice.yaml` 与 `voice/prompts.yaml`，报未批准项） |
| voice/audio_io.py | 节点 I 设备与采样 | `参考实现/voice/audio_io.py` | 新建（`rms`/`resample`/设备枚举/`AudioInput`/`AudioOutput`） |

语音包的用法、6 态与未定项见 `docs/VOICE.md`。`参考实现/voice_gate.py`（根目录那份 656 B）是 v1 遗留扁平文件，入口不引用；包内 `voice/voice_gate.py` 才是本轮实现。

### 1.8 reminders/、experiments/、docs/、tools/

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| reminders/remind.py | 节点 H“用药追问”；第 12 章 | `参考实现/remind.py` | 沿用（确认来源仍写死 `self_report`） |
| experiments/time_yoloe_imgsz.py | 节点 D“计算前提与耗时” | 无 | 未建（本轮不测单帧耗时） |
| experiments/results/node-I/…、node-H/qa_gate.json | 第 12、14 章证据目录 | `实验/results/`（只读，不改） | 未建（本轮语音证据只写 `参考实现/data/acceptance/`，不进 `实验/`；`实验/` 只读） |
| docs/compliance/ | 第 16 章“进入其他住宅之前” | 无 | 未建（伦理材料 Q5 未裁定，本轮不提交） |
| docs/weights.md | 附录 A“检测权重与语音模型” | 无 | 未建（本轮不改权重下载说明；权重放 `工具/models/`） |
| tools/calibrate_pixels.py | 节点 A；第 14 章第一步 | `参考实现/tools/calibrate_pixels.py` | 新增（`--write` 才写 `measured_px_far`） |
| models/ | 附录 A | `工具/models/`（本机模型目录，由 `model_dir` 指向） | 沿用（模型不进仓库） |

### 1.9 数据与证据目录

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| data/memory.db | 附录 A、C；第 16 章 | `参考实现/data/memory.db` | 沿用（真实库，测试与验收禁止写入） |
| data/evidence/ | 节点 G；附录 C | `参考实现/data/evidence/` | 沿用（真实证据目录，禁止测试写入；v1 命名的 4 张 jpg 原样保留） |
| data/acceptance-logs/（含 14.2/、14.3/ 子目录） | 第 14 章“验收怎么做” | `参考实现/data/acceptance-logs/` | 新增（本轮落 `v2.1-<stamp>/summary.json`；`14.2/`、`14.3/` 属真机分阶段，本轮不生成） |
| data/acceptance-memory/ | 第 14 章第五步 | `参考实现/data/acceptance/<tag>-<stamp>/` | 新增（隔离库与隔离证据目录，由 `isolation.prepare_run` 生成） |
| requirements.txt | 附录 A | `参考实现/requirements.txt` | 沿用（`vllm`、`jsonschema` 不写入） |

### 1.10 计划书没点名、但本地在用的文件

这些文件不在计划书的目录描述里（计划书只写“跟踪用 ByteTrack”“开合只记录”这类行为），本轮不动它们的落点，列出来免得被当成漏项。

| 本地路径 | 作用 | 与计划书的关系 | 本轮动作 |
| --- | --- | --- | --- |
| `参考实现/associate.py` | 两阶段关联，仿真用 | 节点 E 跟踪 | 沿用 |
| `参考实现/background.py` | MOG2 背景模型 | 节点 C 门控 | 沿用 |
| `参考实现/reed.py` | 磁簧开合解析 | 节点 J“抽屉、窗和门” | 沿用（不把开合写成已服药） |
| `参考实现/pinyin_backup.py` | 拼音候选（备用） | 节点 H 消歧的备用路径 | 沿用（`ask.py` 不调用） |
| `参考实现/config/botsort.yaml` | ByteTrack 之外的备选跟踪器配置 | 节点 E 备选 | 沿用（默认仍用 `bytetrack.yaml`） |
| `参考实现/yoloe-26n-seg.pt`、`参考实现/yolo26n.pt` | 检测权重 | 附录 A | 沿用（权重不进仓库；正式位置是 `工具/models/`） |

### 1.11 webapp/（本机只读可视化控制台；计划书没有这个目录）

计划书没有 Web 前端这一项（最终界面 Q-PE-5 未定）。本轮新增的控制台只为开发/排查时看库，**不是**计划书里的交付界面，也不改变任何验收判定。

| 计划书路径 | 计划书出处 | 本地路径 | 本轮动作 |
| --- | --- | --- | --- |
| （无计划书路径） | 第 16 章"隔离与残留检查"的排查需要 | `参考实现/webapp/server.py` | 新增（标准库 `http.server` 路由与控制台 CSP；`mode=ro` + `query_only=ON`；只绑 `127.0.0.1`/`localhost`；默认不出照片） |
| （无计划书路径） | — | `参考实现/webapp/console.py` | 新增（只读数据层：概览/事件/摄像头/白名单/证据/抓帧；RTSP 脱敏；占位抓帧 409） |
| （无计划书路径） | — | `参考实现/webapp/static/console.css`、`console.js`、`favicon.svg` | 新增（同源静态资源，无 CDN、无构建链；五个标签页与证据放大） |
| （无计划书路径） | — | `参考实现/webapp/__init__.py` | 新增（包标记，导入不启动服务） |
| （无计划书路径） | — | `参考实现/webapp/README.md` | 新增（启动、页面、接口、状态、安全、兼容性速查） |
| （无计划书路径） | — | `参考实现/checks/check_viewer.py` | 新增（26 项自检：控制台骨架与静态资源、JSON 接口、占位抓帧 409、白名单语义、非法参数、405、拒绝外部绑定、证据越界、只读、真实指纹不变） |
| （无计划书路径） | 第 14 章验收展示需要 | `参考实现/data/acceptance/viewer-shots/v2/console-*.png` | 新增（演示根 `viewer-shots/v2-demo/` 的截图，5 张 1440×1000；非真实家庭数据） |

- 控制台**不在** `checks/accept_v2.py` 的 13 条命令里（本轮未改总验收脚本的计数），由 `checks\check_viewer.py` 独立自检（26/26）。
- 页面与安全边界的说明见 `docs/VIEWER.md`；表结构语义与"查看器如何呈现各表"见 `docs/DATABASE.md`。

## 2. 本轮不搬家的理由

1. **验收命令按扁平路径写死。** `实施规格-v2.md` §2 和第 7 节把每条命令写成 `run_demo.py`、`ask.py`、`checks\check_memory_v2.py`，全部在 `参考实现/` 下执行；搬家要同时改代码、文档、验收命令三处，超出本轮“软件语义升级”的范围。
2. **模块之间是扁平导入。** 现有 23 个模块用 `import memory`、`from answer import ...` 互相引用；`说明/目录.md` 已写明“不要拆进子包，否则 `python ask.py` 会找不到模块”。搬进 `demo/`、`qa/` 会连带改全部 import 和入口脚本。
3. **本轮目标是 A0/A1/A2，搬家不改变语义，却会让证据前后不可比。** 拿 v1 的运行记录和搬家后的目录对照，会多出一层与结论无关的差异。
4. **只把新增文件放进新目录。** `checks/`、`tools/` 是本轮新文件，独立成目录不影响既有导入；既有文件一律不动位置。

## 3. 风险与缓解

| 风险 | 后果 | 缓解 |
| --- | --- | --- |
| 计划书里 `python demo/run_demo.py`、`python qa/ask.py` 这类命令直接复制会报“找不到文件” | 评审按计划书命令复跑会失败，被误判成实现缺失 | 本文件第 4 节逐条给本地路径；`说明/使用.md` 已按本表与 v2.1 命令重写 |
| 扁平根目录继续变长，本轮又新增 `isolation.py`、`positions.py`、`evidence.py`、`instances.py`、`vocab_ops.py` | 根目录现有 26 个扁平 `.py`，更难辨认（语音模块已进 `voice/` 包，不再占根目录） | 新模块只依赖标准库与 `memory` 层；`checks/` 内脚本只调用业务模块、不反向被导入 |
| `config/positions.yaml` 与数据库 `positions` 表两份位置真值 | 对不上时问答与检查各说一套 | `positions.sync_from_file`/`compare` 对账；`check_config.py` 与 `check_config_v2.py` 各查一次 |
| 路径映射写错，命令打到真实库 `data/memory.db` | 真库被测试数据污染，隔离证据失效 | 入口默认 `prepare_run()`，`assert_isolated` 拒绝真实路径，`checks/accept_v2.py` 跑前跑后核对哈希 |
| `说明/*.md` 仍是 v1（`harness.py` 清真实库、`conflict` 话术、按 72 h 删、清除命令直连真库） | 使用者照旧文档操作会破坏真实数据 | 第 6 节列为待改文档，不得引用旧命令作为验收 |
| 计划书 `experiments/`、`docs/compliance/`、`models/` 的目录在本地不存在（`voice/` 已在 v2.1 落成包） | 被当成“漏实现” | 第 6 节逐条写明未建原因与所属轮次（A3/A4/A5 或 Q5） |

## 4. 验收命令的本地路径

命令都在 `C:\Users\Lenovo\Desktop\项目\参考实现` 下执行，解释器为 `.\.venv\Scripts\python.exe`（3.13.10）。左列是 `实施规格-v2.md` §7 的命令，右列是对应的本地文件；**计划书原文的 `demo/`、`qa/` 前缀一律去掉**。

| 验收命令（本地） | 本地文件 | 覆盖的计划书内容 | 级别 |
| --- | --- | --- | --- |
| `.\.venv\Scripts\python.exe -m py_compile memory.py isolation.py positions.py` | `参考实现/memory.py`、`isolation.py`、`positions.py` | 节点 G、附录 C 表结构、第 16 章隔离 | A0 |
| `.\.venv\Scripts\python.exe checks\check_memory_v2.py` | `参考实现/checks/check_memory_v2.py` | 锁定表 表 38–44；`unseparated`；迁移可重复 | A1 |
| `.\.venv\Scripts\python.exe check_config.py --phase 1` | `参考实现/check_config.py` | 节点 A；附录 C；第 14 章第一步 | A1 |
| `.\.venv\Scripts\python.exe checks\check_config_v2.py` | `参考实现/checks/check_config_v2.py` | `sites.yaml` 双距离、`vocab.yaml` 叫法、`privacy.yaml` 不误判 | A1 |
| `.\.venv\Scripts\python.exe checks\check_vision_v2.py` | `参考实现/checks/check_vision_v2.py` | 节点 C、E、F；`unseparated` 与 `InstanceMap` | A1 |
| `.\.venv\Scripts\python.exe checks\check_qa_v2.py` | `参考实现/checks/check_qa_v2.py` | 节点 H、H2；书面问法回归 | A1 |
| `.\.venv\Scripts\python.exe run_demo.py` | `参考实现/run_demo.py` | 第 8、14 章；打印“演示通过” | A1 |
| `.\.venv\Scripts\python.exe run_h2.py` | `参考实现/run_h2.py` | 节点 H2；打印“向量召回通过” | A2 |
| `.\.venv\Scripts\python.exe harness.py` | `参考实现/harness.py` | 第 14 章操作顺序；合成线束 | A2 |
| `.\.venv\Scripts\python.exe replay_demo.py --reset` | `参考实现/replay_demo.py` | 第 14 章“仿真回放”；`ask.py --db` 配合 | A2 |
| `.\.venv\Scripts\python.exe checks\accept_v2.py` | `参考实现/checks/accept_v2.py` | 第 16 章隔离；写 `data/acceptance-logs/v2.1-<stamp>/summary.json`（13 条命令 + 4 条反向检查） | A2 |

### 4.1 v2.1 增补的验收命令（语音入口与 J 节点）

| 验收命令（本地） | 本地文件 | 覆盖的计划书内容 | 级别 |
| --- | --- | --- | --- |
| `.\.venv\Scripts\python.exe -m unittest discover -s voice -t .` | `参考实现/voice/test_voice.py` | 节点 I“纯测试”：假识别/假问答/假朗读/假时钟 | A1 |
| `.\.venv\Scripts\python.exe -m voice.acceptance fake` | `参考实现/voice/acceptance.py` | 节点 I 的会话用例（20 条，隔离库、仿真） | A1 |
| `.\.venv\Scripts\python.exe -m voice.acceptance session` | `参考实现/voice/acceptance.py` | 会话状态机用例（14 条：`request_id` 过期、打断、取消、设备断开） | A1 |
| `.\.venv\Scripts\python.exe -m voice.acceptance preflight` | `参考实现/voice/acceptance.py` | 第 12 章预检查；14 项 pass + 1 项 pending（USB/脚踏 Q-I-02），**退出 0** | 预检查 |
| `.\.venv\Scripts\python.exe voice\console.py --trace` 或 `-m voice.console --trace` | `参考实现/voice/console.py` | 节点 I 假设备轨迹（不加载模型、不连库） | A1 |
| `.\.venv\Scripts\python.exe checks\check_memory_j.py` | `参考实现/checks/check_memory_j.py` | 节点 J：`open_close_events` 追加语义、服药只认 `self_report` | A1 |
| `.\.venv\Scripts\python.exe checks\check_proposer.py` | `参考实现/checks/check_proposer.py` | 节点 B 细位置提出程序（假提出器；Q-V-01/02/04 未定） | A1 |

**不在本轮、也不该出现在验收记录里的命令**（对应 A3–A5 或未定项）：`run_camera.py <cam_id>` 真机跑（第 14 章第三步）、`python ..\实验\run_experiment.py`（v1 文档里的实验入口）、`voice.acceptance` 的 `human`/`tv`（记 `not_run`、退出 3）与 `compare --execute`（Q-I-03 未定，未执行），以及任何直接指向 `data/memory.db` 或 `data/evidence/` 的写入/清除命令。

### 4.2 抽帧工具的自检命令（A3 准备用，本轮只做离线自测）

| 验收命令（本地） | 本地文件 | 覆盖的计划书内容 | 级别 |
| --- | --- | --- | --- |
| `.\.venv\Scripts\python.exe -m py_compile capture\grab.py checks\check_grab.py` | `参考实现/capture/grab.py`、`参考实现/checks/check_grab.py` | 第 14 章第二步抽帧；节点 B | A0 |
| `.\.venv\Scripts\python.exe checks\check_grab.py` | `参考实现/checks/check_grab.py` | `capture/grab.py` 的 22 项自检（成功抽帧、JSON 字段、退出码 1/2、拒写真实证据、静态检查、真实指纹不变） | A1（离线） |
| `.\.venv\Scripts\python.exe capture\grab.py --help` | `参考实现/capture/grab.py` | 参数表 `--url/--out/--timeout/--json` | 参数核对 |

- 真实抽帧（`capture\grab.py --url <RTSP> --out <本地 JPG>`）属 **A3**，本轮没有摄像头、没有执行；自检只证明代码路径正确，不证明拉流可用。
- 抽帧工具**不在** `checks/accept_v2.py` 的 13 条命令里（本轮未改总验收脚本的计数）；它由 `checks/check_grab.py` 独立自检，并写 `data/acceptance/grab-check-*` 后在跑前跑后比对真实 `data/memory.db` 与 `data/evidence/` 指纹。
- 拿到摄像头后的完整步骤（抽帧、实拍标定、`--phase 2` 闸门、20 次动作记录）见 `docs/A3-READY.md`。

### 4.3 只读可视化控制台的命令（开发/排查用，不计入验收级别）

| 命令（本地） | 本地文件 | 用途 |
| --- | --- | --- |
| `.\.venv\Scripts\python.exe webapp\server.py --help` | `参考实现/webapp/server.py` | 参数表 `--db/--port/--host/--evidence/--root/--evidence-root`（退出 0） |
| `.\.venv\Scripts\python.exe webapp\server.py --db data\memory.db --port 8765` | `参考实现/webapp/server.py` | 起本机只读控制台（`http://127.0.0.1:8765/`）；`Ctrl+C` 停 |
| `.\.venv\Scripts\python.exe webapp\server.py --db data\memory.db --port 8765 --evidence` | `参考实现/webapp/server.py` | 同上，另开 `/evidence` 单张照片与历史缩略图（默认 403） |
| `.\.venv\Scripts\python.exe webapp\server.py --db data\acceptance\viewer-shots\v2-demo\data\memory.db --root data\acceptance\viewer-shots\v2-demo --port 8765 --evidence` | `参考实现/webapp/server.py` | 用演示根起控制台（截图复现用，不碰真实库） |
| `.\.venv\Scripts\python.exe checks\check_viewer.py` | `参考实现/checks/check_viewer.py` | 26 项自检；末行 `查看器自检：26/26 通过`，退出 0 |

- 控制台只读、只绑回环地址、默认不出照片、RTSP 脱敏；它不是最终老人界面（Q-PE-5），也不含来请（Q-V-04）与细位置界面确认（Q-V-02）。
- 它**不在** `checks/accept_v2.py` 的 13 条命令里（未改总验收计数）；页面与快捷键见 `docs/VIEWER.md`，表结构见 `docs/DATABASE.md`。

## 5. 规格与计划书不一致之处（按规格落地，不擅自改计划书）

1. **`pixel_budget.py` 的位置**：计划书节点 A 写 `config/pixel_budget.py`，实施规格 §2 写 `common/pixel_budget.py`；本地只有 `参考实现/pixel_budget.py`。三处指同一模块，以本地为准，不改计划书原文。
2. **状态机与门控的目录**：计划书同时出现 `state_machine/state_machine.py`、`capture/state_machine.py`、`gating/trigger.py`、`capture/trigger.py`；本地是 `state_machine.py`、`trigger.py`（扁平）。
3. **检查脚本**：`checks/*.py` 是实施规格新增的验收入口，计划书原文没有这些路径（计划书用 `demo/run_demo.py` 与各章点名命令）。这些脚本只作本轮 A0–A2 证据，不改写计划书结论。
4. **`qa/regress_questions.py`**：计划书建议的书面回归脚本，本轮并入 `checks/check_qa_v2.py`，不另建文件。
5. **位置文件**：`config/positions.yaml` 与数据库 `positions` 表并存（计划书附录 C 要求对得上），本地按实施规格新增文件而不改 `sites.yaml` 结构。
6. **语音包结构**：计划书写单文件 `voice/voice.py` 与 `voice/acceptance_cases.json`；本地落成 `参考实现/voice/` 包（13 个模块 + `prompts.yaml`），并保留 `voice/acceptance_cases.json` 用例目录（preflight/fake/session/compare/human/tv 分组），由 `voice/acceptance.py` 读取。包结构不改变计划书对行为的描述。
7. **节点 J 的落点**：计划书把磁簧开合写进“抽屉、窗和门”这类行为描述，没有点名文件；本地把 `accept_reed` 与用药五个函数放进 `参考实现/memory.py`，自检脚本放 `参考实现/checks/check_memory_j.py`。
8. **`webapp/` 是本轮新增、计划书没有**：计划书没有 Web 前端条目（最终界面 Q-PE-5 未定），`参考实现/webapp/` 只是本机只读排查页；它不改任何 A0–A5 判定，也不代表界面已定。

## 6. 明确未建、未做（不得写成已通过）

| 项 | 计划书位置 | 现状 | 归入 |
| --- | --- | --- | --- |
| `voice/acceptance_cases.json` | 第 12 章 | 已建（preflight 15、fake 20、session 14、compare 5、human/tv 各 20 条），由 `voice/acceptance.py` 读取 | 已落位 |
| `voice.acceptance human/tv`、`compare --execute`、真人 20 轮、出声时限 2.0 s、电视混响、USB 按钮 | 第 12 章；Q-I-02/03/05 | 未做；`human`/`tv` 记 `not_run`（退出 3），`compare` 未执行；USB/脚踏在 `preflight` 里记 pending | A3/A4，本轮不做；见 `docs/VOICE.md` 第 8 节 |
| `capture/grab.py`（抽帧工具本体）、`demo/privacy_audit.py` | 节点 B、第 16 章 | 抽帧工具**已建**（`参考实现/capture/grab.py`，离线自检 22/22，未连真实 RTSP）；`privacy_audit.py` 未建 | 抽帧属 A3 准备，工具就绪不等于 A3 通过；`privacy_audit.py` 待实现 |
| `capture` 的子码流宽高字段 | 节点 B“双码流” | `sites.yaml` 只有 `width`/`height`（主码流），没有子码流宽高字段；运行时触发面积用实际帧尺寸 | 配置缺口，属 Q7 未定；见 `docs/A3-READY.md` 第 2 节 |
| `experiments/time_yoloe_imgsz.py`、`experiments/results/node-I/` | 节点 D；第 12 章 | 未建 | 本轮不测、不留语音证据 |
| `docs/compliance/`、`docs/weights.md` | 第 16 章；附录 A | 未建 | Q5 伦理未裁定；权重说明本轮不改 |
| `measured_px_far` 数值 | 节点 A；第 14 章第一步 | 本轮不填，检查第 1 阶段不因缺它失败 | 实拍属 A3，本轮不做 |
| 真机单路、三路 24 h、夜间红外、VLM 核对、云端语音、加密、自动登录 | 第 14 章 A3–A5；Q-V-*、Q-PE-* | 未做 | 不得写成已通过 |
| 最终老人界面 / 查看入口、来请、照片墙、登录权限、编辑位置 | 第 12、16 章；Q-PE-5、Q-V-04、Q-V-02 | 未做。`参考实现/webapp/` 只是本机只读可视化控制台（自检 26/26、T24 pass），五个标签页都是只读展示，没有登录、没有编辑、默认不出照片，三路摄像头为占位、抓帧返回 409 | 控制台 ≠ 最终界面；见 `docs/VIEWER.md` 第 9 节 |
| `说明/*.md` 的 v2.1 同步 | 第 14 章文档要求；节点 I | 已按 v2/v2.1 重写（`说明/读我.md`、`目录.md`、`使用.md`、`配置.md`） | 语音入口细节见 `docs/VOICE.md`；不得把未做项当已通过 |

## 7. 核对方式

- 计划书原文快照：根目录 `项目说明书.md`（872 段、49 表，从同名 docx 逐段逐表导出）。
- 本表逐项对照 `计划书-锁定表.md` 的 16 张表号（锁定表表号 = `项目说明书.md` 表号 − 1，例如锁定表 表 36“位置信息文件与数据库”对应 `项目说明书.md` 表 37）。
- 验收命令清单与 `实施规格-v2.md` §7 一致；路径与 `参考实现/` 现有文件名一致（新增文件按第 1 节的责任人与实施规格 §4 落地）。