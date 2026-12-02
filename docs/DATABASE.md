# 数据库结构说明（v2 语义）

本文件说明 `参考实现/data/memory.db` 这类的记忆库里有哪些表、每张表做什么、彼此怎么对应，以及**只读**的查看方法。字段定义以代码为准：`参考实现/memory.py`（`*_SQL` 常量）、`参考实现/positions.py`（`positions` 表）。

- 这份文件描述的是**表结构与读写语义**，不是运行证据；A0/A1/A2 的证据在 `验收报告-v2.md`。
- 库里没有声明外键约束（SQLite 未启用 `FOREIGN KEY`），下面的"关联"都是**逻辑关联**，由代码保证，不能指望数据库替你拦错。
- 查看数据请用只读查看器（`docs/VIEWER.md`）或本文末尾的 `SELECT`；不要用写库工具打开真实库。

## 1. 表清单（13 张）

| 表 | 一句话用途 | 主键 / 关键列 | 逻辑关联 |
| --- | --- | --- | --- |
| `events` | 每条事件一行：谁（物品第几件）在哪个槽位、什么动作、来自视觉还是口述、置信度、证据照片 | `id` PK；`ts`、`object_id`、`instance_id`、`slot_id`、`action`、`source`、`confidence`、`cam_id`、`evidence_path` | `object_id`+`instance_id` 对应 `object_states`；`evidence_path` 指向 `data/evidence/` 下的 JPG |
| `object_states` | 当前状态一行一件：视觉 7 列 + 口述 4 列分开存，互不覆盖 | PK `(object_id, instance_id)`；`slot_id_visual`、`action_visual`、`ts_visual`、`confidence_visual`、`evidence_path`、`slot_id_speech`、`action_speech`、`ts_speech`、`utterance`、`updated_at` | 由 `events` 归并而来；`slot_id_*` 指向 `positions.slot_id` |
| `object_states_legacy` | v1 单列表改名后原样保留（迁移时 `ALTER TABLE ... RENAME TO`），不改不删 | 与 v1 同构（`object_id` PK、`visual_*`/`speech_*` 列） | 仅作历史留存，新代码不读 |
| `positions` | 位置表：每个槽位对着哪片区域、安装角/高度、回答用位置名、细位置三项 | PK `slot_id`；`cam_id`、`area_name`、`install_corner`、`install_height_m`、`tilt_deg`、`coverage_note`、`install_photo_path`、`answer_place_name`、`fine_location_text`、`fine_location_confirmed_at`、`fine_location_confirmed_by` | 由 `config/positions.yaml` 同步（`positions.sync_from_file`）；`events.slot_id`、`object_states.slot_id_*` 引用的就是这里的 `slot_id` |
| `speech_confirms` | 口述复述的确认记录：本人说了什么、系统复述成什么、是否同意 | `confirm_id` PK；`object_id`、`instance_id`、`utterance`、`restatement_text`、`agreed`、`confirmed_at`、`event_id` | `event_id` → `events.id`（同意时落的那条口述事件） |
| `alias_changes` | 叫法变更日志：新增/撤回某个别名、谁确认、撤回哪一条 | `change_id` PK；`object_id`、`alias_text`、`action`、`confirmed_at`、`confirmed_by`、`withdrawn`、`source_change_id` | `source_change_id` → `alias_changes.change_id`（撤回指向原记录） |
| `medication_watchlist` | 用药清单与梳理时间；"已服"只记本人自述 | `watch_id` PK；`medicine_name`、`prescription_text`、`dose_time`、`confirmed_at`、`confirmed_by`、`last_review_at`、`next_review_at`、`taken`、`taken_source`、`taken_at` | 不与其他表外键相连；`taken_source` 只接受 `self_report` |
| `event_deletions` | 删除日志表（**只建表**，删除流程未定） | `deletion_id` PK；`event_id`、`object_id`、`instance_id`、`event_ts`、`reason`、`deleted_at` | `event_id` → `events.id`（记录的是"哪条被删"） |
| `open_close_events` | 磁簧/门磁开合消息的追加记录 | `id` PK；`ts`、`room`、`device`、`state`、`topic` | 无；按 `home/{room}/{device}/{state}` 校验后追加，不去重 |
| `recall_vectors` | 向量召回用的行：规范句/别名句的 embedding | `vector_id` PK；`kind`、`event_id`、`object_id`、`instance_id`、`source_text`、`embedding`、`created_at` | `event_id` → `events.id`；`kind` 为 `event` 或 `alias` |
| `recall_log` | 问答日志：问了什么、走哪条路、命中哪个物品 | `id` PK；`ts`、`question`、`path`、`object_id` | 只在 `ask.py` 命令行入口写；语音轮不写 |
| `plans` | 到点要做的事与完成状态 | `id` PK；`title`、`due_ts`、`done`、`done_source`、`confirm_ts` | 无；完成只认本人确认 |
| `session` | 会话键值（如上次问到的物品） | PK `key`；`value` | 无 |

## 2. 关系图

```mermaid
erDiagram
    events ||--o{ event_deletions : "event_id"
    events ||--o{ recall_vectors : "event_id"
    events ||--o{ speech_confirms : "event_id"
    object_states }o--|| events : "object_id + instance_id"
    positions ||--o{ object_states : "slot_id → slot_id_visual"
    positions ||--o{ events : "slot_id"
    alias_changes ||--o{ alias_changes : "source_change_id"

    events {
        INTEGER id PK
        TEXT ts
        TEXT object_id
        INTEGER instance_id
        TEXT slot_id
        TEXT action
        TEXT source
        REAL confidence
        TEXT cam_id
        TEXT evidence_path
    }
    object_states {
        TEXT object_id PK
        INTEGER instance_id PK
        TEXT slot_id_visual
        TEXT action_visual
        TEXT ts_visual
        REAL confidence_visual
        TEXT evidence_path
        TEXT slot_id_speech
        TEXT action_speech
        TEXT ts_speech
        TEXT utterance
        TEXT updated_at
    }
    positions {
        TEXT slot_id PK
        TEXT cam_id
        TEXT area_name
        TEXT answer_place_name
        TEXT fine_location_text
        TEXT fine_location_confirmed_at
        TEXT fine_location_confirmed_by
    }
```

Mermaid 不支持复合主键标注，这里把 `object_states` 画成 `object_id PK` + `instance_id PK` 两行，实际主键是这两列的组合。`object_states_legacy`、`medication_watchlist`、`open_close_events`、`recall_log`、`plans`、`session` 没有参与连线。

## 3. 语义要点

### 3.1 视觉与口述分列，互不覆盖

`object_states` 的 11 个数据列里，视觉 5 列（`slot_id_visual`、`action_visual`、`ts_visual`、`confidence_visual`、`evidence_path`）+ 口述 4 列（`slot_id_speech`、`action_speech`、`ts_speech`、`utterance`）**各写各的**：

- 视觉写入只更新视觉列，口述写入只更新口述列；两者都动 `updated_at`。
- 回答问题时视觉优先（视觉更"客观"），视觉缺失才用口述；口述原文另存，用于回问。
- 视觉与口述说不到一起时，不把口述覆盖到视觉列，也不写"冲突"。

### 3.2 动作取值范围

| 来源 | 允许的动作 | 说明 |
| --- | --- | --- |
| 视觉（`source='visual'`） | `placed`、`removed`、`occluded`、`unseparated` | 由 `memory.VISUAL_ACTIONS` 校验，非法值抛 `ValueError` |
| 口述（`source='speech'`） | `placed`、`removed` | 由 `memory.SPEECH_ACTIONS` 校验；Q-MEM-3 未定，口述侧暂不接受 `occluded`/`unseparated` |

库里没有 `CHECK` 约束，取值靠 `memory.apply_event` 拦；绕过它直接 `INSERT` 可以写进非法值，检查脚本与查看器不认这种行。

### 3.3 `unseparated` 不是"冲突"

"两件同类东西叠在一起、编号分不稳"记 `unseparated`（尚未分开），**不是** `conflict`：

- 每条轨迹各发一次 `unseparated`，轨迹不关闭；分开后正常发 `placed`。
- `unseparated` 事件不存照片（`evidence_path` 必须为空）。
- 查看器把它显示成"尚未分开"（warn 色）；问答遇到含 `unseparated` 的多行状态，说"尚未分开"的临时句，不挑一件、不报数量（Q-MEM-4 未定，这句不是最终话术）。
- v1 库里的 `conflict` 在迁移时映射为 `unseparated`。

### 3.4 `object_states` 是复合主键

主键 `(object_id, instance_id)`：`keys` 的第 1 件和第 2 件是两行。`instance_id` 从 1 起，必须是正整数；`events.instance_id` 默认 1（v1 数据迁移后都是 1）。`object_states.instance_id` 有 `NOT NULL DEFAULT 1`，迁移时若主键不是这两列会报 `MigrationError`。

### 3.5 `recall_vectors` 与 `enabled` 开关

- `config/recall.yaml` 的 `enabled` 是总开关（出厂 `true`）。
- `enabled: false` 时：提问不做向量计算、写事件也不写新向量行；**旧向量行保留不删**，也不清 `recall_vectors`。
- 关掉后问答退回精确匹配（"有没有这个名字的记录"这条路），不报错、不假装召回。
- 向量模型与 `score_floor`/`score_gap` 还没用本户问句标定（临时初值 0.55 / 0.05），查看器里的向量行数**不能**当问答质量指标。

### 3.6 时间与路径格式

- `ts` 是本机墙上时钟，格式 `YYYY-MM-DDTHH:MM:SS`，**不带时区**。
- `evidence_path` 是相对仓库根的 POSIX 路径（如 `data/evidence/cam_entry-keys-placed-2026-11-18T080241.jpg`），不是绝对路径。
- `occluded`/`unseparated` 不写照片；写图失败时事件仍入库、`evidence_path` 留空。

## 4. 真实库现在的样子（v1 结构）

`参考实现/data/memory.db`（size 2248704，sha256 `9e497aa7…c37b646`）**还没有迁移到 v2**：

- 有：`events`（含 `source`，**没有** `instance_id`）、`object_states`（v1 列名 `visual_slot_id`/`visual_action`/…，**没有** `instance_id`）、`plans`、`recall_log`、`session`，以及旧的 `alias_vec`、`vec_events*`（`vec0` 虚拟表，本机缺扩展，查看器标"不可统计"）。
- 没有：`positions`、`speech_confirms`、`alias_changes`、`medication_watchlist`、`event_deletions`、`open_close_events`、`recall_vectors`、`object_states_legacy`。
- 所以用真实库打开查看器时，这些页显示"暂无记录"，概览页会提示"当前库仍是 v1 结构"；查看器只做旧列名兼容显示，**不改库、不迁移**。
- v2 结构出现在隔离库里（`data/acceptance/<tag>-<时间戳>/memory.db`），第一次用 v2 代码打开旧库时会在事务里一次性迁移：`events` 加 `source`、`instance_id`，`object_states` 改名 `object_states_legacy` 后重建，旧行按第 1 件迁入。真机/真实库迁移前先手工备份，迁移后 sha256 会变属预期。

## 4.1 查看器如何呈现各表与关联

只读控制台（`docs/VIEWER.md`）不改表语义，只是把行显示出来。它呈现数据的三条规矩：

- **只 `SELECT`，不做二次推断**：不把 `events` 重新聚合成"当前状态"，不根据历史猜现在在哪，不在视觉列与口述列之间互相覆盖。
- **缺什么就说什么**：缺列显示"—"、缺表显示"暂无记录"、虚拟表缺扩展显示"不可统计"，不补默认值、不建表、不迁移。
- **关联靠列名，不靠外键**：下面这些"连起来"只是同一列值对上，数据库没有外键约束替它拦错。

| 表 | 控制台里出现在哪 | 读法 |
| --- | --- | --- |
| `events` | 历史时间线、概览"最近事件"、摄像头卡的"最近事件"、旧版 `/events` | 按 `id` 倒序；筛选是 `object_id` / `action` / 日期字符串的等值匹配；`source` 决定来源徽章（`visual`→摄像头、`speech`→口述） |
| `object_states` | 概览"当前状态"11 列、旧版 `/overview` 的当前状态表 | 按 `object_id, instance_id` 排序；视觉 5 列与口述 3 列（动作/时间/原话）分开显示；口述未确认时显示"—"，不写"应该在哪" |
| `object_states_legacy` | 只在原始表 `/table?name=object_states_legacy` 里 | 迁移留下的旧表，原样显示，不进任何卡片 |
| `positions` | 概览的"位置"计数、旧版 `/positions`、当前状态的"细位置"列 | 一行一个槽位；当前状态里的细位置取该槽位 `fine_location_text` 等三项都已填的行，否则显示"未确认"；照片列只显示路径文字 |
| `speech_confirms` | 原始表 `/table?name=speech_confirms` | 口述复述的确认记录，不在卡片里汇总 |
| `alias_changes` | 原始表 `/table?name=alias_changes` | 叫法变更日志；白名单页显示的叫法来自 `config/vocab.yaml`，不是这张表 |
| `medication_watchlist` | 概览"待梳理用药"、旧版 `/medications` | 按 `next_review_at` 排序；到期标"待梳理"；"已服"只显示 `taken` 与 `taken_source`（只认 `self_report`） |
| `event_deletions` | 概览"删除"计数、旧版 `/deletions` | 只读日志，不提供删除按钮；`event_id` 指向"哪条事件被记了删除" |
| `open_close_events` | 概览"开合"计数、旧版 `/open-close` | 追加日志；页面注明"行数不是开合次数" |
| `recall_vectors` | 概览"向量"计数、旧版 `/vectors` | 总数 + 按 `kind` 分组 + 最近 30 行；不判断召回质量 |
| `recall_log` | 原始表 `/table?name=recall_log` | 问答日志，只在 `ask.py` 命令行入口写；语音轮不写 |
| `plans` | 原始表 `/table?name=plans` | 到点要做的事，尚未接入页面卡片 |
| `session` | 原始表 `/table?name=session` | 键值对，调试用 |

关联在页面上的具体表现：

| 关联 | 页面上怎么体现 |
| --- | --- |
| `events.object_id` + `instance_id` ↔ `object_states` 同两列 | 同一物品同一件的事件与状态对得上"分记 #1/#2"；不合并、不互相覆盖 |
| `events.slot_id` / `object_states.slot_id_*` → `positions.slot_id` | 事件与状态显示槽位名（如 `entry.cabinet.top`）；位置页显示该槽位的区域名与回答用位置名 |
| `events.evidence_path` → `data/evidence/` 下的 JPG | 只在 `--evidence` 下变成缩略图；文件不在则 `missing`、事件没记照片则 `not_stored`、没开 `--evidence` 则 `disabled` |
| `event_deletions.event_id` → `events.id` | 删除日志显示"哪条事件被记了删除"，事件本身仍在时间线里（本轮没有删除器） |
| `speech_confirms.event_id` → `events.id` | 只用于核对"同意时落的那条口述事件"，不在卡片里展示 |
| `recall_vectors.event_id` / `object_id` / `instance_id` | 向量页显示来源句与所属物品；`kind` 区分事件句与别名句 |

摄像头的三张卡片**不来自数据库**，而是读 `--root` 下 `config/sites.yaml` 的三路配置，再与 `events.cam_id` 对出"最近事件"；状态只有占位/离线/就绪三种，`online` 恒为 `null`（不做在线探测）。所以真实库还是 v1 时，摄像头页照样能显示配置，但历史为空、抓帧被拒。

## 5. 只读查询示例

全部是 `SELECT`，可以直接在查看器的 `/table?name=` 页对照，或用只读方式连库执行（`sqlite3` 命令行请加 `file:...?mode=ro`）。

当前状态（按物品、分记排序）：

```sql
SELECT object_id, instance_id,
       slot_id_visual, action_visual, ts_visual, confidence_visual,
       slot_id_speech, action_speech, ts_speech, utterance,
       updated_at
FROM object_states
ORDER BY object_id, instance_id;
```

最近事件：

```sql
SELECT id, ts, object_id, instance_id, slot_id, action, source,
       confidence, cam_id, evidence_path
FROM events
ORDER BY id DESC
LIMIT 20;
```

某一物品的分记情况（例：`keys`）：

```sql
SELECT object_id, instance_id, slot_id_visual, action_visual, ts_visual
FROM object_states
WHERE object_id = 'keys'
ORDER BY instance_id;
```

用药到期（日期字符串与 `ts` 同格式，可直接比）：

```sql
SELECT watch_id, medicine_name, dose_time, next_review_at, taken, taken_source
FROM medication_watchlist
WHERE next_review_at IS NOT NULL
  AND next_review_at <= '2026-11-30T00:00:00'
ORDER BY next_review_at;
```

开合记录（最近 50 条）：

```sql
SELECT id, ts, room, device, state, topic
FROM open_close_events
ORDER BY id DESC
LIMIT 50;
```

某物品的向量行（按 `kind` 分）：

```sql
SELECT vector_id, kind, event_id, instance_id, source_text, created_at
FROM recall_vectors
WHERE object_id = 'keys'
ORDER BY kind, vector_id;
```

## 6. 未定与未实现（不得写成已定）

| 项 | 现状 | 相关条目 |
| --- | --- | --- |
| 12:12 删除规则 | 只冻结了正文文字：到点删除"当天之前的旧事件"这类约定有描述，但**没有自动删除器**，也没有定时任务；本轮不写代码、不在真实库或正在使用的证据目录上删任何东西 | Q-DEL-1 |
| 整库清除入口 | 没有对外命令；`memory.clear_all_for_tests` 只清隔离库（先 `assert_isolated`），且**不清**用药清单、`positions` 与 `event_deletions` | Q10 |
| `event_deletions` 日志 | 只建了表；删除流程与日志写入等 Q-DEL-1 定案 | Q-DEL-1 |
| `object_states_legacy` 去留 | 迁移后原样保留、不读不删；什么时候清、要不要清未定 | Q-MEM-9 |
| 口述动作扩展 | 口述只接受 `placed`/`removed`；要不要允许 `occluded`/`unseparated` 未定 | Q-MEM-3 |

另：数据库里没有用户账号、没有加密、没有登录态；这些不在本轮（Q-PE-*、Q-I-* 未定）。

## 7. 相关文件

- 建表与迁移：`参考实现/memory.py`（`EVENTS_SQL`、`STATES_SQL`、`migrate`）
- 位置表：`参考实现/positions.py`（`FIELDS`、`CREATE TABLE positions`）
- 只读查看器：`docs/VIEWER.md`、`参考实现/webapp/server.py`、`参考实现/checks/check_viewer.py`
- 字段定稿：`计划书-锁定表.md` 表 36–45（表号 = `项目说明书.md` 表号 − 1）