# 本机只读 Web 查看器 / 可视化控制台（T20 + T23）

用 Python 标准库（`http.server` + `sqlite3`）只读打开 v2 记忆库，在浏览器里查看
当前状态、事件时间线、位置、用药、磁簧开合、删除日志、向量、表结构、三路摄像头
配置与检测白名单。不需要 Flask/Django，不需要前端构建，不引用任何外部 CDN、字体、
脚本或在线接口，断网可用。

**这不是计划书第 9 章的最终老人界面。** 最终查看入口（Q-PE-5）、来请操作
（Q-V-04）、删除流程（Q-DEL-1）与记忆取舍边界仍未定；本查看器不提供照片墙、
编辑、删除、来请、登录或权限，也不把占位摄像头当成在线画面。

## 启动

```powershell
cd 参考实现
.\.venv\Scripts\python.exe webapp\server.py --db data\memory.db --port 8765
# 需要排查证据照片时才加 --evidence（默认关闭）
.\.venv\Scripts\python.exe webapp\server.py --db data\memory.db --port 8765 --evidence
```

- 只允许绑定 `127.0.0.1` / `localhost`；传 `0.0.0.0` 或其他地址以退出码 2 拒绝。
- 数据库用 SQLite URI `file:...?mode=ro` 打开，连上后立刻 `PRAGMA query_only = ON`。
  文件不存在退出码 2；查看器不建表、不迁移、不写库。
- `--port 0` 由系统分配临时端口（自检用）。
- `--root` 可改项目根（默认本目录上一级），`--evidence-root` 可追加允许的证据根。
- `--evidence` 默认关闭；开启后 `/evidence` 与 `/api/evidence` 才工作。

## 控制台（`/`）

`/` 是离线单页控制台，数据全部由只读 JSON API 注入，页面本身不内嵌库内容。
顶部标签：概览、历史、摄像头、白名单、维护说明；另保留“旧版页面”入口。

- **概览**：库路径/大小/SQLite 版本/结构版本、七类入口卡片（当前状态、事件、位置、
  用药、开合、删除日志、向量）、当前状态表（视觉位置/动作/时间、置信度、证据、
  口述位置/动作/时间、细位置；旧库自动映射 v1 列名）、最近事件、健康提示、最近
  记录活动。
- **历史**：按天分组的时间线；按物品、动作、日期筛选；分页加载；有证据图时显示
  缩略图，点击打开 lightbox（前后切换、放大、键盘 Esc/←/→）。
- **摄像头**：读取 `config/sites.yaml` 的三路配置，显示位置、分辨率、视野、距离、
  帧率、检测对象与脱敏后的 RTSP 地址。状态只有 `placeholder`（占位账号/未接线）、
  `offline`（地址不可解析）、`ready`（配置可尝试抓帧）三种；`online` 恒为 `null`，
  不伪造“在线”。占位卡只显示扫描线占位图，不显示假画面。
- **白名单**：按摄像头列出检测物品并关联 `config/vocab.yaml` 的中文名与别名；另列
  查看器可读的表。页面明确说明这是**检测对象白名单，不是人脸/人员白名单**。
- **维护说明**：列出配置文件、文档与接口路径，重申无写接口、无编辑/删除/来请，
  以及 Q-PE-5/Q-V-04/Q-DEL-1 未定。

静态资源只有 `webapp/static/console.css`、`console.js`、`favicon.svg`，由本服务
从同源 `/static/` 提供，不请求外部域名。

## 页面与 JSON API

| 路径 | 内容 |
| --- | --- |
| `/` | T23 可视化控制台（离线单页） |
| `/overview` | T20 旧版概览（库信息、表行数、当前状态） |
| `/events?object_id=&action=&limit=100` | 最近事件；只做等值筛选与整数条数限制（1–500） |
| `/positions` | 位置表 36 全字段、细位置三项；现场照片路径只显示文字 |
| `/medications` | 用药清单，标出待梳理条目 |
| `/open-close` | 磁簧开合消息；行数不等于开合次数 |
| `/deletions` | 删除日志（只读；删除流程等 Q-DEL-1） |
| `/vectors` | 向量行数与最近几行 |
| `/schema` | 所有表的列、行数与可折叠建表 SQL |
| `/table?name=events&limit=50` | 白名单表的原始行（limit 1–200） |
| `/evidence?path=...` | 仅在 `--evidence` 下启用；只允许允许目录内的 jpg/jpeg/png |
| `/api/overview` | 控制台概览：库信息、表行数、状态、最近事件、分类计数、健康、摄像头汇总 |
| `/api/events?object_id=&action=&date=&limit=&offset=` | 分页事件；`date` 为 `YYYY-MM-DD`；limit 1–200，offset 0–10000 |
| `/api/cameras` | 三路摄像头配置、状态、脱敏 RTSP、最近事件、触发图 |
| `/api/cameras/<id>/snapshot` | 尝试抓一帧；占位源 409，无 ffmpeg/抓帧失败 502，成功 `image/jpeg` |
| `/api/whitelist` | 每路检测对象 + 词表中文名/别名 + 查看器表白名单；`person_whitelist=false` |
| `/api/evidence?camera=&limit=` | 证据图片元数据（相对路径、时间、摄像头）；默认 403 |
| `/api/schema` | 每表列信息与建表 SQL |
| `/api/summary` | JSON 摘要（含 Asia/Shanghai 生成时间） |

`/table` 的表名白名单：`events`、`object_states`、`object_states_legacy`、
`positions`、`speech_confirms`、`alias_changes`、`medication_watchlist`、
`event_deletions`、`open_close_events`、`recall_vectors`、`recall_log`、`plans`、
`session`。白名单外的名字一律 404。

JSON 错误统一为 `{"error":{"code","message"},"generated_at","read_only"}`；
`/api/evidence` 默认返回 403 `evidence_disabled`；摄像头占位抓帧返回 409
`placeholder_rtsp`（“未配置真实账号、未接线；查看器不会返回假画面”）。

## 摄像头与凭据

- `config/sites.yaml` 当前三路均为占位账号（`USER/PASS`），因此状态是
  `placeholder`，抓帧被拒绝；这是**未配置真机**，不是故障。
- 页面/JSON 只输出脱敏地址（去掉 userinfo 与 query），日志与错误信息也会替换原始
  URL、用户名、密码。任何响应都不应出现 RTSP 账号密码。
- 只有非占位且可解析的地址才会尝试 `ffmpeg` 抓帧，超时 5 秒；抓帧成功也只证明
  “这一次连接可读”，不代表持续在线。失败返回 502 并给出脱敏原因，绝不用占位图
  冒充真实画面。

## 安全

- 所有库内容经 `html.escape` 输出（旧页面）或 `textContent` 注入（控制台 JS）；
  URL 参数用 `urllib.parse` 解析。
- 不执行用户拼的 SQL；表名只来自白名单，标识符来自 `sqlite_master` / `PRAGMA`。
- 异常栈只写服务端日志，不返回浏览器；日志只打印请求行。
- 控制台使用同源 CSP：`default-src 'none'; script-src 'self'; style-src 'self'
  'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'`，不允许内联脚本、
  外部脚本或 eval。
- 证据端点默认关闭；开启后解析真实路径并检查仍在允许根内，拒绝 `..`、绝对路径、
  符号链接逃逸、目录和非 jpg/jpeg/png。
- `/static/` 只提供三个白名单文件，不列目录，拒绝路径穿越。

## 兼容性

真实库可能还是 v1 结构（`object_states` 用 `visual_slot_id` / `visual_action` 等旧列名，
没有 `positions` 表）。查看器按现有列只读显示，旧列名做显示层映射，缺表/缺列时显示
“暂无记录”或破折号，**不改库结构**。

需要 SQLite 扩展的虚拟表（例如 `vec_events`）在未加载扩展时无法统计行数或列信息，
`/schema` 会标“不可统计”，不影响其他表。

## 截图

`webapp/screenshots/` 是用真实 `data/memory.db` 启动后截取的界面证据：

- `overview-1440.png`、`history-1440.png`、`cameras-1440.png`、
  `whitelist-1440.png`、`maintenance-1440.png`：1440×1000 桌面视图。
- `overview-390.png`：390×844 移动视图（真实 390 CSS 视口）。

截图只用于验收展示，不是运行时资源，也不会被服务端读取。

## 打包成 exe（桌面启动器）

`viewer_app.py` 是桌面启动器：启动本地只读服务，优先用 Edge 的 `--app` 模式打开
无地址栏窗口，失败再退回默认浏览器。关闭控制台窗口即停止。

```powershell
cd 参考实现
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onedir --console `
  --name "家庭记忆库查看器" --icon build_assets\icon.ico `
  --version-file build_assets\version_info.txt `
  --add-data "webapp/static;webapp/static" `
  --add-data "config;appdata/demo/config" `
  --add-data "data/acceptance/viewer-shots/v2-demo/data;appdata/demo/data" `
  viewer_app.py
```

产物在 `dist\家庭记忆库查看器\`：`家庭记忆库查看器.exe` + `_internal\` +
`打开演示库.cmd`、`打开真实库.cmd`。分发时整个文件夹一起拷走，不要只拷 exe。

- 默认：程序目录有 `data\memory.db` 就用它；没有就用内置演示库。
- `--demo`：强制演示库；`--db <路径>`：指定任意记忆库。
- 内置演示库和照片在 `_internal\appdata\demo\`，不会写回真实数据。
- 本机 `%TEMP%` 不可写，PyInstaller 的 onefile 模式会报
  `Could not create temporary directory!`，因此这里用 onedir。

## 自检

```powershell
.\.venv\Scripts\python.exe checks\check_viewer.py
```

自检只写临时目录：优先在系统临时目录创建 `viewer-check-*`；在本机沙箱里系统临时
目录可能不可写，此时 Python 会回退到运行目录（通常是 `参考实现/`），自检通过后会
自动删除。也可以用环境变量 `VIEWER_CHECK_DIR` 指定一个可写目录（例如
`$env:VIEWER_CHECK_DIR = "D:\temp"`），避免回退到仓库目录。失败时临时目录会保留
并打印路径以便排查，中断时也可能残留，可手工删除。

自检用 `memory.connect` 建隔离库并写入 3 个状态 / 3 条事件 / 3 条位置 / 1 条用药 /
1 条开合 / 1 条删除日志 / 1 条向量，在端口 0 起服务线程，用 urllib 覆盖新旧页面、
空表、转义/XSS、白名单、limit 夹取、控制台骨架与静态资源（含状态表口述列）、
控制台 JSON API、摄像头占位与抓帧 409、白名单语义、证据端点默认 403 与开启后 200、
目录逃逸，以及真实 `data/memory.db` 和 `data/evidence/` 的 sha256/mtime 前后一致。
通过时打印 `查看器自检：26/26 通过`。