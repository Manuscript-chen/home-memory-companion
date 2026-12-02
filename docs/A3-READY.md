# A3 真机准备清单（拿到摄像头之后照着做）

- 用途：把 `参考实现/capture/grab.py` 抽帧工具、`check_config.py --phase 2` 闸门、实拍标定和 20 次动作的现场记录串成一条可执行的准备路线。
- 口径：**A3 还没做。** 本文件是"怎么做"的清单，不是"做过了"的证据。抽帧工具只完成离线自测（`checks/check_grab.py` 22/22），没有连过真实 RTSP；真实指纹与 A0–A2 的判定见 [../验收报告-v2.md](../验收报告-v2.md) 第 13 节。
- 命令都在 `C:\Users\Lenovo\Desktop\项目\参考实现` 下执行，解释器是 `.\.venv\Scripts\python.exe`（3.13.10）。抽帧工具本身不写数据库、不写 `data/evidence/`、不改配置：它只取一帧、存一张 JPG。

## 1. A3 的前提（缺一条就不要开跑）

| 前提 | 具体要求 | 现在到哪了 |
| --- | --- | --- |
| 真实 RTSP 账号 | `config/sites.yaml` 里三路的 `rtsp_sub`/`rtsp_main` 不再是 `USER:PASS` 占位；子码流与主码流都能打开 | 仍是占位账号；`run_camera.py` 会因此直接退出 |
| 现场网络 | 摄像头与电脑同一网段，`ping` 通，554 端口可达；RTSP 走 TCP | 未测 |
| 两阶段配置检查 | `check_config.py --phase 2` 必须 **0 失败**（第 1 周的 `--phase 1` 通过不算） | 未通过：三路都缺 `measured_px_far`，这是正确结果 |
| 双距离像素 | 每路每件物品在最远处的**实拍** `measured_px_far >= 32` | 未填；不许拿 `pixel_budget.py` 的公式值顶替 |
| 码流尺寸 | `sites.yaml` 的 `width`/`height` 与主码流实测一致（当前写 2560×1440） | 未对过真机 |
| 位置信息 | `config/positions.yaml` 的三行 12 字段与实际安装一致（`answer_place_name` 是老人听得懂的说法） | 已按房间预填，未现场核对 |
| 伦理与住户同意 | Q5 未裁定前不做住宅试点（A5）；自家单路也要住户同意，照片只留本机、不外传、不提交 | 未做；A5 不在本轮 |

> `config/sites.local.yaml`（本地覆盖文件）**尚未实现**，属 Q7 未定：代码里没有加载它的逻辑，`run_camera.py` 的占位账号提示现在直接指向 `config/sites.yaml`。所以换真实账号只能临时改 `config/sites.yaml`，跑完改回占位。`.gitignore` 不会替你挡这一处，改过的副本不要提交。

## 2. 抽帧：先拿到一张真的画面

`capture/grab.py` 只做一件事：从 RTSP 地址或本地视频读**第一帧**，存成 JPG，并打印高、宽、通道数。它不建轨迹、不做识别、不写库。

子码流（用来确认门控分辨率）与主码流（用来确认像素公式的输入宽度）各抽一张：

```powershell
# 子码流：确认实际宽高，回填/核对 sites.yaml
.\.venv\Scripts\python.exe capture\grab.py `
  --url "rtsp://用户:密码@192.168.1.21:554/stream2" `
  --out "data\acceptance\grab-20261201\cam_entry-sub.jpg"

# 主码流：确认宽度与 sites.yaml 的 width 一致（像素公式按主码流宽度算）
.\.venv\Scripts\python.exe capture\grab.py `
  --url "rtsp://用户:密码@192.168.1.21:554/stream1" `
  --out "data\acceptance\grab-20261201\cam_entry-main.jpg"
```

成功时的输出是两行：

```text
抽帧成功：C:\...\data\acceptance\grab-20261201\cam_entry-main.jpg
高=1440 宽=2560 通道=3
```

- 加 `--json` 会改成一整行 JSON（`ok`/`url`/`out`/`width`/`height`/`channels`/`error`），适合抄进记录表。
- `--timeout` 默认 10 秒；网络慢时给到 20–30 秒。超时不等于摄像头坏，先看是不是账号、端口或编码。
- **主码流宽应与 `sites.yaml` 的 `width` 一致**。不一致就改 `width`/`height`，再跑一次 `check_config.py --phase 1`（公式复算会用这两个值）。
- **子码流宽高当前没有字段可回填**：`sites.yaml` 只有 `width`/`height`（按校验文案指主码流），没有 `sub_width`/`sub_height`；子码流的实际宽高先记进第 6 节的记录表，运行时的触发面积用的是实际帧尺寸，不读这两个字段。这是配置缺口，属 Q7 未定，本轮不改结构。
- 图片**留在本机**：`--out` 不能落在 `data/evidence/`（会以退出码 2 拒绝），建议放 `data\acceptance\grab-<日期>\`，看完可整个删掉；不要提交、不要发到群里。

## 3. 用实拍图算 `measured_px_far`（不许用公式值代替）

抽到主码流图后，在最远处放好物品、拍一张，量出物品框，再跑标定：

```powershell
.\.venv\Scripts\python.exe tools\calibrate_pixels.py `
  --image "data\acceptance\grab-20261201\cam_entry-far.jpg" `
  --box 1200 700 1320 790 `
  --camera cam_entry --object keys
```

- `--box` 是原图上物品框的四点 `X1 Y1 X2 Y2`；短边像素由框的实际像素算，不经过公式。
- 不加 `--write` 只打印测量结果，方便先试；加 `--write` 才写回 `config/sites.yaml` 的 `measured_px_far`。
- 测得 **< 32** 时加 `--write` 会以**退出码 2** 拒绝写入；换机位、靠近一点或换更高分辨率，而不是把数字改大。
- 退出码：`0` 测量完成（写了就是已写入）；`1` 参数/图片/框不合法；`2` 测得 < 32 且要求写入。
- 三路三件都要跑一遍（`cam_entry`/`keys`、`cam_coffee`/`glasses_case`、`cam_dining`/`medicine_box`）。

## 4. 第二阶段闸门：`--phase 2` 必须 0 失败

```powershell
.\.venv\Scripts\python.exe check_config.py --phase 2
```

- 预期：退出 0、`失败 0 项`。任何一件物品缺 `measured_px_far` 或低于 32 都是失败。
- `run_camera.py` 开摄像头前自己会过两道闸门：占位账号 → `--phase 2`。任一不过就打印原因并退出，**不会**打开摄像头：

```text
占位账号 USER:PASS：cam_entry/rtsp_sub 还是占位地址，实机运行前请在 config/sites.yaml 填真实账号（不要提交真实账号）
占位账号，配置没有通过，不打开摄像头
# 或者
check_config --phase 2 没有通过，不打开摄像头
```

- 闸门过了才开跑第一路：

```powershell
.\.venv\Scripts\python.exe run_camera.py cam_entry
```

- 换真实账号时：在 `config/sites.yaml` 里**临时**填两条 `rtsp_*`，跑完改回 `USER:PASS` 占位并确认没有提交（`.gitignore` 不挡这一处）。`config/sites.local.yaml` 这类本地覆盖文件尚未实现，别去建它。
- `--single-stream` 是备用回路（只开一路码流），代码里注明未真机验证；不要拿它当"双码流已通过"。

## 5. 20 次动作的现场记录（合格线 17/20）

真机跑起来之后，按下面的表做满 20 次动作，每次一行；**不能用 `run_demo.py`、`harness.py`、`replay_demo.py` 的结果替代**（那是合成/回放，A1/A2 的账，不是 A3 的账）。

| 序号 | 时间 | 摄像头 | 物品（instance） | 近/远 | 动作 | 拍照 | 台账（库里的说法） | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 |  | cam_entry | keys（第 1 件） | 近 | placed | 是 |  | 命中 / 未命中 |
| 2 |  | cam_entry | keys（第 1 件） | 远 | removed | 是 |  |  |
| … |  |  |  |  |  |  |  |  |

记录要求：

- **近/远**分别覆盖：近处 ≥ 8 次、最远处 ≥ 8 次，两端都要有 `placed` 与 `removed`。
- **instance** 至少有一次同类两件同时在场（看库里是否分成第 1、2 件；分不开时只能有"尚未分开"的临时句）。
- **拍照**列写"是/否"；写"是"的，库里 `evidence_path` 必须有对应文件，名字是 `cam_物品_第几件_动作_时间.jpg`。
- **台账**列抄系统回答或库里的 `object_states`，不要只写"应该记对了"。
- **结果**只填命中/未命中；`occluded`（被挡住）与 `unseparated`（分不开）不能算命中，也不能算失败后改口径。
- 合格线：**≥ 17/20**。到不了就照第 6 节回滚，不要补拍、不要挑样本。

## 6. 失败与回滚

| 现象 | 正确处置 |
| --- | --- |
| 抽帧退出 2、`error` 是"打不开来源"或"没有读到第一帧" | 查账号/端口/子码流路径/网络；不要改 `grab.py` 绕过 |
| 抽帧退出 1、`写盘失败` | 换可写目录；图没写成功时库里事件仍在，但 `evidence_path` 为空，这一条**不能**当证据 |
| 标定测得 < 32 且 `--write` 退出 2 | 改机位/距离/分辨率，不改阈值 `32`、不改公式 |
| `run_camera.py` 打印占位账号并退出 | 在 `config/sites.yaml` 临时填真实账号再跑，跑完改回占位；占位账号永远不该进真实运行 |
| `run_camera.py` 打印 `--phase 2 没有通过` 并退出 | 回到第 3 节补 `measured_px_far`，别用 `--single-stream` 或改配置硬过 |
| 事件记了、照片没写 | 库里 `evidence_path` 为空是设计行为（写图失败不连累记账）；这一条不算拍照命中，记录表写"否" |
| 跑完想重来 | 只删本轮新建的 `data\acceptance\*` 与 `data\acceptance-logs\*`；**不删** `data/memory.db`、`data/evidence/` |

- 失败截图不当证据：`data/evidence/` 只放真正写入成功的照片，失败的那一张留在临时目录、随目录删掉。
- 回滚真实库不是本轮能做的事（12:12 自动删除 Q-DEL-1、整库清除 Q10 都未实现）；真机试跑前先手工备份 `data/memory.db`。

## 7. 自动检查的隔离要求

- A3 之外的自动检查（`run_demo.py`、`harness.py`、`replay_demo.py`、四个 `checks/check_*_v2.py`、`checks/check_memory_j.py`、`checks/check_proposer.py`、`voice.acceptance` 的 `fake`/`session`）一律只写 `data\acceptance\` 下的隔离库与隔离证据；`ask.py` 验收要带 `--db <隔离库> --acceptance`。
- `checks/check_grab.py` 自己在 `data\acceptance\grab-check-*` 里生成测试视频，跑完删除，并在跑前跑后比对真实 `data/memory.db` 与 `data/evidence/` 的 size/mtime/sha256。
- 真实的 `data/memory.db` 与 `data/evidence/` 只有 `run_camera.py`、日常 `ask.py`、`remind.py` 会写；验收命令不该碰它们。
- 真机跑过之后，真实库的 sha256 **会变**（这是正常的写入），不要拿它和本轮记录的 `9e497aa7…c37b646` 比较；要比的是"真机跑之前"的备份。

## 8. 边界：这些都没做，别写成通过

| 项 | 状态 | 说明 |
| --- | --- | --- |
| A3 真机单路 | **未做** | 没有接真实摄像头，没有真机画面与连续运行 |
| A4 三路 + 24 h + 夜间红外 | **未做** | 需三路硬件、夜间环境、24 h 值班观察 |
| A5 住宅试点 | **未做** | 需伦理审查与住户同意（Q5 未定） |
| USB/脚踏按钮（Q-I-02） | **未定** | 开发期只有空格/鼠标；`voice.acceptance preflight` 里记 pending |
| 真人语音 20 轮、出声时限 2.0 s、电视混响 | **未做** | `human`/`tv` 记 `not_run`（退出 3） |
| VLM 细位置核对（Q-V-01/02/04） | **未做** | `demo/propose_fine_location.py` 是假提出器，默认不启用 |
| 夜间、云端语音（Q-PE-*）、加密、自动登录 | **未做** | 见 [../验收报告-v2.md](../验收报告-v2.md) 第 9 节 |
| 抽帧工具本身 | 只完成**离线自测** | `checks/check_grab.py` 22/22；没有连真实 RTSP，不代表 A3 通过 |

## 9. 一页检查清单

| 步骤 | 命令（`参考实现` 下） | 预期 |
| --- | --- | --- |
| 编译抽帧工具 | `.\.venv\Scripts\python.exe -m py_compile capture\grab.py checks\check_grab.py` | 退出 0，无输出 |
| 抽帧工具自检 | `.\.venv\Scripts\python.exe checks\check_grab.py` | 退出 0，末行 `自检结果：22/22 通过，0 失败` |
| 看参数 | `.\.venv\Scripts\python.exe capture\grab.py --help` | 退出 0，打印 `--url/--out/--timeout/--json` |
| 抽子码流 | `... capture\grab.py --url <子码流> --out data\acceptance\grab-<日期>\cam_entry-sub.jpg` | 退出 0，打印 `高=… 宽=… 通道=…` |
| 抽主码流 | `... capture\grab.py --url <主码流> --out data\acceptance\grab-<日期>\cam_entry-main.jpg` | 退出 0，宽与 `sites.yaml` 的 `width` 一致 |
| 实拍标定（只测） | `... tools\calibrate_pixels.py --image <远端图> --box X1 Y1 X2 Y2 --camera cam_entry --object keys` | 退出 0，打印短边像素 |
| 实拍标定（写入） | 同上加 `--write` | 退出 0；< 32 时退出 2 且不写 |
| 第二阶段闸门 | `.\.venv\Scripts\python.exe check_config.py --phase 2` | 退出 0、失败 0 项（没实拍时退出 1 是正确结果） |
| 开第一路 | `.\.venv\Scripts\python.exe run_camera.py cam_entry` | 闸门过了才开；占位账号/phase 2 未过时打印原因并退出 |
| 20 次动作 | 按第 5 节表格手工记录 | ≥ 17/20 才算达到 A3 的动作指标 |

- 相关文件：抽帧 `参考实现/capture/grab.py`，自检 `参考实现/checks/check_grab.py`，路径对照 [IMPLEMENTATION-MAP.md](IMPLEMENTATION-MAP.md) 第 1.6 节与第 4.2 节。
- 隔离与命令的完整列表见 [../说明/使用.md](../说明/使用.md) 第 2 节与第 9 节。