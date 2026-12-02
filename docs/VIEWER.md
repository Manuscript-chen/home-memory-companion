# 本机只读可视化控制台（Web）

`参考实现/webapp/` 里有一个只用标准库（`http.server` + `sqlite3`）写的本机控制台：浏览器打开 `http://127.0.0.1:8765`，就能把这台机器上的记忆库摊开看——当前状态、按天的历史、三路摄像头卡片、检测白名单、证据照片，以及换到旧版页面看位置、用药、开合、删除日志、向量和原始表。

**它不是最终老人界面，也不是家属端的正式入口。**

- 老人/家属最终看到什么、怎么进入，Q-PE-5 未定；来请（上门/提醒类交互）Q-V-04 未定；细位置在界面里怎么展示、怎么确认，Q-V-02 未定。
- 控制台只做"把库里的行显示出来"这一件事：不写库、不建表、不迁移、不发消息、不控制硬件。**只读不等于可编辑**——没有编辑按钮，也没有写接口。
- 没有登录、没有权限、没有多用户；它只绑本机回环地址，不能给局域网或外网访问。
- 三路摄像头的 RTSP 目前都是占位账号，所以卡片状态是"占位 · 未配置"，抓帧会被拒——这是"没有接真机"，不是故障。

本轮的状态：`checks/check_viewer.py` 自检 **26/26 通过**，T24 评审结论 pass（评审针对的是 t23 交付时的字节；之后 `webapp/console.py`、`webapp/static/console.js` 在 2026-11-30 00:14–00:15 修过"口述三列"的显示，当前字节以 26/26 复跑为准）。这些只说明"只读查看与安全边界成立"，不说明前端完成、不说明老人界面已通过，也不说明 A3 真机通过。

## 1. 启动

```powershell
cd "C:\Users\Lenovo\Desktop\项目\参考实现"
.\.venv\Scripts\python.exe webapp\server.py --db data\memory.db --port 8765
# 要给家里人临时看一眼证据照片（默认不出照片）：
.\.venv\Scripts\python.exe webapp\server.py --db data\memory.db --port 8765 --evidence
```

打开 `http://127.0.0.1:8765/`。按 `Ctrl+C` 停止。启动行会打印实际地址与端口，端口被占用时换 `--port` 或写 `--port 0` 让系统分配。

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--db` | `<root>/data/memory.db` | 要看的 SQLite 库；只读打开，**不存在也不会创建**（页面/接口报错，进程退出 2） |
| `--port` | `8765` | 监听端口；`0` 表示临时端口 |
| `--host` | `127.0.0.1` | 只接受 `127.0.0.1` 或 `localhost`；给 `0.0.0.0` 或外部地址直接拒绝（退出 2） |
| `--evidence` | 关 | 启用 `/evidence` 照片端点与历史页缩略图；不加时该端点 403、缩略图显示"照片未显示" |
| `--root` | `webapp/` 的上一级 | 项目根；`--db` 的相对路径、证据路径、`config/sites.yaml` 都按它解析 |
| `--evidence-root` | 无 | 额外允许的证据根（可重复，相对路径按 `--root` 解析） |
| `-h/--help` | — | 打印参数表（退出 0） |

不想碰真实家庭数据时，用隔离的演示库（下面截图就是这么来的）：

```powershell
.\.venv\Scripts\python.exe webapp\server.py `
  --db data\acceptance\viewer-shots\v2-demo\data\memory.db `
  --root data\acceptance\viewer-shots\v2-demo --port 8765 --evidence
```

`--root` 指向演示根，是为了让 `config/sites.yaml`（摄像头卡片）和 `data/evidence/`（证据照片）都取演示根里的副本；换成自己机器上的时间戳目录同理。

## 2. 控制台分区

页面顶部是品牌栏、"本机只读"标记、深浅色切换，下面五个标签（`#overview`、`#history`、`#cameras`、`#whitelist`、`#maintenance` 用 URL 片段切换，可直接收藏），最右是"旧版页面"下拉。

### 2.1 概览（`/`、`/#overview`）

- 顶部一条：库的绝对路径、文件大小、SQLite 版本、结构版本（`v1`/`v2`）；右边四格统计——当前状态条数、事件条数、表 36 位置记录数、待梳理用药数。
- **七类记录**卡片：物品（当前有视觉记录）、位置（表 36 位置记录）、用药（待梳理 N 条）、开合（磁簧日志，非开合次数）、删除（只读日志）、向量（召回索引）、事件（可筛选时间线）。卡片是入口，数量只是行数统计。
- **当前状态**表（11 列）：物品、分记、视觉位置、动作、视觉时间、置信、证据、口述动作、口述时间、口述原话、细位置。面板说明原文："按物品与分记排序；口述三列只有已确认的口述才显示，未确认显示"—"，不推断"应该在哪"。"视觉列与口述列分开展示，互不覆盖。
- **最近事件**：最近 8 条，带来源（摄像头/口述）与证据名。
- **系统体检**与最近 7 天记录活动：提示当前库是 v1 结构、缺哪张 v2 表、证据是否开启、摄像头是否占位。

### 2.2 历史（`/#history`）

- 按天分组的时间线（"11月29日 周日 5 条"），每条一张卡片：时间、物品、分记徽章、动作徽章（放下/拿走/被挡住/尚未分开）、来源徽章（摄像头/口述）、元信息（`ts`、位置槽位、摄像头、置信度、证据文件名）。
- 筛选表单三个等值条件：物品（搜索框，如"钥匙"）、动作（下拉：全部动作/放下/拿走/被挡住/尚未分开）、日期（日期选择器，提交 `YYYY-MM-DD`），只做等值匹配，不拼 SQL；"筛选"与"重置"两个按钮。
- 每次取 30 条，"共 N 条 · 当前显示 M 条"后面跟 `证据图已开启` 或 `照片默认不显示`；底部"加载更多"按 `offset` 继续取。
- 有照片的卡片显示缩略图，悬停提示"点击查看证据图"；没有照片的显示"照片缺失"。

### 2.3 摄像头（`/#cameras`）

三张卡片，每路一张，数据来自 `config/sites.yaml`（即 `--root` 下的配置）：

| 卡片内容 | 说明 |
| --- | --- |
| 预览区 | 占位/离线显示扫描线占位图与"未配置真实画面"；就绪但未抓帧时同样不伪造画面 |
| 标题 | 区域名（玄关/客厅/餐厅）+ 摄像头 id（`cam_entry`/`cam_coffee`/`cam_dining`） |
| 状态徽章 | 只有三种：`占位 · 未配置`（placeholder）、`离线 · 配置不可用`（offline）、`就绪 · 未验证在线`（ready） |
| 规格 | 槽位、分辨率（如 `2560×1440`）、帧率、距离区间（如 `0.5–1.5 m`）、检测对象、脱敏后的 RTSP 地址 |
| 说明 | 状态原因原文，如"占位账号：未配置真实账号、未接线；不显示假画面。" |
| 在线？ | 固定显示"未探测；ready 不等于在线。"——页面**不做在线探测**，JSON 里 `online` 恒为 `null` |
| 抓帧 | 只有 ready 且有真实账号时按钮才出现；占位/离线时说明"未配置真实账号 / 未接线，不能抓帧，也不显示假画面。" |
| 最近触发图 | 该摄像头最近一条有证据的事件（缩略图，点击可放大） |
| 最近事件 | 该路最近几条事件 |

抓帧按钮的实际行为（`POST`/`GET` 走 `/api/cameras/<id>/snapshot`）：

- 占位 → 409 `placeholder_rtsp`："占位 RTSP：未配置真实账号、未接线；查看器不会返回假画面。"
- 非 ready → 409 `camera_offline`。
- 就绪但本机没有 `ffmpeg` → 502 `ffmpeg_missing`；抓帧超时（5 秒）→ 502 `snapshot_timeout`；失败 → 502 `snapshot_failed`；拿回的不是 JPEG → 502 `snapshot_invalid`。
- 成功只返回这一帧（`image/jpeg`），**不代表**摄像头在线、也不代表 A3 真机验收通过。

RTSP 地址在页面、JSON、日志、错误里都脱敏：去掉 `user:pass@` 与查询串，只留 `rtsp://192.168.x.x:554/str…` 这样的形状。

### 2.4 白名单（`/#whitelist`）

页首一条醒目说明原文："**这不是人脸 / 人员白名单。** 查看器不采集人员、不做人脸识别，也没有通行、登录或权限功能。这里的"白名单"仅指每路摄像头允许检测的物品与查看器可打开的表。"

- 三张检测卡：每路的区域名、槽位、检测对象（`keys`/`glasses_case`/`medicine_box`）与中文名别名（如眼镜盒的"眼镜盒、老花镜盒子、眼镜盒子、看报纸的眼镜"）。
- **口述词表**：`config/vocab.yaml` 里的物品与叫法（5 项，含"遥控器""医保卡"这类没有摄像头的物品），说明"词表只影响口述识别与提问，不改检测名单"。
- **查看器表白名单**：原始表页面只允许这 13 个表名（`events`、`object_states`、`object_states_legacy`、`positions`、`speech_confirms`、`alias_changes`、`medication_watchlist`、`event_deletions`、`open_close_events`、`recall_vectors`、`recall_log`、`plans`、`session`），其它表名返回 404。

### 2.5 维护说明（`/#maintenance`）

配置、文档、接口的路径清单，以及三条边界重申：无写接口；无编辑/删除/来请；Q-PE-5、Q-V-04、Q-DEL-1 未定。

### 2.6 旧版页面（`/overview`、`/events` 等）

控制台把旧版页面原样保留，给排查和逐表核对用；顶部"旧版页面"下拉里的链接都指向这里。

| 路径 | 看到什么 |
| --- | --- |
| `/overview` | 旧版概览：库路径/大小/SQLite 版本/卡片行数、各表行数、当前状态表（旧列名）、最近事件 |
| `/events` | 事件表：按 `object_id`、`action` 等值筛选，条数 1–500（默认 100），按 id 倒序 |
| `/positions` | 位置表（表 36 全字段）与"细位置确认"子表；缺表/缺列提示"查看器不改库结构"；照片只显示路径文字 |
| `/medications` | 用药清单：按下次梳理时间排序，到期行标"待梳理"；是否已服只认 `taken_source = self_report` |
| `/open-close` | 磁簧开合消息；页面注明"不订阅 MQTT、不接硬件，行数不能当成开合次数" |
| `/deletions` | 删除日志；**只读展示，不提供删除操作**（流程等 Q-DEL-1） |
| `/vectors` | 向量行：总数、按 `kind` 分组、最近 30 行；注明"未用本户问句标定，不在此判断问答质量" |
| `/schema` | 表结构：行数、列（序号/列名/类型/非空/默认值/主键）、建表 SQL、索引、视图；虚拟表缺扩展时只标"不可统计" |
| `/table?name=<表名>` | 原始表浏览：表名必须在上面的 13 张白名单内，`limit` 1–200（默认 50）；表不存在也正常返回并说明"查看器不建表" |
| `/api/summary` | JSON 摘要（见第 4 节） |
| `/evidence?path=<相对路径>` | 单张证据照片（**默认 403**，只有加 `--evidence` 才开） |

### 2.7 兼容 v1 库

真实 `data/memory.db` 目前仍是 v1 结构（`object_states` 用 `visual_*` 旧列名、没有 `positions`、没有 `speech_confirms` 等 v2 表）。控制台按现有列映射显示：缺的列显示"—"或"暂无记录"，缺的表显示"暂无记录"，`/schema` 里虚拟表（`vec_events`）缺扩展时标"不可统计"。**不改结构、不迁移**；要变成 v2 得跑 demo/harness/replay 写到隔离库，或在真实库首次运行 v2 代码时一次性迁移（见 `说明/使用.md` 第 10 节）。

## 3. 证据照片与放大查看

证据默认不显示：`/evidence` 返回 403，历史页缩略图位置显示"照片未显示"。加 `--evidence` 后才可用，且只允许 `--root`（或 `--evidence-root`）下的 `jpg/jpeg/png`。

- 历史卡片右上角缩略图点击后弹出放大层（lightbox）：显示大图、底部一行说明（如"keys · 放下 · 2026-11-29T02:56:00 · entry.cabinet.top"），以及"← / 放大 / → / 关闭"。
- 多条照片时可以用左右方向键切换上一张/下一张，底部显示"索引/总数"；`Esc` 关闭；关闭后焦点回到原来的缩略图。图片本身就是原始证据文件，页面不压缩、不加水印、不做人脸模糊（本库也不做人脸）。
- 事件里 `evidence_state` 有四种：`available`（可打开）、`missing`（有路径但文件不在）、`not_stored`（事件没记照片）、`disabled`（没加 `--evidence`）。只有 `available` 给链接。

## 4. JSON 接口

页面全部走同源 JSON，没有外部依赖，也不需要 token（只在本机回环上）。

| 接口 | 内容 |
| --- | --- |
| `/api/overview` | 库路径/大小/SQLite 版本/结构版本、各表行数、四类计数、七张分类卡、当前状态、最近事件、最近 7 天活动、摄像头汇总（total/placeholder/ready/offline）、体检提示、`read_only: true` |
| `/api/events?object_id=&action=&date=&limit=&offset=` | 时间线事件（含 `evidence_state`/`evidence_url`）、总数、`limit`/`offset` |
| `/api/cameras` | 三路摄像头卡片数据（状态、规格、脱敏 RTSP、`online: null`、`snapshot_available`）与配置读取结果 |
| `/api/whitelist` | 每路检测名单、口述词表、查看器表白名单 |
| `/api/evidence?path=` | 单张照片（默认 403，同 `/evidence`） |
| `/api/schema` | 表结构、索引、视图、行数 |
| `/api/summary` | `db_path`、`db_size_bytes`、`sqlite_version`、`read_only: true`、`tables`、`states_count`、`events_count`、`positions_count`、`medications_due_count`、`generated_at`、`timezone: Asia/Shanghai`、`evidence_enabled` |
| `/api/cameras/<id>/snapshot` | 抓一帧（占位 409 / 失败 502 / 成功 `image/jpeg`，见 2.3） |

错误统一是 `{"error": {"code": "...", "message": "..."}, "generated_at": "...", "read_only": true}`。写请求（`POST`）一律 405："这是只读查看器，只接受 GET 请求。"；`DELETE`/`PUT` 同样拒绝。

## 5. 快捷键、URL 与响应式

| 操作 | 效果 |
| --- | --- |
| 点顶部五个标签 | 切换概览/历史/摄像头/白名单/维护说明，URL 片段同步（`#history` 等），可直接收藏或刷新 |
| 浏览器前进/后退 | 跟随 URL 片段切回对应视图 |
| `Esc` | 关闭放大的证据图（关闭后焦点回到缩略图） |
| `←` / `→` | 放大层里切换上一张/下一张证据图 |
| 右上角"深色/浅色" | 切换主题，保存在 `localStorage` 的 `hm-theme`，刷新后保留 |

布局是响应式的：1440 宽是双栏 hero（左文案、右四格统计），1080 / 860 / 640 三个断点收窄；390 宽（手机竖屏）实测 `document` 与 `body` 宽度都是 390，没有横向滚动条，卡片单列排列。没有外部 CDN、没有前端框架、没有构建链——`webapp/static/` 只有 `console.css`、`console.js`、`favicon.svg` 三个文件，由服务端同源提供。

## 6. 安全边界

| 边界 | 具体做法 |
| --- | --- |
| 只读 | 库用 `mode=ro` 打开，连上立刻 `PRAGMA query_only = ON`；没有写库语句；`POST` 405 |
| 只在本机 | `--host` 只接受 `127.0.0.1`/`localhost`，拒绝 `0.0.0.0` 与外部地址；没有登录与 token，所以更不能暴露到局域网 |
| 默认不出照片 | `/evidence`、`/api/evidence` 默认 403；不加 `--evidence` 时历史页不请求图片 |
| 照片防越界 | 只发允许目录内的 `jpg/jpeg/png`；绝对路径、`..`、编码后的 `..`、符号链接逃逸、目录、其它后缀一律 404，目录不列 |
| 不执行用户 SQL | 表名走 13 张白名单，`limit` 只接受整数并夹在范围内；没有拼接 SQL 的入口 |
| 输出转义 | 页面文本统一 HTML 转义或用 `textContent`；控制台 CSP 为 `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`，不引外部 CDN |
| 不泄露账号 | RTSP 地址在页面、JSON、日志、错误里都去掉 `user:pass@` 与查询串；占位账号只显示"占位 · 未配置" |
| 不改库 | 不建表、不迁移、不写日志、不清数据；打开 v1 库只按现有列显示 |
| 异常不外泄 | 服务端异常只写本机日志，页面只回通用错误码与说明，不回栈 |

注意：SQLite 以只读方式打开 WAL 库时会更新同目录 `memory.db-shm` 的 mtime（文件内容不变，sha256 不变），`data/memory.db` 与 `data/evidence/` 的内容不会被改。

## 7. 自检

```powershell
cd "C:\Users\Lenovo\Desktop\项目\参考实现"
.\.venv\Scripts\python.exe checks\check_viewer.py
```

预期：退出码 0，末行

```
查看器自检：26/26 通过
```

自检在系统临时目录里建隔离库（3 条状态、3 条事件、3 条位置、1 条用药、1 条开合、1 条删除日志、1 条向量），用 `--port 0` 起服务，覆盖：控制台骨架与三个静态资源、控制台 JSON 接口、摄像头占位卡与 `online: null`、抓帧占位 409、白名单语义、证据端点默认 403 与开启后允许/拒绝（绝对路径、`..`、非图片、不存在、目录逃逸）、旧版各页与空表、非法 `limit` 与超界、白名单外表名、`POST` 405、`--host 0.0.0.0` 拒绝、HTML 转义，以及**跑前跑后真实 `data/memory.db` 与 `data/evidence/` 的 sha256/mtime 不变**（`case_real_data_unchanged`）。

（本机沙箱下 `tempfile.gettempdir()` 可能落在 `参考实现/` 目录，自检临时目录 `viewer-check-*` 有时出现在仓库根，跑完会清理；这不影响真实库。若看到残留目录，先确认没有进程占用再删。）

## 8. 截图（演示库，不是真实家庭数据）

下面五张来自 `参考实现/data/acceptance/viewer-shots/v2/`，用的是**演示/合成数据**（演示根 `viewer-shots/v2-demo/`，3 路占位摄像头、5 条事件、4 条状态），不是真实住户的记录；图里的 `demo` 棕色方块是脚本生成的占位照片。

| 截图 | 内容 |
| --- | --- |
| [概览 1440×1000](../参考实现/data/acceptance/viewer-shots/v2/console-overview-1440.png) | 四格统计 4/5/3/0、七张分类卡、当前状态 11 列 |
| [历史 1440×1000](../参考实现/data/acceptance/viewer-shots/v2/console-history-1440.png) | 按天时间线、"共 5 条"、筛选表单、4 张"照片缺失"+1 张缩略图 |
| [摄像头 1440×1000](../参考实现/data/acceptance/viewer-shots/v2/console-cameras-1440.png) | 三张"占位 · 未配置"卡片、脱敏 RTSP、最近触发图与最近事件 |
| [白名单 1440×1000](../参考实现/data/acceptance/viewer-shots/v2/console-whitelist-1440.png) | "不是人脸/人员白名单"说明、三张检测卡、口述词表 5 项、查看器表 13 个 |
| [证据放大 1440×1000](../参考实现/data/acceptance/viewer-shots/v2/console-lightbox-1440.png) | 放大层、说明"keys · 放下 · 2026-11-29T02:56:00 · entry.cabinet.top"、前后/放大/关闭 |

![概览页（演示库）](../参考实现/data/acceptance/viewer-shots/v2/console-overview-1440.png)

截图只用于验收展示，不构成"老人界面已通过"。

## 9. 没做的、未定的

| 项 | 状态 | 相关条目 |
| --- | --- | --- |
| 最终老人界面、老人怎么进入这个页面 | 未做；控制台只是开发/排查用的本机只读页 | Q-PE-5 |
| 来请（上门/提醒类交互）与话术 | 未做 | Q-V-04 |
| 细位置的展示与确认入口 | 只读显示 `positions` 已有值；界面确认入口未做 | Q-V-02 |
| 编辑位置、改别名、删事件 | 未做（与"只读"一致；删除流程还要等 Q-DEL-1 与 Q10） | Q-DEL-1、Q10 |
| 照片墙、相册、按物品浏览照片 | 未做；只支持单张证据放大 | — |
| 登录、权限、多用户 | 未做；因此只绑回环地址 | Q-PE-* |
| 真实摄像头画面、在线探测、录像 | 未做；三路都是占位账号，抓帧只会返回 409；`online` 恒 `null` | A3、Q8 |
| 人脸/人员识别、通行与权限 | 未做，也不在白名单语义内 | — |
| 前端框架、构建链、外部资源、CDN | 未采用（纯标准库 + 三个同源静态文件） | — |
| VLM、云端、语音入口的页面 | 未做（语音是 `voice/` 的命令行控制台，不是这里的页面） | Q-V-01/02/04、Q-PE-1 |

控制台的 26/26 与 T24 评审 pass **不构成** A3，也不构成"最终界面已通过"或"老人可以直接用"。

## 10. 相关文件

- 服务本体与路由：`参考实现/webapp/server.py`
- 控制台数据层（概览/事件/摄像头/白名单/证据/抓帧）：`参考实现/webapp/console.py`
- 页面骨架与样式脚本：`参考实现/webapp/static/console.css`、`参考实现/webapp/static/console.js`
- 包说明（接口、状态、安全、兼容性）：`参考实现/webapp/README.md`
- 自检：`参考实现/checks/check_viewer.py`
- 表结构语义：`docs/DATABASE.md`
- 验收记录：`验收报告-v2.md` §13.3