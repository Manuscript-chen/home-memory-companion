"""问答只填词表。位置句不由模型生成。

v2 的两处变化：

- 当前状态表按 `(object_id, instance_id)` 可以有多行。分得开时把每条分记
  已记下的位置都说出来，不把几件合成一件；分不开（`unseparated`）时用
  一句“尚未分开”的临时句，不挑其中一件，也不播具体数量。
- 位置表里 `fine_location_text` 三项（文本、确认时间、确认人）都齐全时，
  位置短语改用这条细位置说明，不再每次提议。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ROOT = _REPO_ROOT

# Q-MEM-4（没有可用照片、多件分不开时老人听到哪一句）还没有定案。
# 下面这句只是临时句：不挑选其中一件、不播具体数量；定案后必须替换，
# 不得把它当成已批准的对外话术。
UNSEPARATED_TEMP = "这件东西现在尚未分开记，我把已经记下的都留着，先不挑其中一件。"
UNSEPARATED_NOTE = "Q-MEM-4 未定：上面是临时句，不是最终对外话术。"

# Q-MEM-4 未定：没有可用照片时的临时中性句，不出现“该时刻”也不指向失效路径。
NO_PHOTO_TEMP = "我不能确定。"
NO_PHOTO_NOTE = "Q-MEM-4 未定：上面是无可用照片时的临时中性句，不是最终对外话术。"


@dataclass(frozen=True)
class EvidenceResolution:
    """照片解析结果（第 10 章“照片什么时候可以提起”）。"""

    path: str | None
    event_ts: str | None
    reason: str
    used_fallback: bool = False


def _default_evidence_roots(root: Path) -> tuple[Path, ...]:
    roots = [root / "data" / "evidence", root / "data" / "acceptance"]
    temp_root = Path(tempfile.gettempdir()).expanduser().resolve(strict=False)
    if os.path.normcase(str(temp_root)) != os.path.normcase(str(root.resolve(strict=False))):
        roots.append(temp_root)
    return tuple(roots)


def _validate_evidence_file(raw_path, root: Path, allowed_roots) -> tuple[str | None, str]:
    """校验路径相对仓库根、不越出允许目录、文件仍在磁盘上。"""
    text = str(raw_path or "").strip()
    if not text:
        return None, "empty"
    normalized = text.replace("\\", "/")
    if (
        normalized.startswith("/")
        or normalized.startswith("//")
        or (len(normalized) > 1 and normalized[1] == ":")
    ):
        return None, "unsafe_path"
    if ".." in PurePosixPath(normalized).parts:
        return None, "unsafe_path"

    base = Path(root).expanduser().resolve(strict=False)
    target = (base / normalized).resolve(strict=False)
    roots = tuple(
        Path(item).expanduser().resolve(strict=False)
        for item in (allowed_roots if allowed_roots is not None else _default_evidence_roots(base))
    )
    in_allowed = False
    for allowed in roots:
        try:
            target.relative_to(allowed)
            in_allowed = True
            break
        except ValueError:
            continue
    if not in_allowed:
        return None, "unsafe_path"
    if not target.is_file():
        return None, "missing_file"
    try:
        rel = target.relative_to(base).as_posix()
    except ValueError:
        rel = normalized
    return rel, "ok"


def _event_ts_for_photo(conn, object_id: str, instance_id: int | None, raw_path: str) -> str | None:
    """按库内事件行核对照片对应的事件时间，绝不从文件名解析时间。"""
    if conn is None or not raw_path:
        return None
    norm = str(raw_path).replace("\\", "/")
    candidates = (raw_path, norm) if norm != raw_path else (raw_path,)
    placeholders = ", ".join("?" for _ in candidates)
    try:
        if instance_id is not None:
            row = conn.execute(
                f"""SELECT ts FROM events
                    WHERE object_id = ? AND instance_id = ?
                      AND source = 'visual' AND evidence_path IN ({placeholders})
                    ORDER BY id DESC LIMIT 1""",
                (object_id, int(instance_id), *candidates),
            ).fetchone()
            if row is not None:
                return row["ts"] if isinstance(row, sqlite3.Row) else row[0]
        row = conn.execute(
            f"""SELECT ts FROM events
                WHERE object_id = ? AND source = 'visual'
                  AND evidence_path IN ({placeholders})
                ORDER BY id DESC LIMIT 1""",
            (object_id, *candidates),
        ).fetchone()
        if row is not None:
            return row["ts"] if isinstance(row, sqlite3.Row) else row[0]
    except sqlite3.OperationalError:
        try:
            row = conn.execute(
                f"""SELECT ts FROM events
                    WHERE object_id = ? AND source = 'visual'
                      AND evidence_path IN ({placeholders})
                    ORDER BY id DESC LIMIT 1""",
                (object_id, *candidates),
            ).fetchone()
            if row is not None:
                return row["ts"] if isinstance(row, sqlite3.Row) else row[0]
        except sqlite3.OperationalError:
            return None
    return None


def resolve_evidence(
    object_id: str,
    state: dict | None,
    conn=None,
    *,
    root: Path | None = None,
    allowed_roots=None,
) -> EvidenceResolution:
    """在回答前确认照片是否仍在磁盘上（计划书第 10 章“照片什么时候可以提起”）。

    步骤：
    1. 检查当前状态行的 `evidence_path`：路径安全且文件仍在时直接可用；
       有数据库连接时从对应事件行核对 `ts`（若旧库找不到对应事件，不附无法核对的时间）；
       无连接时仅对 placed/removed 沿用 `ts_visual`，不把 occluded 更新时间当作照片时间。
    2. 当前路径不可用且提供了 `conn` 时，按事件 id 从新到旧回退查找
       `source='visual'`、`action='placed'` 且文件仍在的最近一行，使用该行自己的 `ts`。
    3. 两步都找不到时返回 `path=None, event_ts=None`，绝不指向失效路径，也不编造时间。
    """
    base = Path(root) if root is not None else ROOT
    instance_id = state.get("instance_id") if isinstance(state, dict) else None
    current_raw = (state.get("evidence_path") or "").strip() if isinstance(state, dict) else ""

    safe_path, status = _validate_evidence_file(current_raw, base, allowed_roots)
    if safe_path is not None:
        if conn is not None:
            ts = _event_ts_for_photo(conn, object_id, instance_id, current_raw)
        elif isinstance(state, dict) and state.get("action_visual") in {"placed", "removed"}:
            ts = state.get("ts_visual")
        else:
            ts = None
        return EvidenceResolution(
            path=safe_path,
            event_ts=ts,
            reason="current" if ts else "current_no_event_ts",
            used_fallback=False,
        )

    first_reason = status
    if conn is not None and object_id:
        rows = []
        try:
            if instance_id is not None:
                rows = conn.execute(
                    """SELECT id, ts, evidence_path FROM events
                       WHERE object_id = ? AND instance_id = ?
                         AND source = 'visual' AND action = 'placed'
                         AND evidence_path IS NOT NULL AND evidence_path != ''
                       ORDER BY id DESC""",
                    (object_id, int(instance_id)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT id, ts, evidence_path FROM events
                       WHERE object_id = ? AND source = 'visual' AND action = 'placed'
                         AND evidence_path IS NOT NULL AND evidence_path != ''
                       ORDER BY id DESC""",
                    (object_id,),
                ).fetchall()
        except sqlite3.OperationalError:
            try:
                rows = conn.execute(
                    """SELECT id, ts, evidence_path FROM events
                       WHERE object_id = ? AND source = 'visual' AND action = 'placed'
                         AND evidence_path IS NOT NULL AND evidence_path != ''
                       ORDER BY id DESC""",
                    (object_id,),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        for row in rows:
            ev_path = row["evidence_path"] if isinstance(row, sqlite3.Row) else row[2]
            ev_ts = row["ts"] if isinstance(row, sqlite3.Row) else row[1]
            fb_path, fb_status = _validate_evidence_file(ev_path, base, allowed_roots)
            if fb_path is not None:
                return EvidenceResolution(
                    path=fb_path,
                    event_ts=ev_ts,
                    reason="fallback_placed",
                    used_fallback=True,
                )
            if first_reason == "empty" and fb_status != "empty":
                first_reason = fb_status

    return EvidenceResolution(path=None, event_ts=None, reason=first_reason, used_fallback=False)


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            ins = cur[-1] + 1
            delete = prev[j] + 1
            sub = prev[j - 1] + (ca != cb)
            cur.append(min(ins, delete, sub))
        prev = cur
    return prev[-1]


def band(confidence):
    if confidence is None or confidence < 0.40:
        return "low"
    if confidence < 0.60:
        return "mid"
    return "high"


def speak_time(ts):
    return f"{int(ts[5:7])}月{int(ts[8:10])}日 {ts[11:16]}"


def _clean(text):
    compact = text.replace(" ", "").replace("？", "").replace("?", "").replace("。", "")
    for suffix in ("在哪里", "在哪", "放哪了", "放哪", "呢"):
        if compact.endswith(suffix) and len(compact) > len(suffix):
            return compact[: -len(suffix)]
    return compact


NO_RECORD = "我没有这个物品的记录。"


def find_object(text, vocab, last_object_id):
    raw = text.replace(" ", "").replace("？", "").replace("?", "").replace("。", "")
    if raw in {"它在哪", "它在哪里", "那个在哪", "那个在哪里", "它呢", "那个呢"}:
        if last_object_id is None:
            return None, "请说出物品的名字。"
        return last_object_id, None

    compact = _clean(text)
    objects = vocab["objects"]
    # 全词表按别名长度从长到短试。否则“家门钥匙”会先被更短的“钥匙”截走。
    ranked = []
    for obj in objects:
        for alias in obj["aliases"]:
            if alias:
                ranked.append((len(alias), obj["id"], alias))
    ranked.sort(key=lambda item: item[0], reverse=True)
    for _, object_id, alias in ranked:
        if alias in compact:
            return object_id, None

    hits = []
    for obj in objects:
        for alias in obj["aliases"]:
            if min(len(alias), len(compact)) < 2:
                continue
            if abs(len(alias) - len(compact)) > 1:
                continue
            if edit_distance(alias, compact) <= 1:
                hits.append(obj["id"])
                break
    hits = list(dict.fromkeys(hits))
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        names = "、".join(_name(vocab, item) for item in hits)
        return None, f"你说的是哪一个：{names}？"
    return None, NO_RECORD


def _name(vocab, object_id):
    for obj in vocab["objects"]:
        if obj["id"] == object_id:
            return obj["canonical_name"]
    return object_id


def _slot(vocab, slot_id):
    if not slot_id:
        return None
    for slot in vocab["slots"]:
        if slot["id"] == slot_id:
            return slot["canonical_name"]
    return None


def _visual(state):
    if not state or not state.get("action_visual"):
        return None
    return {
        "action": state["action_visual"],
        "slot_id": state.get("slot_id_visual"),
        "ts": state.get("ts_visual"),
        "confidence": state.get("confidence_visual"),
    }


def load_fine_locations(conn):
    """读位置表里已确认的细位置，返回 {slot_id: fine_location_text}。

    “已确认”按计划书第 9 章：文本、确认时间、确认人三项一起写过才算。
    位置表不存在或还没同步时返回空映射，调用方按原模板回答。
    """
    try:
        rows = conn.execute(
            "SELECT slot_id, fine_location_text, fine_location_confirmed_at,"
            " fine_location_confirmed_by FROM positions"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    fine = {}
    for row in rows:
        text = (row["fine_location_text"] or "").strip()
        when = (row["fine_location_confirmed_at"] or "").strip()
        who = (row["fine_location_confirmed_by"] or "").strip()
        if text and when and who:
            fine[row["slot_id"]] = text
    return fine


def _place(vocab, slot_id, fine_locations=None):
    """位置短语：已确认细位置优先，否则用词表里的位置名。"""
    if fine_locations and slot_id and fine_locations.get(slot_id):
        return fine_locations[slot_id]
    return _slot(vocab, slot_id)


def speech_differs(state):
    """口述列和视觉列的槽位或动作不一样时才加第二句。"""
    if not state:
        return False
    utterance = (state.get("utterance") or "").strip()
    has_speech = bool(state.get("action_speech") or utterance)
    if not has_speech:
        return False
    if not state.get("action_visual"):
        return True
    if state.get("action_speech") and state["action_speech"] != state["action_visual"]:
        return True
    visual_slot = state.get("slot_id_visual") or ""
    speech_slot = state.get("slot_id_speech") or ""
    if utterance and not speech_slot:
        return True
    if speech_slot and visual_slot and speech_slot != visual_slot:
        return True
    return False


def speech_clause(vocab, state):
    utterance = (state.get("utterance") or "").strip()
    slot_id = state.get("slot_id_speech") or ""
    action = state.get("action_speech")
    if utterance and not slot_id:
        body = utterance[:-1] if utterance.endswith("。") else utterance
        return f"您后来说{body}。"
    slot = _slot(vocab, slot_id)
    if action == "removed":
        return "您后来说已经拿走。"
    if action == "placed" and slot:
        return f"您后来说放在{slot}。"
    if action == "occluded":
        return "您后来说被挡住了。"
    if utterance:
        body = utterance[:-1] if utterance.endswith("。") else utterance
        return f"您后来说{body}。"
    return "您后来说了另一件事。"


def history_slot_question(vocab, slot_ids):
    """备用的第 4 级。只生成一次选择，不把出现次数说成当前位置。"""
    names = []
    for slot_id in slot_ids:
        name = _slot(vocab, slot_id)
        if name and name not in names:
            names.append(name)
    if len(names) < 2:
        return None
    return "你是说" + "，还是".join(names) + "？"


def _visual_sentence(
    name,
    visual,
    vocab,
    fine_locations=None,
    *,
    object_id=None,
    state=None,
    conn=None,
    root=None,
    allowed_roots=None,
):
    level = band(visual["confidence"])
    place = _place(vocab, visual["slot_id"], fine_locations)
    when = speak_time(visual["ts"]) if visual.get("ts") else ""
    status = visual["action"]
    if level == "low" or place is None:
        # 第 10 章：先用 resolve_evidence 核对照片是否仍在磁盘上；
        # 绝不使用“该时刻”或失效路径，无照片时走临时中性句（Q-MEM-4 未定）。
        res = resolve_evidence(
            object_id or "", state, conn=conn, root=root, allowed_roots=allowed_roots
        )
        if res.path and res.event_ts:
            return f"{NO_PHOTO_TEMP}最后一次照片是 {speak_time(res.event_ts)} 的。"
        return NO_PHOTO_TEMP
    if status == "unseparated":
        # 分不开：不挑一件、不播数量。正式原句待 Q-MEM-4 定案。
        return UNSEPARATED_TEMP
    if status == "placed":
        if level == "high":
            return f"摄像头看到{name}在{place}。"
        return f"最后一次摄像头看到{name}是在{place}，时间是 {when}。"
    if status == "removed":
        return f"{name}最后出现在{place}，{when} 被拿走了。"
    if status == "occluded":
        base = f"{name}最后出现在{place}，后来被挡住了，我不能确定还在不在。"
        res = resolve_evidence(
            object_id or "", state, conn=conn, root=root, allowed_roots=allowed_roots
        )
        if res.path and res.event_ts:
            return f"{base}最后一次照片是 {speak_time(res.event_ts)} 的。"
        return base
    return f"我没有{name}的记录。"


def answer(
    text,
    vocab,
    state,
    last_object_id,
    fine_locations=None,
    *,
    conn=None,
    root=None,
    allowed_roots=None,
):
    object_id, early = find_object(text, vocab, last_object_id)
    if early:
        return early, last_object_id
    return (
        sentence_for_states(
            vocab,
            object_id,
            state,
            fine_locations,
            conn=conn,
            root=root,
            allowed_roots=allowed_roots,
        ),
        object_id,
    )


def sentence_for_states(
    vocab,
    object_id,
    states,
    fine_locations=None,
    *,
    conn=None,
    root=None,
    allowed_roots=None,
):
    """按 `get_states` 的多行结果回答。

    - 没有行：没有记录。
    - 只有一行：按原模板。
    - 多行且含 unseparated：说“尚未分开”的临时句，不挑一件、不播数量。
    - 多行且分得开：每条分记各自说一遍，不把几件合成一件。
    """
    if isinstance(states, dict) or states is None:
        states = [states] if states else []
    states = [state for state in states if state]
    name = _name(vocab, object_id)
    if not states:
        return f"我没有{name}的记录。"
    if len(states) == 1:
        return sentence_for_object(
            vocab,
            object_id,
            states[0],
            fine_locations,
            conn=conn,
            root=root,
            allowed_roots=allowed_roots,
        )
    if any(state.get("action_visual") == "unseparated" for state in states):
        return UNSEPARATED_TEMP
    sentences = []
    for state in states:
        sentence = sentence_for_object(
            vocab,
            object_id,
            state,
            fine_locations,
            conn=conn,
            root=root,
            allowed_roots=allowed_roots,
        )
        if sentence not in sentences:
            sentences.append(sentence)
    return "".join(sentences)


def sentence_for_object(
    vocab,
    object_id,
    state,
    fine_locations=None,
    *,
    conn=None,
    root=None,
    allowed_roots=None,
):
    """按节点 H 的表填句子。节点 H2 召回到唯一物品 id 后也走这里，不另写一套位置句。"""
    name = _name(vocab, object_id)
    visual = _visual(state)
    if visual is None:
        if speech_differs(state):
            return f"摄像头没有{name}的记录。{speech_clause(vocab, state)}"
        return f"我没有{name}的记录。"
    sentence = _visual_sentence(
        name,
        visual,
        vocab,
        fine_locations,
        object_id=object_id,
        state=state,
        conn=conn,
        root=root,
        allowed_roots=allowed_roots,
    )
    if speech_differs(state):
        sentence += speech_clause(vocab, state)
    return sentence
