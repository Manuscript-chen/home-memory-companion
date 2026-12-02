"""从数据库回答一句问话。位置只来自词表。

顺序：节点 H 的第 1 到 3 级先走；拿到唯一物品 id 且没有时间词时直接读当前状态行。
第 1 到 3 级失败，或问句里带时间词时，进入节点 H2 的向量召回（说明书 10.5）。
每次问答把“精确命中”还是“向量召回”写进 recall_log。

v2：

- 当前状态按 `get_states` 读多行；多个分记交给 `answer.sentence_for_states`。
- 位置表里已确认的细位置由 `answer.load_fine_locations` 一次性读入。
- 向量开关关闭时不做时间词解析、不准备索引：带时间词的问句也按当前状态回答，
  不说不存在“这个时间段的记录”。（《实施规格-v2》第 4 节）
- 命令行必须同时给 `--acceptance` 与 `--db`，且 `--db` 必须是
  `data/acceptance/` 下的隔离库。不能默认打开日常库。`ask_once` 本身不改，
  日常按键问位置仍用会话里已经打开的连接。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import argparse
import sys
from pathlib import Path

import yaml

from accept_paths import AcceptancePathError, assert_acceptance_path
from answer import (
    NO_RECORD,
    find_object,
    load_fine_locations,
    sentence_for_states,
)
from memory import connect, get_states, get_value, log_recall, set_value

ROOT = _REPO_ROOT


def load_vocab():
    with (ROOT / "config" / "vocab.yaml").open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _name(vocab, object_id):
    for obj in vocab["objects"]:
        if obj["id"] == object_id:
            return obj["canonical_name"]
    return object_id


def _group_rows_by_instance(event_rows):
    """同一物品可能有多条分记（instance_id）。按分记分组，组内按时间升序。"""
    groups = {}
    for row in event_rows:
        groups.setdefault(row.get("instance_id") or 1, []).append(row)
    for rows in groups.values():
        rows.sort(key=lambda row: row["ts"])
    return [groups[key] for key in sorted(groups)]


def _rows_sentence(vocab, name, rows, fine_locations):
    """一组分记：没有视觉行时先说摄像头没有记录，再补充口述。"""
    import vec_memory as vec

    visual_rows = [row for row in rows if row.get("source") == "visual"]
    speech_rows = [row for row in rows if row.get("source") == "user_speech"]
    parts = []
    if visual_rows:
        parts.append(vec.event_row_sentence(visual_rows[-1], v=vocab, fine_locations=fine_locations))
        if speech_rows:
            parts.append(
                vec.event_row_sentence(speech_rows[-1], v=vocab, fine_locations=fine_locations)
            )
    elif speech_rows:
        # 有口述、没有视觉：先说摄像头没有这件物品的记录，再念口述句。
        parts.append(f"摄像头没有{name}的记录。")
        parts.append(vec.event_row_sentence(speech_rows[-1], v=vocab, fine_locations=fine_locations))
    return "".join(parts)


def ask_once(
    conn,
    vocab,
    text,
    last_object_id,
    fine_locations=None,
    *,
    dialog=None,
    vocab_path=None,
    confirmed_by="老人",
    now=None,
):
    """返回 (回答, 新的上一件物品, 路径)。

    按计划书第 10 章先区分四类入口（提问 / 待确认陈述 / 叫法学习 / 用药追问）；
    四类都不调用细位置提出程序。提问路径沿用“精确命中”或“向量召回”。
    """
    import dialog as dialog_mod
    import vec_memory as vec

    if fine_locations is None:
        fine_locations = load_fine_locations(conn)

    routed = dialog_mod.handle_turn(
        conn,
        vocab,
        text,
        last_object_id,
        dialog=dialog,
        fine_locations=fine_locations,
        vocab_path=vocab_path,
        confirmed_by=confirmed_by,
        now=now,
    )
    if routed is not None:
        return routed

    enabled = vec.recall_enabled()
    # 开关关闭时不做时间词解析：带时间词的问句也只按第 10 章回答。
    time_range = vec.parse_time_range(vec.clean_question(text)) if enabled else None
    object_id, early = find_object(text, vocab, last_object_id)

    # 第 2、3 级的提问句直接返回。没有上一件的“它”也在这里。
    if early is not None and early != NO_RECORD:
        return early, last_object_id, "精确命中"

    if object_id is not None and time_range is None:
        states = get_states(conn, object_id)
        reply = sentence_for_states(vocab, object_id, states, fine_locations, conn=conn)
        return reply, object_id, "精确命中"

    if not enabled:
        # 向量关闭：按第 10 章，命中物品就答当前状态，不过滤、不报“这个时间段”。
        if object_id is not None:
            states = get_states(conn, object_id)
            reply = sentence_for_states(vocab, object_id, states, fine_locations, conn=conn)
            return reply, object_id, "精确命中（向量关闭）"
        return NO_RECORD, None, "精确命中（向量关闭）"

    # 第 1 到 3 级失败，或问句带时间词：向量召回。
    cleaned = vec.clean_question(text)
    try:
        vec.prepare(conn)
        result = vec.recall_question(conn, cleaned, time_range, v=vocab)
    except Exception as exc:
        if object_id is not None:
            states = get_states(conn, object_id)
            reply = sentence_for_states(vocab, object_id, states, fine_locations, conn=conn)
            return reply, object_id, f"向量不可用（{exc}）"
        return NO_RECORD, None, f"向量不可用（{exc}）"

    if result["verdict"] == "ambiguous":
        return result["ask"], last_object_id, "向量召回"

    if result["verdict"] == "none":
        if object_id is not None:
            name = _name(vocab, object_id)
            return f"我没有{name}在这个时间段的记录。", object_id, "向量召回"
        return NO_RECORD, None, "向量召回"

    # hit：先定物品 id。没有时间词时槽位回到当前状态行，事件行不进句子。
    resolved, event_rows = vec.answer_rows_for_recall(result, v=vocab)
    name = _name(vocab, resolved)
    if time_range is not None:
        if not event_rows:
            return f"我没有{name}在这个时间段的记录。", resolved, "向量召回"
        # 同一物品可能有多条分记：每条分记各说一处，不合成一件。
        parts = [
            _rows_sentence(vocab, name, rows, fine_locations)
            for rows in _group_rows_by_instance(event_rows)
        ]
        return "".join(parts), resolved, "向量召回"
    states = get_states(conn, resolved)
    return sentence_for_states(vocab, resolved, states, fine_locations, conn=conn), resolved, "向量召回"


def build_parser():
    parser = argparse.ArgumentParser(description="从隔离库回答一句问话。")
    parser.add_argument("question", nargs="+", help="问句，可以不带引号")
    parser.add_argument(
        "--db",
        default=None,
        help="隔离库路径，必须在 data/acceptance/ 下，且必须与 --acceptance 一起使用。",
    )
    parser.add_argument(
        "--acceptance",
        action="store_true",
        help="验收模式：必须同时给出 --db，路径必须是 data/acceptance/ 下的隔离库。",
    )
    return parser


def resolve_db(args):
    if (not args.acceptance) or (not args.db):
        raise AcceptancePathError(
            "拒绝：必须同时使用 --acceptance 和 --db，指向 data/acceptance/ 下的隔离库。"
            "不能默认打开日常库 data/memory.db。"
        )
    return assert_acceptance_path(args.db)


def main(argv=None):
    args = build_parser().parse_args(argv)
    text = "".join(args.question)
    try:
        db = resolve_db(args)
    except AcceptancePathError as exc:
        print(str(exc) if str(exc).startswith("拒绝") else f"拒绝：{exc}", file=sys.stderr)
        return 2
    vocab = load_vocab()
    conn = connect(db)
    try:
        last = get_value(conn, "last_object")
        reply, new_last, path = ask_once(conn, vocab, text, last)
        if new_last:
            set_value(conn, "last_object", new_last)
        log_recall(conn, text, path, new_last)
        print(reply)
        print(f"路径：{path}", file=sys.stderr)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
