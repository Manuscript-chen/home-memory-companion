"""节点 H2：问句向量化与回答筛选（说明书第 10 节 /《实施规格-v2》第 4 节）。

只嵌入由数据库字段拼出来的规范句，不嵌入画面，也不嵌入模型写的日记。
问句和记忆句用同一个中文嵌入模型，保证同一空间。

向量行写在 `recall_vectors`（表 44）：

- `kind = event`：一行对应 `events` 的一行，`event_id` 指回去；
- `kind = alias`：一行一个登记叫法，只贡献物品 id，位置回当前状态行或事件行。

`embedding` 列存 float32 BLOB；句子和问句都已归一化，查的时候在本地算点积
（即余弦相似度），不再依赖 sqlite-vec。这样只装嵌入模型就能用。

旧 `vec_events` 的处理（二选一，本版选“忽略并重建”）：不逐行搬运旧向量；
`prepare` 在模型签名变化或首次运行时从 `events` 全量重建 `recall_vectors`，
成功后才删除旧的 `vec_events` / `alias_vec` / `vec_meta`。模型不可用时旧表
原样保留，不会出现两套向量同时被读的情况。

开关 `enabled` 为假时：提问和写事件都不做向量计算；不写新行，也不删旧行。
重新打开后，`prepare` 补齐缺的事件行，并把叫法行刷新成当前词表。

模型签名（目录名 + 权重修改时间 + 维度）变化时重建全部向量。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import yaml

from answer import NO_RECORD, _clean, speak_time

ROOT = _REPO_ROOT

ACTION_WORDS = {
    "placed": "放下",
    "removed": "拿走",
    "occluded": "挡住",
    "unseparated": "尚未分开",
}
SOURCE_WORDS = {"visual": "摄像头", "user_speech": "口述"}

_VOCAB = None
_EMBEDDER = None
_WARNED = {"warned": False}


def _load(path):
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def recall_config():
    return _load(ROOT / "config" / "recall.yaml")


RECALL = recall_config()


def recall_enabled():
    """开关为假时，提问和写事件都不做向量计算。非法值按关处理。"""
    return RECALL.get("enabled") is True


def embedding_dim():
    return int(RECALL.get("embedding_dim") or RECALL.get("dim") or 512)


def vocab():
    global _VOCAB
    if _VOCAB is None:
        _VOCAB = _load(ROOT / "config" / "vocab.yaml")
    return _VOCAB


def object_names(v):
    return {item["id"]: item["canonical_name"] for item in v["objects"]}


def slot_names(v):
    return {item["id"]: item["canonical_name"] for item in v["slots"]}


class Embedder:
    """延迟加载的本地嵌入模型。所有句子和问句都经过这里。"""

    def __init__(self):
        self._model = None
        self.prefix = str(RECALL.get("query_prefix") or "")

    @property
    def dim(self):
        return embedding_dim()

    @property
    def model_dir(self):
        return (ROOT / RECALL["model_dir"]).resolve()

    def signature(self):
        weight = self.model_dir / "model.safetensors"
        if not weight.exists():
            weight = self.model_dir / "pytorch_model.bin"
        if not weight.exists():
            return "missing"
        return f"{self.model_dir.name}|{weight.stat().st_mtime_ns}|{self.dim}"

    def load(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(str(self.model_dir))
        return self._model

    def encode(self, texts, query=False):
        model = self.load()
        if query and self.prefix:
            texts = [self.prefix + str(t) for t in texts]
        vec = model.encode(list(texts), normalize_embeddings=True)
        vec = np.asarray(vec, dtype=np.float32)
        if vec.ndim == 2 and vec.shape[1] != self.dim:
            raise RuntimeError(
                f"嵌入维度 {vec.shape[1]} 与 recall.yaml 的 embedding_dim={self.dim} 不一致"
            )
        return vec

    def encode_one(self, text, query=False):
        return self.encode([text], query=query)[0]


def embedder():
    global _EMBEDDER
    if _EMBEDDER is None:
        _EMBEDDER = Embedder()
    return _EMBEDDER


def _warn_vector(exc):
    if _WARNED["warned"]:
        return
    _WARNED["warned"] = True
    print(f"向量索引未写入（{exc}）。问答仍可用，但召回降级为精确匹配。")


def _blob(vector):
    return np.ascontiguousarray(vector, dtype=np.float32).tobytes()


def _from_blob(blob):
    return np.frombuffer(blob, dtype=np.float32)


def _meta_get(conn, key):
    try:
        row = conn.execute("SELECT value FROM session WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return None if row is None else row[0]


def _meta_set(conn, key, value):
    try:
        conn.execute(
            """INSERT INTO session (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (key, value),
        )
    except sqlite3.OperationalError:
        return
    conn.commit()


def ensure_store(conn):
    """确保 recall_vectors（表 44）和索引存在。memory.connect 已建表，这里兜底。"""
    from memory import RECALL_VECTORS_SQL

    conn.execute(RECALL_VECTORS_SQL)
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS recall_vectors_event "
        "ON recall_vectors(event_id) WHERE kind = 'event'"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS recall_vectors_alias "
        "ON recall_vectors(object_id, source_text) WHERE kind = 'alias'"
    )
    conn.commit()


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _write_vector(conn, kind, event_id, object_id, instance_id, source_text, vector):
    blob = _blob(vector)
    now = _now()
    if kind == "event":
        updated = conn.execute(
            """UPDATE recall_vectors
               SET object_id = ?, instance_id = ?, source_text = ?,
                   embedding = ?, created_at = ?
               WHERE kind = 'event' AND event_id = ?""",
            (object_id, instance_id, source_text, blob, now, event_id),
        ).rowcount
        if not updated:
            conn.execute(
                """INSERT INTO recall_vectors
                   (kind, event_id, object_id, instance_id, source_text,
                    embedding, created_at)
                   VALUES ('event', ?, ?, ?, ?, ?, ?)""",
                (event_id, object_id, instance_id, source_text, blob, now),
            )
    else:
        updated = conn.execute(
            """UPDATE recall_vectors
               SET embedding = ?, created_at = ?
               WHERE kind = 'alias' AND object_id = ? AND source_text = ?""",
            (blob, now, object_id, source_text),
        ).rowcount
        if not updated:
            conn.execute(
                """INSERT INTO recall_vectors
                   (kind, event_id, object_id, instance_id, source_text,
                    embedding, created_at)
                   VALUES ('alias', NULL, ?, NULL, ?, ?, ?)""",
                (object_id, source_text, blob, now),
            )


def _as_dict(row):
    if isinstance(row, dict):
        return row
    return {key: row[key] for key in row.keys()}


def canonical_sentence(row, v=None):
    """由该行字段拼出规范句。例如“11月17日 08:12，摄像头，放下，钥匙，玄关柜。”
    口述行把“摄像头”换成“口述”。空槽位不写第五段。"""
    row = _as_dict(row)
    v = v or vocab()
    obj = object_names(v).get(row["object_id"], row["object_id"])
    slot = slot_names(v).get(row.get("slot_id")) if row.get("slot_id") else None
    parts = [
        speak_time(row["ts"]),
        SOURCE_WORDS.get(row["source"], str(row["source"])),
        ACTION_WORDS.get(row["action"], str(row["action"])),
        obj,
    ]
    if slot:
        parts.append(slot)
    return "，".join(parts) + "。"


def _event_row(conn, event_id):
    return conn.execute(
        """SELECT id, ts, object_id, instance_id, slot_id, action, source,
                  confidence, evidence_path
           FROM events WHERE id = ?""",
        (event_id,),
    ).fetchone()


def index_event_row(
    conn,
    event_id,
    ts=None,
    object_id=None,
    slot_id=None,
    action=None,
    source=None,
    emb=None,
):
    """apply_event 提交后调用。签名保持 `(conn, event_id)`，旧七参调用也接受。

    - 开关关闭：不写新行，不删旧行，直接返回。
    - 依赖缺失（模型/扩展）：只警告一次，写事件仍然成功。
    """
    if not recall_enabled():
        return None
    row = _event_row(conn, event_id)
    if row is None:
        if ts is None or object_id is None:
            raise KeyError(f"events 里没有 id={event_id} 的行")
        row = {
            "id": event_id,
            "ts": ts,
            "object_id": object_id,
            "instance_id": 1,
            "slot_id": slot_id or "",
            "action": action,
            "source": source,
            "confidence": None,
            "evidence_path": "",
        }
    emb = emb or embedder()
    sentence = canonical_sentence(row)
    try:
        vector = emb.encode_one(sentence)
    except Exception as exc:  # 模型或依赖缺失：按开关打开但未装好的降级处理
        _warn_vector(exc)
        return None
    ensure_store(conn)
    _write_vector(
        conn,
        "event",
        event_id,
        row["object_id"],
        row["instance_id"],
        sentence,
        vector,
    )
    conn.commit()
    return event_id


def build_alias_index(conn, v=None, emb=None):
    """每个别名单独一条短向量，指向物品 id。没有登记的说法不进索引。

    开关关闭时不刷新（不删旧行）。
    """
    if not recall_enabled():
        return 0
    v = v or vocab()
    emb = emb or embedder()
    ensure_store(conn)
    items = []
    for obj in v["objects"]:
        for alias in obj["aliases"]:
            if alias:
                items.append((alias, obj["id"]))
    conn.execute("DELETE FROM recall_vectors WHERE kind = 'alias'")
    if items:
        vecs = emb.encode([alias for alias, _ in items])
        for (alias, object_id), vector in zip(items, vecs):
            _write_vector(conn, "alias", None, object_id, None, alias, vector)
    conn.commit()
    return len(items)


def rebuild_index(conn, v=None, emb=None):
    """从 events 表全量重建事件向量和别名向量。幂等，模型换了之后调用。"""
    if not recall_enabled():
        return (0, 0)
    v = v or vocab()
    emb = emb or embedder()
    ensure_store(conn)
    rows = conn.execute(
        """SELECT id, ts, object_id, instance_id, slot_id, action, source
           FROM events ORDER BY id"""
    ).fetchall()
    conn.execute("DELETE FROM recall_vectors")
    if rows:
        sentences = [canonical_sentence(row, v) for row in rows]
        vecs = emb.encode(sentences)
        for row, sentence, vector in zip(rows, sentences, vecs):
            _write_vector(
                conn,
                "event",
                row["id"],
                row["object_id"],
                row["instance_id"],
                sentence,
                vector,
            )
    conn.commit()
    aliases = build_alias_index(conn, v, emb)
    _meta_set(conn, "recall_model_sig", emb.signature())
    _drop_legacy(conn)
    return len(rows), aliases


def _drop_legacy(conn):
    """旧 vec_events 一次性清掉：向量已经按 events 重建进 recall_vectors。"""
    for table in ("vec_events", "alias_vec", "vec_meta"):
        try:
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        except sqlite3.OperationalError:
            # 没装 sqlite-vec 时虚表可能删不掉；旧表不再被读取，留着不影响。
            pass
    conn.commit()


def _fill_missing(conn, emb):
    """重开开关后补缺：事件行和叫法行按当前 events / 词表补齐。"""
    filled = 0
    missing = conn.execute(
        """SELECT id FROM events
           WHERE id NOT IN (SELECT event_id FROM recall_vectors WHERE kind = 'event')
           ORDER BY id"""
    ).fetchall()
    if missing:
        rows = [
            _event_row(conn, row[0]) for row in missing
        ]
        sentences = [canonical_sentence(row) for row in rows]
        vecs = emb.encode(sentences)
        for row, sentence, vector in zip(rows, sentences, vecs):
            _write_vector(
                conn,
                "event",
                row["id"],
                row["object_id"],
                row["instance_id"],
                sentence,
                vector,
            )
        filled += len(rows)

    v = vocab()
    wanted = {
        (obj["id"], alias)
        for obj in v["objects"]
        for alias in obj["aliases"]
        if alias
    }
    stored = {
        (row["object_id"], row["source_text"])
        for row in conn.execute(
            "SELECT object_id, source_text FROM recall_vectors WHERE kind = 'alias'"
        ).fetchall()
    }
    if wanted != stored:
        build_alias_index(conn, v, emb)
    conn.commit()
    return filled, len(wanted)


def prepare(conn):
    """查询前调用。签名变化或首次运行时重建；平时只补缺。

    返回 (事件行数, 叫法行数) 或 None。开关关闭时返回 None，不做任何写操作。
    """
    if not recall_enabled():
        return None
    emb = embedder()
    signature = emb.signature()
    if signature == "missing":
        raise RuntimeError(f"嵌入模型不可用：{emb.model_dir}")
    ensure_store(conn)
    if _meta_get(conn, "recall_model_sig") != signature:
        return rebuild_index(conn, emb=emb)
    _drop_legacy(conn)
    return _fill_missing(conn, emb)


def delete_event_vectors(conn, event_ids):
    ensure_store(conn)
    for event_id in event_ids:
        conn.execute(
            "DELETE FROM recall_vectors WHERE kind = 'event' AND event_id = ?",
            (event_id,),
        )
    conn.commit()


def clear_vectors(conn):
    """清除命令或删除事件时，向量一起删。"""
    try:
        ensure_store(conn)
        conn.execute("DELETE FROM recall_vectors")
        conn.commit()
    except (ImportError, sqlite3.OperationalError, AttributeError):
        pass


def _hm(text):
    hour, minute = text.split(":")
    return int(hour), int(minute)


def parse_time_range(text, now=None):
    """把“早上、昨天早上”收成时间区间。返回 (start, end) 的 ISO 字符串或 None。"""
    words = RECALL.get("time_lexicon", RECALL.get("time_words", {})) or {}
    day_word = None
    hour_word = None
    for word in sorted(words, key=len, reverse=True):
        if word not in text:
            continue
        spec = words[word] or {}
        if spec.get("day", 0) != 0 and day_word is None:
            day_word = spec
        elif spec.get("hours") and hour_word is None:
            hour_word = spec
    if day_word is None and hour_word is None:
        return None
    now = now or datetime.now()
    base = now + timedelta(days=int((day_word or {}).get("day", 0)))
    start = base.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    if hour_word is not None:
        h1, m1 = _hm(hour_word["hours"][0])
        h2, m2 = _hm(hour_word["hours"][1])
        start = start.replace(hour=h1, minute=m1)
        end = start.replace(hour=h2, minute=m2)
        if end <= start:
            end += timedelta(days=1)
    return start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")


def has_time_word(text):
    return parse_time_range(text) is not None


def _event_vectors(conn, time_range=None):
    """recall_vectors 里的事件行，带上 events 的字段。"""
    sql = """SELECT v.event_id, v.embedding, e.ts, e.object_id, e.instance_id,
                    e.slot_id, e.action, e.source, e.confidence, e.evidence_path
             FROM recall_vectors v JOIN events e ON e.id = v.event_id
             WHERE v.kind = 'event'"""
    args = ()
    if time_range:
        sql += " AND e.ts >= ? AND e.ts < ?"
        args = tuple(time_range)
    sql += " ORDER BY e.ts DESC"
    return conn.execute(sql, args).fetchall()


def _alias_vectors(conn):
    return conn.execute(
        """SELECT object_id, source_text, embedding FROM recall_vectors
           WHERE kind = 'alias'"""
    ).fetchall()


def recall_question(conn, question, time_range=None, v=None, emb=None, now=None):
    """第一道筛选（说明书 10.3）。返回 dict：
    verdict 取 hit / ambiguous / none；rows 是通过筛选的 (kind, 相似度, 行) 列表。
    有时间词时只在区间内检索；时间条件是标量过滤，不交给嵌入模型。
    前两名物品 id 不同才提问。同一物品的两行分差再小也不提问，
    否则问句会退化成“你是说钥匙，还是钥匙”，答案也不受影响。
    """
    if not recall_enabled():
        return {"verdict": "none", "rows": [], "time_range": time_range}
    v = v or vocab()
    emb = emb or embedder()
    ensure_store(conn)
    top_k = int(RECALL.get("top_k", 5))
    min_sim = float(RECALL.get("score_floor", 0.55))
    qvec = emb.encode_one(question, query=True)

    scored = []
    for row in _event_vectors(conn, time_range):
        sim = float(_from_blob(row["embedding"]) @ qvec)
        payload = {
            "id": row["event_id"],
            "ts": row["ts"],
            "object_id": row["object_id"],
            "instance_id": row["instance_id"],
            "slot_id": row["slot_id"],
            "action": row["action"],
            "source": row["source"],
            "confidence": row["confidence"],
            "evidence_path": row["evidence_path"],
        }
        scored.append(("event", sim, payload))
    scored.sort(key=lambda item: -item[1])
    candidates = scored[:top_k]
    for row in _alias_vectors(conn):
        sim = float(_from_blob(row["embedding"]) @ qvec)
        candidates.append(
            ("alias", sim, {"object_id": row["object_id"], "alias": row["source_text"]})
        )
    candidates.sort(key=lambda item: -item[1])
    if not candidates:
        return {"verdict": "none", "rows": [], "time_range": time_range}

    # 筛 2：物品 id 或槽位 id 不在词表里的行丢掉。空槽位允许（口述行可以没有槽位）。
    valid_objects = {item["id"] for item in v["objects"]}
    valid_slots = {item["id"] for item in v["slots"]}
    kept = []
    for kind, sim, payload in candidates:
        if payload.get("object_id") not in valid_objects:
            continue
        slot_id = payload.get("slot_id")
        if kind == "event" and slot_id and slot_id not in valid_slots:
            continue
        kept.append((kind, sim, payload))
    # 筛 3：相似度低于 score_floor（临时初值 0.55）的丢掉。
    kept = [item for item in kept if item[1] >= min_sim]
    if not kept:
        return {"verdict": "none", "rows": [], "time_range": time_range}

    # 筛 4：前两名物品 id 不同，不作答，改问一次。
    if len(kept) >= 2 and kept[0][2]["object_id"] != kept[1][2]["object_id"]:
        name_of = object_names(v)
        first = name_of.get(kept[0][2]["object_id"], kept[0][2]["object_id"])
        second = name_of.get(kept[1][2]["object_id"], kept[1][2]["object_id"])
        return {
            "verdict": "ambiguous",
            "rows": kept,
            "time_range": time_range,
            "ask": f"你是说{first}，还是{second}？",
        }
    return {"verdict": "hit", "rows": kept, "time_range": time_range}


def answer_rows_for_recall(result, v=None):
    """hit 时该物品通过筛选的全部事件行（含视觉和口述，按时间升序）。
    没有时间词时槽位回到当前状态行，事件行不参与句子。"""
    object_id = result["rows"][0][2]["object_id"]
    event_rows = sorted(
        (
            payload
            for kind, sim, payload in result["rows"]
            if kind == "event" and payload["object_id"] == object_id
        ),
        key=lambda row: (row["ts"], row.get("instance_id") or 1),
    )
    return object_id, event_rows


def event_row_sentence(row, v=None, fine_locations=None):
    """用事件行自己的字段填模板，不查当前状态。视觉行走节点 H 的表。"""
    row = _as_dict(row)
    v = v or vocab()
    name = object_names(v).get(row["object_id"], row["object_id"])
    when = speak_time(row["ts"])
    if row.get("source") == "user_speech":
        slot = slot_names(v).get(row.get("slot_id")) if row.get("slot_id") else None
        action = row.get("action")
        if action == "placed":
            return f"您在{when}说过{name}放在{slot}。" if slot else f"您在{when}说过{name}放下了。"
        if action == "removed":
            return f"您在{when}说过{name}被拿走了。"
        if action == "occluded":
            return f"您在{when}说过{name}被挡住了。"
        return f"您在{when}说过{name}。"
    from answer import _visual_sentence

    visual = {
        "action": row.get("action"),
        "slot_id": row.get("slot_id"),
        "ts": row.get("ts"),
        "confidence": row.get("confidence"),
    }
    return _visual_sentence(name, visual, v, fine_locations)


def filter_generated(sentence, rows, v=None):
    """第二道筛选（说明书 10.3 的表）。只筛模型生成的句子，模板句不经过这里。

    rows 是通过第一道筛选的 (kind, 相似度, 行) 列表。
    返回 (是否通过, 原因列表)。任何一条不满足都丢弃整句，改念模板。
    """
    v = v or vocab()
    reasons = []
    for word in RECALL.get("forbidden_words", []):
        if word and word in sentence:
            reasons.append(f"句中有“{word}”")

    row_object_ids = {payload["object_id"] for _, _, payload in rows}
    row_slot_ids = {
        payload.get("slot_id") for _, _, payload in rows if payload.get("slot_id")
    }

    def mentions(items, text):
        found = []
        for item in items:
            names = [item["canonical_name"]] + [a for a in item.get("aliases", []) if a]
            for name in names:
                if name and name in text:
                    found.append((item["id"], name))
                    break
        return found

    for object_id, name in mentions(v["objects"], sentence):
        if object_id not in row_object_ids:
            reasons.append(f"物品“{name}”不在这些行里")
    for slot_id, name in mentions(v["slots"], sentence):
        if slot_id not in row_slot_ids:
            reasons.append(f"位置“{name}”不在这些行里")
    if row_slot_ids and not mentions(v["slots"], sentence):
        reasons.append("行里有槽位，句子里没有行内槽位")

    has_visual = any(payload.get("source") == "visual" for _, _, payload in rows)
    has_speech = any(payload.get("source") == "user_speech" for _, _, payload in rows)
    if "摄像头" in sentence and not has_visual:
        reasons.append("句子里说摄像头，行里没有摄像头来源")
    if ("口述" in sentence or "您" in sentence) and not has_speech:
        reasons.append("句子里说口述，行里没有口述来源")
    return (not reasons), reasons


def clean_question(text):
    return _clean(text)