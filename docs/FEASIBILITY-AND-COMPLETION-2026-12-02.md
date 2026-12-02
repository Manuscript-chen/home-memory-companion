# 项目可行性监管评估与完整软件实现报告（2026-12-02）

- **项目名称**：家庭视觉记忆与语音陪伴系统（v2 / v2.1 软件语义）
- **评估与实施日期**：2026-12-02（Asia/Shanghai）
- **仓库目录结构**：GitHub 仓库按计划书节点分目录（`config/`、`capture/`、`gating/`、`tracking/`、`state_machine/`、`memory/`、`qa/`、`voice/`、`reminders/`、`demo/`、`tools/`、`experiments/`、`webapp/`、`checks/`、`common/`），与本地平铺开发目录（`参考实现/`）保持代码逻辑一致
- **红线遵守情况**：未触碰本机真实 `data/memory.db`（sha256 `9e497aa769b9f1ed8382e5ae98776ca343749a87465154e89b0d1f060c37b646`）、未触碰本机真实 `data/evidence/`（4 张 v1 图片 + `.gitkeep`）、未提交任何运行时数据或模型权重；未代定任何待用户裁定事项（`Q-DEL-1`、`Q10`、`Q-V-04`、`Q-MEM-3/4/6/9`、`Q-I-02/03/05`、`Q-V-01/02/03`、`Q-PE-1..5`、`Q8` 执行）；未把软件/仿真结果写成 A3–A5 真机通过。

---

## 一、总体可行性结论（监管评估）

> **一句话结论**：
> **软件与架构层面可行（已补齐全部可落地的锁定软件能力，离线/仿真自检全绿）**；但**从软件原型走向真机落地（A3–A5）当前存在 4 个必须正视的硬性工程/物理瓶颈与 1 批待用户拍板的治理项**——其中**最远处光学像素预算**在现有配置几何下**数学上不可通过 32 px 门槛**，必须在采购/架设摄像头前修正方案。

| 维度 | 可行性评级 | 核心证据（本机实测 / 公式复算） | 能否仅靠软件解决 |
| --- | --- | --- | --- |
| **1. 软件语义、双列记忆、状态机与隔离** | **高（已就绪）** | 全部模块检查、第 10 章四类对话、照片核对回退、类别级兜底、指定删除/自动遗忘、G-08 清库防旧批写回、隐私盘点全部跑通 | 是（本轮已完成） |
| **2. 光学成像与 32 px 远端门槛（节点 A）** | **高风险（当前几何不可行）** | 按 `sites.yaml`（2560×1440、FOV 60°）：`cam_entry/keys` 在 1.5 m 远端仅 **14.78 px**（32 px 上限距离仅 **0.693 m** @ imgsz 1280，原图无缩放上限 **1.386 m**）；`cam_coffee/glasses_case` 与 `cam_dining/medicine_box` 在 2.0 m 远端仅 **13.86 px**（上限 **0.866 m** @ imgsz 640） | **否**（须调整镜头 FOV/距离，或加 ROI/切片检测） |
| **3. GPU/CUDA 与 YOLOE 开放词汇前向（节点 D）** | **中（前置缺件，需补齐）** | 本机硬件为 **RTX 5070 Laptop GPU（8 GB VRAM）**、驱动 **573.24**（CUDA 12.8），但当前虚拟环境是 **Python 3.13.10 + `torch 2.15.0+cpu`（CUDA=False）**；且本机**缺少 `mobileclip2_b.ts` 与 CLIP 编码依赖**，YOLOE 开放词汇前向从未离线跑通过 | **部分**（须按 Q8 装 GPU torch 并离线补齐 `mobileclip2_b.ts`） |
| **4. 离线中文语音识别准确率（节点 I）** | **中低（需升级 ASR 模型）** | 既有合成回环实验 `paraformer` 仅 **13/20（65%）** 正确进入物品 ID（含 1 例误配成错误物品），`--text "钥匙在哪"` 误听为“那要”；`sherpa-onnx 2.0.1` 的 `paraformer` **不支持热词偏置**，`zipformer-zh-14m` 声学更弱；距离 **≥19/20（95%）** 与 **≤2.0 s 声学出声**门槛差距明显 | **部分**（须换更大参数量支持热词的离线 transducer + 接物理按钮 Q-I-02 + 真人实测） |
| **5. 12:12 删除与治理闸门（Q-DEL-1 / Q10 / Q5）** | **待用户裁定** | `Q-DEL-1` 明确规定“用户未定以前不写成代码”，导致 `run_demo.py` 按 11-30 审计口径固定返回退出码 2、`accept_v2.py` 无法全绿；另有 17+ 项开放裁定及 A5 伦理机构待定 | 需用户裁定后即可落地代码 |
| **6. 硬件安装、24 h 夜间与住宅试点（A3–A5）** | **受外部条件约束** | 无真实 RTSP 摄像头（占位 `USER:PASS`）、无实拍 `measured_px_far`、无 USB/脚踏按钮、无 24 h / 夜间红外数据、无伦理批件 | **否**（须本机接真机与合规审批） |

---

## 二、核心可行性瓶颈与具体破局建议

### 瓶颈 1（最严重）：v2 扩区后的远端像素预算数学上无法通过 `≥ 32 px`

按 `config/pixel_budget.py`（letterbox 等比缩放）对当前 `config/sites.yaml` 三路配置的复算结果：

| 摄像头 | 物品（短边） | `imgsz` | 近端距离 → 像素 | 远端距离 → 像素 | 当前 `imgsz` 达 32 px 的最大距离 | 原图 2560 无缩放达 32 px 的最大距离 |
| --- | --- | ---: | --- | --- | ---: | ---: |
| `cam_entry` | `keys`（2.0 cm） | 1280 | 0.5 m → **44.34 px** ✅ | 1.5 m → **14.78 px** ❌ | **0.693 m** | **1.386 m** |
| `cam_coffee` | `glasses_case`（5.0 cm） | 640 | 0.8 m → **34.64 px** ✅ | 2.0 m → **13.86 px** ❌ | **0.866 m** | **3.464 m** |
| `cam_dining` | `medicine_box`（5.0 cm） | 640 | 0.8 m → **34.64 px** ✅ | 2.0 m → **13.86 px** ❌ | **0.866 m** | **3.464 m** |

**根因**：v1 实验只拍 0.6–0.8 m 固定小垫子（34.6–37.0 px）；v2 改成“房间上方角落覆盖 1.5–2.0 m 片区”后，视场地面宽度扩大 2.5 倍，短边像素同步跌破 15 px，实拍无论如何都不可能过 `--phase 2` 的 32 px 闸门。

**可行破局方案**：
1. **客厅/餐厅（5 cm 中件）**：在 2560×1440 主码流下原图短边在 2.0 m 处约 **55.4 px**（足够！），瓶颈只是 `imgsz=640` 缩得太小。将 `imgsz` 提到 1280（27.7 px，仍差 15%），或采用 **主码流静态 ROI 裁剪 / 2×2 切片推理**（每片 1280×720 输入 640/1280，远端可达 **≥ 40 px**），即可在不换镜头的前提下过 32 px！
2. **玄关钥匙（2 cm 小件）**：60° 广角镜头在 1.5 m 处连 2560 原图短边都只有 **29.56 px < 32 px**。必须在硬件上择一调整：① 缩短玄关最远距离至 `≤ 1.3 m` 并配合 ROI/切片（或 `≤ 0.69 m` 常规缩放）；② 选用更窄焦距/长焦镜头（如 30°–40° FOV）；③ 升级 4K（3840×2160）摄像头 + ROI 裁剪。

### 瓶颈 2：YOLOE 开放词汇前向尚未跑通 + PyTorch 为 CPU 版

- `nvidia-smi` 显示本机具备 **RTX 5070 Laptop GPU（8151 MiB VRAM，空闲 ~6.5 GB）**、驱动 **573.24**（支持 CUDA 12.8），硬件算力充裕。
- 但当前 `.venv` 为 Python 3.13.10 + `torch 2.15.0+cpu`（`CUDA=False`），且缺少 `mobileclip2_b.ts` 与 CLIP 编码代码。
- **额外发现的隐藏代码 Bug（本轮已修复）**：`run_camera.py` 原来向 `model.track(...)` 硬传 `conf=0.25`，覆盖了 Ultralytics 默认的 `conf=0.1`，导致 ByteTrack 第二阶段低分续轨（`0.1–0.25`）在真机运行时会被 NMS 提前杀掉！
- **破局步骤**：用户发话开始 Q8（升级驱动至 ≥580 并改建 Python 3.12 + GPU torch `cu132`，或先用现有 573.24 驱动测试 `cu128`）→ 在有网环境下下载 `mobileclip2_b.ts` 到本机并跑通 `experiments/time_yoloe_imgsz.py` 验证前向耗时（≤ 0.1 s 才开 10 fps，否则稳在 5 fps + 已实现的类别级速度兜底）。

### 瓶颈 3：离线中文 ASR 准确率不足以达标 19/20

- `paraformer-zh-en`（int8）在 `sherpa-onnx 2.0.1` 下不支持热词偏置，干净合成回环仅 13/20；`zipformer-zh-14m` 模型过小更差。
- **破局步骤**：在 Q-I-03 对照中引入更大参数量、支持热词偏置的离线中文 Transducer（如更大规模 sherpa-onnx streaming/offline Zipformer-zh 或 SenseVoice-zh + 词表后处理校验），并确定老人物理按钮（Q-I-02）后做真人 20 轮与声学出声时限（≤ 2.0 s）实测。

---

## 三、本轮已完成的软件实现与修复清单

严格在**已锁定计划范围**内，补齐了此前所有未实现的软件模块、缺陷、工具脚本、伦理草稿与回归测试（零触碰真实数据、零代定未决项）：

| 类别 | 文件 | 完成内容 |
| --- | --- | --- |
| **照片核对与无“该时刻”改造（第 10 章 / L-27）** | [qa/answer.py](../qa/answer.py) | 新增 `EvidenceResolution` 与 `resolve_evidence(object_id, state, conn=...)`：校验相对路径安全与目录边界（防 `..`/绝对路径/符号链接逃逸），核对磁盘文件存在与事件 `ts`（绝不从文件名解析），当前图缺失时按 `events.id DESC` 回退到最近仍在的视觉 `placed` 照片并取其自身 `ts`；彻底移除写死的 `"请查看该时刻保存的照片。"`，低分无图改用 `NO_PHOTO_TEMP`（标注 Q-MEM-4 未定），`occluded` 仅在找到仍在照片时补报照片时间。 |
| **四类对话入口与待确认状态机（第 9、10 章）** | [qa/dialog.py](../qa/dialog.py)（新增）、[qa/ask.py](../qa/ask.py) | 实现完整四类路由（`query` / `statement` / `alias` / `medication`）与内存态 `DialogSession`：① 拿不准一律归 `query` 只读不写库，“药盒在哪”走位置查询；② 陈述先复述待确认（`agreed=0` 仅写 `speech_confirms`，`agreed=1` 只写述列不动视觉与证据路径；拒收词表外物品与未裁定的 `occluded`）；③ 叫法学习/撤回先确认再调 `vocab_ops` 双写，不改标准名与检测名单；④ 用药追问缺药名/医嘱/时间点任一项不入库，三项齐全并确认后入 `medication_watchlist`，已服只认 `self_report`；取消/重按/新轮自动丢弃未确认项。四类均不调用细位置提出程序。 |
| **视觉与跟踪修复（节点 D / E）** | [demo/run_camera.py](../demo/run_camera.py)、[state_machine/state_machine.py](../state_machine/state_machine.py) | ① 修复 `run_camera.py` 向 `model.track()` 误传 `conf=0.25` 导致 ByteTrack 二阶段失效的 Bug，改为传 `track_low_conf`（0.1），保留回退 `model.predict(conf=0.25)`；② 支持计划书第 14 章 `--main-always` 开关；③ 预载嵌入模型前检查 `vec_memory.recall_enabled()`；④ 在 `state_machine.py` 新增纯函数 `category_velocity_fallback` 并在 `update_tracks(..., category_fallback=...)` 接入节点 E 类别级速度兜底（仅断号且速度 ≥ 0.15 时输出 `removed`，编号连续绝不触发）。 |
| **记忆层增强与安全加固（第 9、16 章 / G-08）** | [memory/memory.py](../memory/memory.py)、[common/isolation.py](../common/isolation.py) | ① `memory.now_ts()` 显式采用 `ZoneInfo("Asia/Shanghai")` 墙上时钟；② 新增 `delete_event_user_specified()`（只删单条、命中当前状态须二次确认、写 `event_deletions` `reason='user_specified'`）与 `auto_forget_events()`（强制 `confirmed_policy=True` + 隔离守卫、保留当前状态与用药清单、写 `reason='auto_forget'`）；③ 用 SQLite `PRAGMA user_version` 实现 `get_clear_epoch()` / `StaleBatchError`（G-08 清除后拒绝旧批事件写回，且同时清隔离目录下的 `.wav` / `voice_roundtrip.db*`）；④ 修复 `isolation.py` 在 `%TEMP%` 退回仓库根时将 `ROOT/foo.db` 误判为隔离路径的缺陷。 |
| **缺失工具与离线说明（第 14、16 章 / 附录 A）** | [demo/privacy_audit.py](../demo/privacy_audit.py)（新增）、[experiments/time_yoloe_imgsz.py](../experiments/time_yoloe_imgsz.py)（新增）、[docs/weights.md](weights.md) | 实现 24 h 磁盘无视频与出户连接只读盘点脚本、YOLOE 单帧前向耗时与 CUDA/显存自检脚本（当前 CPU torch/缺 `mobileclip2_b.ts` 时如实阻塞返回 2），以及附录 A 离线权重与缺件清单。 |
| **伦理合规草稿（第 16 章 / Q5）** | [docs/compliance/](compliance/README.md)（新增 8 份） | 按第 16 章清单起稿数据保存说明、老人通俗口述版知情同意书、退出与清除流程、紧急联系与事件报告规程、纳入/排除标准、开发者家庭记录表模板、2 户 14 天试点记录表模板（全部标明草稿、机构待定、未提交未批准）。 |
| **全量计划书回归自检（表 19 / 表 20）** | [checks/check_regress_plan.py](../checks/check_regress_plan.py)（新增）、[demo/run_demo.py](../demo/run_demo.py) | 新增 13 项软件/仿真回归覆盖 `L-22/23/23-fallback/24/25/27`、四类对话、`event_deletions`、`G-08`、`isolation` 加固、`run_camera` 静态核对、隐私盘点与 YOLOE 阻塞闸门；同步更新 `run_demo.py` 中已过时的 `"请查看该时刻保存的照片。"` 断言。 |

---

## 四、本轮复跑实测验证证据（2026-12-02）

全部测试使用 Python 3.13.10 虚拟环境于隔离库运行（本地平铺版与 GitHub 节点目录版均已复跑通过）：

| 验证命令 | 退出码 | 结果摘要 |
| --- | ---: | --- |
| `py_compile`（11 个改动/新增核心模块） | 0 | 全部编译通过 |
| `checks\check_regress_plan.py` | 0 | **13/13 通过**（L-22/23/23-fallback/24/25/27、四类对话、指定删除/自动遗忘、G-08、隔离加固、`run_camera`、隐私盘点、YOLOE 阻塞闸门、真实数据未动） |
| `checks\check_memory_v2.py` | 0 | **13/13 通过** |
| `checks\check_config_v2.py` | 0 | **19/19 通过**（phase 1 0 失败；phase 2 缺实拍 `measured_px_far` 按预期失败） |
| `checks\check_vision_v2.py` | 0 | **37/37 通过** |
| `checks\check_qa_v2.py` | 0 | **10/10 通过** |
| `checks\check_memory_j.py` | 0 | **8/8 通过** |
| `checks\check_proposer.py` | 0 | **45/45 通过** |
| `checks\check_grab.py` | 0 | **22/22 通过** |
| `python -m unittest discover -s voice -t .` | 0 | **38/38 OK** |
| `demo\privacy_audit.py --skip-network` | 0 | 工作与数据目录视频容器文件数 **0** |
| `experiments\time_yoloe_imgsz.py` | 2（预期） | 如实报告阻塞：CPU torch（`CUDA=False`）+ 缺 `mobileclip2_b.ts` |
| `run_demo.py` | 2（预期） | 11 节断言 **0 失败**；因 Q-DEL-1 未定、12:12 删除按规定未写成代码而返回退出码 2 |
| `checks\accept_v2.py`（日志 `v2.1-20261202-151250`） | 1（预期） | 除 `run_demo`（exit 2，因 Q-DEL-1 未定）外，其余 12 条正向命令全 0、4 条隔离反向检查全 2、真实库与证据 6 文件 SHA256 全一致 |
| 真实数据 SHA256 独立复核 | 0 | `data/memory.db` 仍为 `9e497aa769b9f1ed8382e5ae98776ca343749a87465154e89b0d1f060c37b646`，`data/evidence/` 仍为 4 张 v1 图 + `.gitkeep` |

> 注：`checks/check_viewer.py` 在当前受限终端沙箱中因禁止回环端口连接（`WinError 10013`）未能跑完 HTTP 用例（静态编译、CLI 守卫、真实指纹 3 项通过）；未改动 `webapp/` 任何代码，本机常规终端可按既有 `26/26` 口径复跑。

---

## 五、推进到最终交付（A3–A5）需您裁定的关键决策清单

目前全部**不依赖硬件、不越权代定**的软件实现已收口。若要继续推进下一阶段（实现 12:12 自动删除、让 `run_demo.py` / `accept_v2.py` 全绿退出 0、并打通真机 A3），需要您确认以下关键事项：

1. **Q-DEL-1（最高优先级，直接解锁 `run_demo` 退出 0）**：12:12 被替换旧视觉事件与旧照片满 72 小时删除的日志与 `reason` 填法——选 **甲**（扩展 `event_deletions.reason` 新增第 3 种取值）、**乙**（另建独立删除日志，不写进 `event_deletions`）还是 **丙**（写入 `event_deletions` 且 `reason='auto_forget'`）？
2. **光学像素破局方案（解锁 A3 `--phase 2`）**：面对 1.5–2.0 m 远端像素仅 13.86–14.78 px < 32 px，您倾向 **方案 A**（代码侧增加主码流 ROI 裁剪 / 2×2 切片检测，并缩小钥匙覆盖距至 ≤ 1.3 m）、**方案 B**（调整安装距离/换窄焦镜头或 4K 摄像头），还是 **方案 C**（二者结合）？
3. **Q8 算力与离线模型（解锁节点 D 真机前向）**：是否同意现在在本机执行 NVIDIA 驱动升级至 ≥580 + 重建 Python 3.12 GPU 环境（`torch+cu132`），并联网获取 `mobileclip2_b.ts`？
4. **ASR 识别器与物理按钮（Q-I-02 / Q-I-03 / Q-I-05）**：是否引入更大参数量支持热词的离线中文 transducer 做对比测试？老人按钮选 USB 大按钮、脚踏还是先用开发键盘？
5. **仓库布局与 GitHub 同步（Q4）**：继续保持本地 `参考实现/` 扁平结构，还是重排成 GitHub `main`（PR #1）的 `demo/ qa/ memory/ capture/ gating/` 子包布局并提交？
6. **其余治理项**：`Q10`（整库清除触发与范围）、`Q-V-04`（多张放下图时“来请”选图规则）、`Q-MEM-3/4/6/9`、`Q-PE-1..5`、`Q5`（伦理审查机构名称）。
