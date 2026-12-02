"""节点 H 四类对话入口与待确认状态机（计划书第 9、10 章）。

将老人或家属的一句中文分为四类（均不调用细位置提出程序）：
1. query      — 提问找物（默认兜底；拿不准一律当问句，只读不写库）
2. statement  — 待确认陈述（先复述、待明确同意后再调 memory.confirm_speech 写述列）
3. alias      — 叫法学习与撤回（先确认、再调 vocab_ops 先写库后写词表，不改标准名与检测名单）
4. medication — 用药追问（缺药名/医嘱/时间点任一项不入库，三项齐全并确认后写 medication_watchlist；
                已服只认 self_report；“药盒在哪”走 query 不进本类）

未确认的陈述、叫法或用药说明只留在内存的 DialogSession 里；取消、重按或改问新问题时一律丢弃，
绝不入库。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import re
from dataclasses import dataclass, field
from pathlib import Path

import memory
import vocab_ops
from answer import _name, _place, _slot

# 明确的肯定/否定回复（用于等待确认轮）
YES_EXACT = frozenset({
    "是", "是的", "对", "对的", "没错", "好", "好的", "可以", "行", "嗯",
    "确定", "同意", "记下", "记下来", "就这样", "是的记下来", "对记下来",
})
NO_EXACT = frozenset({
    "不是", "不对", "错了", "算了", "不要", "取消", "别记", "不用", "不行",
    "没", "没有", "不是这样", "不对重来", "不记",
})

# 明确属于“位置提问”的信号（命中则绝不当成陈述或用药追问）
LOCATION_QUERY_HINTS = ("在哪", "哪里", "哪儿", "放哪", "搁哪", "找一下", "找找")
QUESTION_END_HINTS = ("吗", "呢", "？", "?", "怎么", "什么", "哪个", "哪一个")

# 明确属于“陈述动作”的词
PLACED_VERBS = ("放在了", "放到了", "放进了", "放回了", "搁在了", "放在", "放到", "放进", "放回", "搁在", "搁到", "放那了")
REMOVED_VERBS = ("拿走了", "取走了", "带走了", "收走了", "收起来了", "已经拿走", "拿掉了")
OCCLUDED_VERBS = ("被挡住了", "挡住了", "盖住了", "被盖住了")

# 用药追问 / 口述服药正则
_MED_ASK_RE = re.compile(
    r"(?:有没有吃|吃过|吃了没|吃了吗|服了吗|服了没|忘没忘吃|记得吃|今天吃|刚才吃|早上吃|晚上吃)"
    r"([^，。！？?]*?药[^，。！？?]*|[^，。！？?]{1,12})?"
)
_MED_TAKEN_RE = re.compile(
    r"^(?:我)?(?:已经|刚|刚才|今天)?(?:吃过|吃了|服过|服了)(.+?)(?:了)?$"
)

# 叫法学习 / 撤回正则
_ALIAS_ADD_PATTERNS = (
    re.compile(r"^(?:以后)?(?:我说的?|把)?[\"“']?([^\"”'，。！？?]{1,20})[\"”']?(?:就是|指的是|叫作|叫做)[\"“']?([^\"”'，。！？?]{1,20})[\"”']?$"),
    re.compile(r"^给[\"“']?([^\"”'，。！？?]{1,20})[\"”']?(?:加个叫法|添加叫法|加叫法)(?:叫|叫做|是)?[\"“']?([^\"”'，。！？?]{1,20})[\"”']?$"),
    re.compile(r"^把[\"“']?([^\"”'，。！？?]{1,20})[\"”']?(?:也)?(?:叫成|叫做|称为)[\"“']?([^\"”'，。！？?]{1,20})[\"”']?$"),
)
_ALIAS_WITHDRAW_PATTERNS = (
    re.compile(r"^(?:撤回|取消|删除)[\"“']?([^\"”'，。！？?]{1,20})[\"”']?的叫法[\"“']?([^\"”'，。！？?]{1,20})[\"”']?$"),
    re.compile(r"^不要把[\"“']?([^\"”'，。！？?]{1,20})[\"”']?当成[\"“']?([^\"”'，。！？?]{1,20})[\"”']?了?$"),
)

# 常见药盒/容器词：提到这些词问位置时必须走 query
_CONTAINER_WORDS = ("药盒", "药箱", "药盒子", "吃药的盒子", "装药的")


@dataclass
class PendingAction:
    kind: str  # "statement" | "alias_add" | "alias_withdraw" | "medication_add" | "medication_taken"
    payload: dict = field(default_factory=dict)
    restatement: str = ""


class DialogSession:
    """一次交互会话的待确认内存态（不落库；取消/重按/新轮即丢弃）。"""

    def __init__(self) -> None:
        self.pending: PendingAction | None = None

    def cancel_pending(self) -> bool:
        """取消或重按时丢弃所有未确认的陈述、叫法或用药说明，不入库。"""
        had = self.pending is not None
        self.pending = None
        return had


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "").strip())


def _strip_punct(text: str) -> str:
    return re.sub(r"[，。！？、；：,.!?;:…—－\"'“”‘’（）()]+", "", text).strip()


def _match_vocab_object(text: str, vocab: dict) -> tuple[str | None, list[str]]:
    """按别名从长到短查找词表物品，返回 (唯一命中 id 或 None, 所有命中 id 列表)。"""
    ranked = []
    for obj in vocab.get("objects", []):
        names = [obj.get("canonical_name", "")] + list(obj.get("aliases") or [])
        for alias in names:
            alias = str(alias or "").strip()
            if alias:
                ranked.append((len(alias), obj["id"], alias))
    ranked.sort(key=lambda item: item[0], reverse=True)
    hits = []
    for _, obj_id, alias in ranked:
        if alias in text and obj_id not in hits:
            hits.append(obj_id)
    if len(hits) == 1:
        return hits[0], hits
    return None, hits


def _match_vocab_slot(text: str, vocab: dict, fine_locations: dict | None = None) -> str:
    """查找词表中已登记的槽位或已确认细位置，找不到返回空串（绝不编造 slot_id）。"""
    ranked = []
    if fine_locations:
        for slot_id, fine_text in fine_locations.items():
            fine_text = str(fine_text or "").strip()
            if fine_text:
                ranked.append((len(fine_text), slot_id, fine_text))
    for slot in vocab.get("slots", []):
        names = [slot.get("canonical_name", "")] + list(slot.get("aliases") or [])
        for alias in names:
            alias = str(alias or "").strip()
            if alias:
                ranked.append((len(alias), slot["id"], alias))
    ranked.sort(key=lambda item: item[0], reverse=True)
    for _, slot_id, alias in ranked:
        if alias in text:
            return slot_id
    return ""


def _parse_alias_intent(raw: str, vocab: dict) -> dict | None:
    compact = _clean_text(raw).rstrip("。！!")
    # 1. 撤回叫法
    for idx, pattern in enumerate(_ALIAS_WITHDRAW_PATTERNS):
        match = pattern.match(compact)
        if not match:
            continue
        left, right = _strip_punct(match.group(1)), _strip_punct(match.group(2))
        if idx == 0:
            target_text, alias_text = left, right
        else:
            alias_text, target_text = left, right
        obj_id, hits = _match_vocab_object(target_text, vocab)
        return {
            "op": "withdraw",
            "object_id": obj_id,
            "hits": hits,
            "target_text": target_text,
            "alias_text": alias_text,
        }
    # 2. 添加叫法
    for idx, pattern in enumerate(_ALIAS_ADD_PATTERNS):
        match = pattern.match(compact)
        if not match:
            continue
        left, right = _strip_punct(match.group(1)), _strip_punct(match.group(2))
        if idx == 1:
            # 给 <已有物品> 加个叫法叫 <新叫法>
            target_text, alias_text = left, right
        elif idx == 2:
            # 把 <已有物品> 叫做 <新叫法> 或 把 <新叫法> 叫做 <已有物品>
            left_id, left_hits = _match_vocab_object(left, vocab)
            right_id, right_hits = _match_vocab_object(right, vocab)
            if left_id and not right_id:
                target_text, alias_text = left, right
                obj_id, hits = left_id, left_hits
            else:
                target_text, alias_text = right, left
                obj_id, hits = right_id, right_hits
            return {
                "op": "add",
                "object_id": obj_id,
                "hits": hits,
                "target_text": target_text,
                "alias_text": alias_text,
            }
        else:
            # <新叫法> 就是 <已有物品>
            target_text, alias_text = right, left
        obj_id, hits = _match_vocab_object(target_text, vocab)
        return {
            "op": "add",
            "object_id": obj_id,
            "hits": hits,
            "target_text": target_text,
            "alias_text": alias_text,
        }
    return None


def _is_medication_query(raw: str) -> bool:
    compact = _clean_text(raw)
    if any(hint in compact for hint in LOCATION_QUERY_HINTS):
        return False
    if any(word in compact for word in _CONTAINER_WORDS):
        return False
    # 必须出现明确的“吃/服 + 药”或询问吃没吃某药
    has_intake_ask = any(
        token in compact
        for token in (
            "有没有吃", "吃了吗", "吃了没", "吃过", "服了吗", "服了没",
            "忘没忘吃", "忘了吃", "吃没吃", "服药",
        )
    )
    has_med_word = ("药" in compact) or ("片" in compact) or ("胶囊" in compact) or ("胰岛素" in compact)
    if has_intake_ask and has_med_word:
        return True
    if _MED_TAKEN_RE.match(_strip_punct(compact)) and has_med_word:
        return True
    return False


def _extract_medication_fields(text: str, existing: dict | None = None) -> dict:
    """从自然中文中提取药名、医嘱说明、吃药时间点（只提取明确给出的字段）。"""
    data = dict(existing or {})
    cleaned = str(text or "").strip()

    # 时间点：如 08:00 / 8点 / 早上8点 / 晚饭后 / 每天早上 / 睡前
    if not data.get("dose_time"):
        m_hhmm = re.search(r"(\d{1,2}[:：]\d{2})", cleaned)
        m_oclock = re.search(r"((?:早上|上午|中午|下午|晚上|睡前|饭前|饭后)?\d{1,2}点(?:半|\d{1,2}分)?)", cleaned)
        m_period = re.search(r"(早饭前|早饭后|午饭前|午饭后|晚饭前|晚饭后|饭前|饭后|睡前|早上|上午|中午|晚上)", cleaned)
        if m_hhmm:
            data["dose_time"] = m_hhmm.group(1).replace("：", ":")
        elif m_oclock:
            data["dose_time"] = m_oclock.group(1)
        elif m_period:
            data["dose_time"] = m_period.group(1)

    # 医嘱说明：如 每天一次 / 每次两片 / 一次一粒 / 医嘱是...
    if not data.get("prescription_text"):
        m_explicit = re.search(r"医嘱(?:是|写|说|为)?[:：]?([^，。；,;]+)", cleaned)
        m_dosage = re.search(
            r"((?:每天|每日|一日|早晚|每次|一次)[一二两三四五六七八九十\d]+[次片粒颗袋毫升包][^，。；,;]*)",
            cleaned,
        )
        if m_explicit:
            data["prescription_text"] = m_explicit.group(1).strip()
        elif m_dosage:
            data["prescription_text"] = m_dosage.group(1).strip()

    # 药名：如 降压药、阿司匹林、降糖药、感冒药 等
    if not data.get("medicine_name"):
        m_named = re.search(r"(?:药名(?:是|叫)?|吃的是|叫)[:：]?([^\s，。！？?,;]{2,14})", cleaned)
        m_med_token = re.search(r"([\u4e00-\u9fff]{1,6}(?:药|片|胶囊|颗粒|口服液|滴丸)|阿司匹林|二甲双胍|氨氯地平|硝苯地平|胰岛素|洛汀新)", cleaned)
        if m_named:
            cand = m_named.group(1).strip()
            if cand not in {"药", "吃药", "什么药"}:
                data["medicine_name"] = cand
        elif m_med_token:
            cand = m_med_token.group(1).strip()
            # 去掉前面的动词前缀（如“有没有吃降压药” -> “降压药”）
            for prefix in ("有没有吃", "今天吃", "刚才吃", "我吃了", "吃了", "吃过", "吃", "服了", "服过", "服", "的"):
                if cand.startswith(prefix) and len(cand) > len(prefix):
                    cand = cand[len(prefix):]
            if cand and cand not in {"药", "吃药", "什么药", "这个药", "那个药"}:
                data["medicine_name"] = cand

    return data


def _parse_statement(raw: str, vocab: dict, fine_locations: dict | None = None) -> dict | None:
    compact = _clean_text(raw)
    if not compact:
        return None
    # 含位置提问词或问句标记一律不当成陈述（第 10 章：拿不准先当问句处理）
    if any(hint in compact for hint in LOCATION_QUERY_HINTS):
        return None
    if any(hint in compact for hint in QUESTION_END_HINTS):
        return None

    action = None
    if any(verb in compact for verb in OCCLUDED_VERBS):
        action = "occluded"
    elif any(verb in compact for verb in REMOVED_VERBS):
        action = "removed"
    elif any(verb in compact for verb in PLACED_VERBS):
        action = "placed"
    else:
        return None

    obj_id, hits = _match_vocab_object(compact, vocab)
    slot_id = _match_vocab_slot(compact, vocab, fine_locations)
    return {
        "object_id": obj_id,
        "hits": hits,
        "action": action,
        "slot_id": slot_id,
        "utterance": str(raw).strip(),
    }


def classify_intent(text: str, vocab: dict, pending: PendingAction | None = None) -> str:
    """把一句中文归类为 confirm_yes / confirm_no / medication_fill / alias / medication / statement / query。"""
    compact = _strip_punct(_clean_text(text))
    if pending is not None:
        if compact in YES_EXACT:
            return "confirm_yes"
        if compact in NO_EXACT:
            return "confirm_no"
        if pending.kind == "medication_add" and pending.payload.get("missing"):
            if not any(hint in _clean_text(text) for hint in LOCATION_QUERY_HINTS):
                return "medication_fill"
    if _parse_alias_intent(text, vocab) is not None:
        return "alias"
    if _is_medication_query(text):
        return "medication"
    if _parse_statement(text, vocab) is not None:
        return "statement"
    return "query"


def _restatement_for_statement(vocab: dict, parsed: dict, fine_locations: dict | None = None) -> str:
    name = _name(vocab, parsed["object_id"])
    action = parsed["action"]
    slot_id = parsed["slot_id"]
    place = _place(vocab, slot_id, fine_locations) if slot_id else None
    if action == "removed":
        return f"您是说{name}已经拿走了，是不是这样？"
    if place:
        return f"您是说把{name}放在了{place}，是不是这样？"
    body = parsed["utterance"].rstrip("。！？!?")
    return f"您是说关于{name}：{body}（未登记具体位置），是不是这样？"


def _medication_missing(fields: dict) -> list[str]:
    missing = []
    if not str(fields.get("medicine_name") or "").strip():
        missing.append("是什么药")
    if not str(fields.get("prescription_text") or "").strip():
        missing.append("医嘱怎么写")
    if not str(fields.get("dose_time") or "").strip():
        missing.append("什么时间点吃")
    return missing


def _medication_restatement(fields: dict) -> str:
    return (
        f"您要记下的用药是：{fields['medicine_name']}，"
        f"医嘱是{fields['prescription_text']}，"
        f"吃药时间是{fields['dose_time']}，是不是这样？"
    )


def handle_turn(
    conn,
    vocab: dict,
    text: str,
    last_object_id: str | None,
    *,
    dialog: DialogSession | None = None,
    fine_locations: dict | None = None,
    vocab_path: str | Path | None = None,
    confirmed_by: str = "老人",
    now: str | None = None,
) -> tuple[str, str | None, str] | None:
    """处理非 query 的三类入口及确认轮；若属于普通提问返回 None，交回 ask_once 走位置查询。

    返回 (回答文本, 新的上一件物品, 路径标签)。
    不调用细位置提出程序；未确认前绝不写入 events / object_states / alias_changes / medication_watchlist。
    """
    ts_now = now or memory.now_ts()
    pending = dialog.pending if dialog is not None else None
    intent = classify_intent(text, vocab, pending=pending)

    # ------------------------------------------------------------ 1. 确认 / 拒绝
    if intent == "confirm_yes" and pending is not None and dialog is not None:
        dialog.pending = None
        if pending.kind == "statement":
            p = pending.payload
            memory.confirm_speech(
                conn,
                ts=ts_now,
                object_id=p["object_id"],
                instance_id=p.get("instance_id", 1),
                utterance=p["utterance"],
                restatement_text=pending.restatement,
                agreed=1,
                confirmed_at=ts_now,
                slot_id=p["slot_id"],
                action=p["action"],
                confirmed_by=confirmed_by,
            )
            name = _name(vocab, p["object_id"])
            return f"好的，我已经把您说的{name}记在口述记录里了。", p["object_id"], "口述确认"

        if pending.kind == "alias_add":
            p = pending.payload
            try:
                vocab_ops.add_alias(
                    conn,
                    p["object_id"],
                    p["alias_text"],
                    confirmed_at=ts_now,
                    confirmed_by=confirmed_by,
                    vocab_path=vocab_path,
                )
            except vocab_ops.AliasSyncError as exc:
                return f"提醒：库与词表文件两处可能不一致，尚未确认学到（{exc}）。", last_object_id, "叫法学习失败"
            except ValueError as exc:
                return f"没有添加这个叫法：{exc}。", last_object_id, "叫法学习"
            # 同步更新内存词表，方便当前会话立即可匹配
            for obj in vocab.get("objects", []):
                if obj["id"] == p["object_id"] and p["alias_text"] not in obj["aliases"]:
                    obj["aliases"].append(p["alias_text"])
                    break
            name = _name(vocab, p["object_id"])
            return f"好的，以后“{p['alias_text']}”也会对应到{name}，不会改动检测名单。", p["object_id"], "叫法学习"

        if pending.kind == "alias_withdraw":
            p = pending.payload
            try:
                vocab_ops.withdraw_alias(
                    conn,
                    p["object_id"],
                    p["alias_text"],
                    confirmed_at=ts_now,
                    confirmed_by=confirmed_by,
                    vocab_path=vocab_path,
                )
            except vocab_ops.AliasSyncError as exc:
                return f"提醒：库与词表文件两处可能不一致，请人工核对（{exc}）。", last_object_id, "叫法撤回失败"
            except ValueError as exc:
                return f"没有撤回这个叫法：{exc}。", last_object_id, "叫法撤回"
            for obj in vocab.get("objects", []):
                if obj["id"] == p["object_id"] and p["alias_text"] in obj["aliases"]:
                    obj["aliases"] = [a for a in obj["aliases"] if a != p["alias_text"]]
                    break
            name = _name(vocab, p["object_id"])
            return f"好的，已经撤回{name}的叫法“{p['alias_text']}”，标准名不变。", p["object_id"], "叫法撤回"

        if pending.kind == "medication_add":
            p = pending.payload
            memory.add_medication(
                conn,
                medicine_name=p["medicine_name"],
                prescription_text=p["prescription_text"],
                dose_time=p["dose_time"],
                confirmed_at=ts_now,
                confirmed_by=confirmed_by,
            )
            return (
                f"好的，已把{p['medicine_name']}（{p['prescription_text']}，{p['dose_time']}）记入待梳理用药清单。",
                last_object_id,
                "用药登记",
            )

        if pending.kind == "medication_taken":
            p = pending.payload
            memory.mark_medication_taken(conn, p["watch_id"], "self_report", ts_now)
            return f"好的，已按您的口述记下{p['medicine_name']}已服。", last_object_id, "用药确认"

    if intent == "confirm_no" and pending is not None and dialog is not None:
        dialog.pending = None
        if pending.kind == "statement":
            p = pending.payload
            # 记录未同意（agreed=0，event_id 为空），事件表与 object_states 均不动
            memory.confirm_speech(
                conn,
                ts=ts_now,
                object_id=p["object_id"],
                instance_id=p.get("instance_id", 1),
                utterance=p["utterance"],
                restatement_text=pending.restatement,
                agreed=0,
                confirmed_at=ts_now,
                slot_id=p["slot_id"],
                action=p["action"],
                confirmed_by=confirmed_by,
            )
            return "好的，这一条没有记下来。", last_object_id, "口述取消"
        return "好的，这次取消了，没有写入记录。", last_object_id, "已取消"

    if intent == "medication_fill" and pending is not None and dialog is not None:
        fields = _extract_medication_fields(text, pending.payload)
        missing = _medication_missing(fields)
        fields["missing"] = missing
        if missing:
            dialog.pending = PendingAction(kind="medication_add", payload=fields)
            return f"还需要确认{'、'.join(missing)}，信息齐全并确认后才会记入清单。", last_object_id, "用药追问"
        restatement = _medication_restatement(fields)
        dialog.pending = PendingAction(kind="medication_add", payload=fields, restatement=restatement)
        return restatement, last_object_id, "用药待确认"

    # 新一轮开始，丢弃上一轮尚未确认的待确认项（计划书第 10 章）
    if dialog is not None and dialog.pending is not None:
        dialog.cancel_pending()

    # ------------------------------------------------------------ 2. 叫法学习 / 撤回
    if intent == "alias":
        parsed = _parse_alias_intent(text, vocab)
        assert parsed is not None
        if len(parsed["hits"]) > 1:
            names = "、".join(_name(vocab, item) for item in parsed["hits"])
            return f"你说的是哪一个：{names}？请说清楚物品名称，确认前不会写入。", last_object_id, "叫法澄清"
        if not parsed["object_id"]:
            return "词表里没有这件物品，只能给词表里已经有的物品添加或撤回叫法。", last_object_id, "叫法拒绝"
        alias_text = parsed["alias_text"]
        if not alias_text:
            return "请说出要添加或撤回的叫法。", last_object_id, "叫法拒绝"
        if parsed["op"] == "add":
            try:
                vocab_ops._check_alias_available(vocab, parsed["object_id"], alias_text)
            except ValueError as exc:
                return f"不能添加这个叫法：{exc}。", last_object_id, "叫法拒绝"
            prompt = vocab_ops.alias_prompt(vocab, parsed["object_id"], alias_text)
            if dialog is not None:
                dialog.pending = PendingAction(
                    kind="alias_add",
                    payload={"object_id": parsed["object_id"], "alias_text": alias_text},
                    restatement=prompt,
                )
            return prompt, last_object_id, "叫法待确认"
        # withdraw
        if vocab_ops.find_active_add(conn, parsed["object_id"], alias_text) is None:
            return f"没有找到确认过的叫法“{alias_text}”，不能撤回。", last_object_id, "叫法拒绝"
        name = _name(vocab, parsed["object_id"])
        prompt = f"您要撤回{name}的叫法“{alias_text}”，标准名保持{name}不变，可以吗？"
        if dialog is not None:
            dialog.pending = PendingAction(
                kind="alias_withdraw",
                payload={"object_id": parsed["object_id"], "alias_text": alias_text},
                restatement=prompt,
            )
        return prompt, last_object_id, "叫法待确认"

    # ------------------------------------------------------------ 3. 用药追问
    if intent == "medication":
        fields = _extract_medication_fields(text)
        med_name = fields.get("medicine_name", "")
        meds = memory.list_medications(conn)
        matched = [m for m in meds if med_name and m["medicine_name"] == med_name]
        compact = _strip_punct(_clean_text(text))
        is_self_report = bool(_MED_TAKEN_RE.match(compact)) and not any(
            k in compact for k in ("有没有", "吗", "没")
        )
        if matched:
            row = matched[-1]
            if is_self_report:
                restatement = f"您是说已经按医嘱吃过{row['medicine_name']}了，需要记为本人确认已服吗？"
                if dialog is not None:
                    dialog.pending = PendingAction(
                        kind="medication_taken",
                        payload={"watch_id": row["watch_id"], "medicine_name": row["medicine_name"]},
                        restatement=restatement,
                    )
                return restatement, last_object_id, "用药待确认"
            if row["taken"] == 1 and row["taken_source"] == "self_report":
                return (
                    f"您已经在 {row['taken_at']} 亲自确认吃过{row['medicine_name']}了。",
                    last_object_id,
                    "用药查询",
                )
            return (
                f"用药清单里有{row['medicine_name']}（{row['prescription_text']}，{row['dose_time']}），"
                "目前还没有您亲自确认已服的记录。摄像头看到药盒不算已服，请问您吃过了吗？",
                last_object_id,
                "用药查询",
            )
        # 清单里还没有这一种：问清是什么药、医嘱怎么写、什么时间点吃，缺一项绝不入库
        missing = _medication_missing(fields)
        fields["missing"] = missing
        if missing:
            if dialog is not None:
                dialog.pending = PendingAction(kind="medication_add", payload=fields)
            return (
                f"用药清单里还没有这一种药，我不能直接说已经吃过或没吃。"
                f"请先告诉我{'、'.join(missing)}。",
                last_object_id,
                "用药追问",
            )
        restatement = _medication_restatement(fields)
        if dialog is not None:
            dialog.pending = PendingAction(kind="medication_add", payload=fields, restatement=restatement)
        return restatement, last_object_id, "用药待确认"

    # ------------------------------------------------------------ 4. 待确认陈述
    if intent == "statement":
        parsed = _parse_statement(text, vocab, fine_locations)
        assert parsed is not None
        if len(parsed["hits"]) > 1:
            names = "、".join(_name(vocab, item) for item in parsed["hits"])
            return f"你说的是哪一个：{names}？确认前不会写入记录。", last_object_id, "陈述澄清"
        if not parsed["object_id"]:
            return "词表里没有这件物品，不能通过口述新增物品。", last_object_id, "陈述拒绝"
        if parsed["action"] not in memory.SPEECH_ACTIONS:
            return (
                "当前口述记录只支持放下和拿走（Q-MEM-3 尚未裁定是否支持被挡住），这一条没有写入。",
                last_object_id,
                "陈述拒绝",
            )
        restatement = _restatement_for_statement(vocab, parsed, fine_locations)
        if dialog is not None:
            dialog.pending = PendingAction(
                kind="statement",
                payload={
                    "object_id": parsed["object_id"],
                    "instance_id": 1,
                    "slot_id": parsed["slot_id"],
                    "action": parsed["action"],
                    "utterance": parsed["utterance"],
                },
                restatement=restatement,
            )
        return restatement, last_object_id, "待确认陈述"

    # 普通位置提问 -> 交回 ask_once
    return None
