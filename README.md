# 家庭视觉记忆与语音陪伴系统（v2 / v2.1 软件语义）

固定摄像头只记录白名单物品的放下、拿走、被挡住，以及“两件同类分不开（`unseparated`）”状态；老人按下按键，用语音问“我的钥匙放哪了”，系统读库填模板句回答。原始视频不保留；位置来自安装时写进 YAML 的槽位，不由模型编造地点；视觉记忆与口述记忆分列保存、互不覆盖；到点要做的事和用药清单另记一笔，服药完成只认本人确认（`self_report`），不从画面或磁簧开合推断。

> **验收口径**：本仓库当前已完成 **A0（编译）、A1（无摄像头演示与线束）、A2（仿真回放与离线回归）** 的软件语义实现与隔离验证。**A3（真机单路）、A4（三路 + 24 小时 + 夜间）、A5（2 户 14 天住宅试点）均未执行**，不得写成已通过。详细可行性评估与待用户裁定项见 [docs/FEASIBILITY-AND-COMPLETION-2026-12-02.md](docs/FEASIBILITY-AND-COMPLETION-2026-12-02.md)。

## 目录对应计划书的哪一节

几个人可以分头改不同目录。配置 YAML 全项目共用，改之前先说一声。

| 目录 | 计划书节点 | 主要文件与职责 |
| --- | --- | --- |
| `config/` | A 槽位与词表 | `sites.yaml`、`vocab.yaml`、`positions.yaml`、`privacy.yaml`、`bytetrack.yaml`、`recall.yaml`、`voice.yaml`、`check_config.py`、`pixel_budget.py` |
| `capture/` | B 双码流采集 | `streams.py`（`MainWindow` 最短 4.0 s 自 `first_main` 起、尾巴 3.0 s、冷却 2.0 s）、`grab.py`（离线抽帧工具） |
| `gating/` | C 运动门控 | `background.py`（MOG2/KNN）、`trigger.py`（进入/退出/冷却/亮度冻结四条规则） |
| `detection/` | D 白名单检测 | 说明文档；YOLOE-26n 文本提示检测调用在 `demo/run_camera.py` |
| `tracking/` | E 跟踪 | `associate.py`（`SimByteTrack`，`fuse_score` 缺省关）、`instances.py`（`InstanceMap`） |
| `state_machine/` | F 状态机 | `state_machine.py`（`placed`/`removed`/`occluded`/`unseparated` + 类别级速度兜底 `category_velocity_fallback`） |
| `memory/` | G 双表记忆 | `memory.py`（复合主键 `(object_id, instance_id)`、视觉/口述分列、口述确认、叫法变更、用药清单、磁簧只追加、指定删除/自动遗忘、G-08 清库代次防旧批写回）、`positions.py`、`evidence.py` |
| `qa/` | H / H2 消歧与问答 | `answer.py`（含 `resolve_evidence` 照片存在核对与回退，无“该时刻”）、`dialog.py`（第 10 章四类对话路由与待确认机）、`ask.py`、`vec_memory.py`、`vocab_ops.py` |
| `voice/` | I 语音入口（包） | `voice.py`、`voice_gate.py`、`voice_session.py`（6 态状态机 + `request_id` 三处核对 + 打断）、`asr.py`、`tts.py`、`input_adapter.py`、`console.py`、`acceptance.py`、`test_voice.py` |
| `reminders/` | 到点提醒与节点 J | `remind.py`（隔离路径守卫、`self_report` 确认）、`reed.py` |
| `demo/` | 演示、真机与审计 | `run_demo.py`、`run_h2.py`、`harness.py`、`replay_demo.py`、`run_camera.py`、`propose_fine_location.py`、`privacy_audit.py` |
| `tools/` | 标定与外部工具 | `calibrate_pixels.py`（`--write` 写入 `measured_px_far`）、go2rtc 备忘 |
| `experiments/` | 计时与闭集对照 | `time_yoloe_imgsz.py`（CUDA / 显存 / 单帧前向计时自检）与闭集对照脚本 |
| `webapp/` | 本机只读控制台（包） | 标准库只读 Web 查看器（开发/排查用，非最终老人界面 Q-PE-5） |
| `checks/` | 隔离验收脚本 | `check_memory_v2.py`、`check_config_v2.py`、`check_vision_v2.py`、`check_qa_v2.py`、`check_memory_j.py`、`check_proposer.py`、`check_grab.py`、`check_viewer.py`、`check_regress_plan.py`、`accept_v2.py` |
| `common/` | 路径与隔离守卫 | `paths.py`、`nodepath.py`、`isolation.py`、`accept_paths.py` |
| `docs/` | 规格、验收与合规 | 可行性报告、实施规格、锁定表、验收报告、A3 准备清单、数据库/查看器/语音说明、离线权重说明、`docs/compliance/` 伦理草稿（机构待定） |
| `assets/` | 占位图 | `offline.jpg`，回放演示用，不是拍摄画面 |
| `models/` | 本机模型目录 | 不进 Git，见 [docs/weights.md](docs/weights.md) |
| `data/` | 运行时库与证据 | 不进 Git；测试与验收只写 `data/acceptance/` 隔离目录 |

各目录里的 `README.md` 写了对应节点的输入输出和常用命令。看某文件重构前的旧历史：

```bash
git log --follow -- qa/answer.py
```

## 环境

用 Python **3.11、3.12 或 3.13**（按计划书，GPU 阶段推荐 **3.12**）。不要和 Home Assistant 2026.3 的 Python 3.14 装在同一个环境里。

```bash
python -m venv .venv
```

Windows：

```bat
.venv\Scripts\activate
```

macOS / Linux：

```bash
source .venv/bin/activate
```

然后：

```bash
python -m pip install -r requirements.txt
```

`requirements.txt` 里 `sherpa-onnx` 按计划书固定为 `2.0.1`。权重、语音模型和 go2rtc 下载位置见 [docs/weights.md](docs/weights.md) 和 [tools/README.md](tools/README.md)。

`config/sites.yaml` 里的 `USER:PASS` 是占位账号；第 1 阶段配置与离线验收可直接运行，接真机摄像头前改成现场账号后再执行 `--phase 2`。

## 常用命令与隔离验收（在仓库根目录执行）

```bash
python config/check_config.py --phase 1          # 第 1 阶段配置与双距离公式复算（应退出 0）
python config/check_config.py --phase 2          # 缺实拍 measured_px_far 时应退出 1（预期拦截）
python checks/check_regress_plan.py              # 计划书表 19/20 回归自检（13/13，隔离库）
python checks/check_memory_v2.py                 # 记忆库 v2 语义与迁移自检（13/13）
python checks/check_config_v2.py                 # 两阶段配置检查自检（19/19）
python checks/check_vision_v2.py                 # 状态机、证据命名、双码流自检（37/37）
python checks/check_qa_v2.py                     # 多分记、细位置、叫法、H2 开关自检（10/10）
python checks/check_memory_j.py                  # 节点 J 磁簧只追加与服药 self_report 自检（8/8）
python checks/check_proposer.py                  # 细位置提出程序自检（45/45，不加载 VLM）
python checks/check_grab.py                      # 抽帧工具离线自检（22/22，不连真实 RTSP）
python -m unittest discover -s voice -t .        # 语音纯测试（38/38）
python demo/privacy_audit.py --skip-network      # 磁盘无视频容器文件只读盘点
python experiments/time_yoloe_imgsz.py           # CUDA / 显存 / YOLOE 前向自检
python demo/run_demo.py                          # 软件断言全过，但因 Q-DEL-1 未定按设计返回退出码 2
python checks/accept_v2.py                       # v2.1 总验收套件（写 data/acceptance-logs/）
```

## 隔离与数据安全红线

- **绝不提交** `data/`、`*.db*`、证据 `.jpg`、`webapp/screenshots/`、模型权重（`*.pt`/`*.onnx`/`*.safetensors`/`mobileclip*.ts`）、音频 `*.wav`、打包产物（`dist/`/`build/`/`*.exe`/`*.zip`）及真实 RTSP 账号密码（`config/sites.yaml` 只保留 `USER:PASS` 占位）。
- 所有测试、演示、回放与验收脚本强制使用 `data/acceptance/` 隔离目录；指向真实 `data/memory.db` 或 `data/evidence/` 会以退出码 2 拒绝。
- 未裁定事项（`Q-DEL-1`、`Q10`、`Q-V-04`、`Q-MEM-3/4/6/9`、`Q-I-02/03/05`、`Q-V-01/02/03`、`Q-PE-1..5`、`Q5` 机构、`Q8` 执行）详见 [docs/FEASIBILITY-AND-COMPLETION-2026-12-02.md](docs/FEASIBILITY-AND-COMPLETION-2026-12-02.md)。

## 协作与提交规范

一个人负责一个目录，新文件放进对应节点目录且**不要与其它目录的模块重名**（`voice/`、`webapp/` 为 Python 包，其它节点目录不要加 `__init__.py`）。新的可执行脚本在开头引入 `common/nodepath.py`，路径统一通过 `common/paths.py` 解析仓库根目录。

开发时切新分支提交 Pull Request 合并进 `main`，**不要在 `main` 上直接改**；提交前确认 `git status` 不含 `.pt`/`.onnx`/`.zip`/`.db`/`__pycache__`/`data/`；提交信息写明改了什么，不要写模糊的 `update`：

```bash
git checkout main
git pull
git checkout -b qa-wrong-one-character
# 改动后核对 git status && git diff
git add qa/
git commit -m "问答：错一个字时仍能对上钥匙"
git push -u origin qa-wrong-one-character
```

早期首次提交的历史里仍留着旧权重、缓存与安装包，当前工作树已移除且由 `.gitignore` 拦住；不要再重新 `git add`，也不要未经协商强推或改写历史（`Q4` 未定）。
