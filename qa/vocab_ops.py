"""叫法（别名）的添加和撤回。

计划书第 9 章的写入顺序：

1. 先写库：`alias_changes` 登记这次添加/撤回，成功后词表才算学到；
2. 再写回 `config/vocab.yaml`，保留原文件注释和排版；
3. 任一侧失败就提示“两处可能不一致”，不得报告“已经学会”。

只改口述词表，不改检测名单（`config/sites.yaml` 的 objects 列表），
也不改标准名。未确认的叫法不经过这里，因此不会进词表文件。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import json
import os
import re
from pathlib import Path

import yaml

import memory

ROOT = _REPO_ROOT
VOCAB_PATH = ROOT / "config" / "vocab.yaml"

_HEAD = re.compile(r"^  - id:\s*(\S+)\s*$")
_ALIASES = re.compile(r"^(\s+)aliases:\s*\[(.*)\]\s*$")


class AliasSyncError(RuntimeError):
    """库已写入，词表文件没跟上（或反过来）。两处需要人工核对。"""


def load_vocab(path=None):
    path = Path(path or VOCAB_PATH)
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _find_object(vocab, object_id):
    for obj in vocab["objects"]:
        if obj["id"] == object_id:
            return obj
    raise ValueError(f"词表里没有物品：{object_id!r}")


def alias_prompt(vocab, object_id, alias_text):
    """确认时把标准名和新叫法一起说清。

    这是界面提示句，不是本轮锁定的对外话术；Q-ALIAS 相关问法若另有定案，
    以后按定案替换，不影响本函数的写入逻辑。
    """
    name = _find_object(vocab, object_id)["canonical_name"]
    return f"您说的“{alias_text}”就是{name}，以后我就按这个记，可以吗？"


def _yaml_scalar(text):
    # 中文叫法一般不需要引号；含 YAML 特殊字符时用 JSON 双引号（合法 YAML）。
    if re.search(r"[,\[\]{}:#&*!|>'\"%@`]", text) or text != text.strip():
        return json.dumps(text, ensure_ascii=False)
    return text


def _format_alias_line(indent, aliases):
    body = ", ".join(_yaml_scalar(alias) for alias in aliases)
    return f"{indent}aliases: [{body}]"


def _block_bounds(lines, object_id):
    start = None
    for index, line in enumerate(lines):
        match = _HEAD.match(line)
        if not match:
            continue
        if start is not None:
            return start, index
        if match.group(1) == object_id:
            start = index
    if start is None:
        raise KeyError(f"词表文件里找不到物品块：{object_id}")
    for index in range(start + 1, len(lines)):
        if lines[index].strip() and not lines[index].startswith("  "):
            return start, index
    return start, len(lines)


def _edit_aliases(text, object_id, *, add=None, remove=None):
    lines = text.splitlines(keepends=True)
    start, end = _block_bounds(lines, object_id)
    for index in range(start, end):
        match = _ALIASES.match(lines[index].rstrip("\n"))
        if not match:
            continue
        indent = match.group(1)
        inner = match.group(2).strip()
        aliases = yaml.safe_load(f"[{inner}]") if inner else []
        aliases = [str(alias) for alias in (aliases or [])]
        if add is not None:
            if add in aliases:
                raise ValueError(f"叫法“{add}”已经在词表里")
            aliases.append(add)
        if remove is not None:
            if remove not in aliases:
                raise ValueError(f"叫法“{remove}”不在词表里")
            aliases = [alias for alias in aliases if alias != remove]
        newline = "\n" if lines[index].endswith("\n") else ""
        lines[index] = _format_alias_line(indent, aliases) + newline
        return "".join(lines)
    raise KeyError(f"物品 {object_id} 的叫法不是行内列表，无法安全改动")


def _write_vocab(path, text):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _check_alias_available(vocab, object_id, alias_text):
    alias_text = (alias_text or "").strip()
    if not alias_text:
        raise ValueError("叫法不能为空")
    target = _find_object(vocab, object_id)
    if alias_text == target["canonical_name"]:
        raise ValueError("新叫法和标准名相同，不用添加")
    for obj in vocab["objects"]:
        names = [obj["canonical_name"]] + list(obj.get("aliases") or [])
        if alias_text in names:
            if obj["id"] == object_id:
                raise ValueError(f"叫法“{alias_text}”已经登记过")
            raise ValueError(
                f"叫法“{alias_text}”已经属于{obj['canonical_name']}，不能再给"
                f"{target['canonical_name']}"
            )
    return alias_text


def add_alias(
    conn,
    object_id,
    alias_text,
    *,
    confirmed_at,
    confirmed_by,
    vocab_path=None,
):
    """确认过的添加：先写库 alias_changes，再写回词表文件。返回 change_id。"""
    path = Path(vocab_path or VOCAB_PATH)
    vocab = load_vocab(path)
    alias_text = _check_alias_available(vocab, object_id, alias_text)

    change_id = memory.record_alias_change(
        conn,
        object_id=object_id,
        alias_text=alias_text,
        action="add",
        confirmed_at=confirmed_at,
        confirmed_by=confirmed_by,
    )
    try:
        text = path.read_text(encoding="utf-8")
        new_text = _edit_aliases(text, object_id, add=alias_text)
        _write_vocab(path, new_text)
        obj = _find_object(load_vocab(path), object_id)
        if alias_text not in (obj.get("aliases") or []):
            raise ValueError("写回后回读不到新叫法")
    except Exception as exc:
        raise AliasSyncError(
            f"库已写入（change_id={change_id}），词表文件未同步，两处可能不一致：{exc}"
        ) from exc
    return change_id


def find_active_add(conn, object_id, alias_text):
    row = conn.execute(
        """SELECT change_id FROM alias_changes
           WHERE object_id = ? AND alias_text = ?
             AND action = 'add' AND withdrawn = 0
           ORDER BY change_id DESC LIMIT 1""",
        (object_id, alias_text),
    ).fetchone()
    return None if row is None else int(row["change_id"])


def withdraw_alias(
    conn,
    object_id,
    alias_text,
    *,
    confirmed_at,
    confirmed_by,
    vocab_path=None,
):
    """确认过的撤回：只撤确认过的添加，不改标准名。返回 change_id。"""
    path = Path(vocab_path or VOCAB_PATH)
    alias_text = (alias_text or "").strip()
    source_change_id = find_active_add(conn, object_id, alias_text)
    if source_change_id is None:
        raise ValueError(f"没有找到确认过的叫法“{alias_text}”，不能撤回")

    change_id = memory.record_alias_change(
        conn,
        object_id=object_id,
        alias_text=alias_text,
        action="withdraw",
        confirmed_at=confirmed_at,
        confirmed_by=confirmed_by,
        source_change_id=source_change_id,
    )
    try:
        text = path.read_text(encoding="utf-8")
        new_text = _edit_aliases(text, object_id, remove=alias_text)
        _write_vocab(path, new_text)
        vocab = load_vocab(path)
        obj = _find_object(vocab, object_id)
        if alias_text in (obj.get("aliases") or []):
            raise ValueError("写回后仍能在词表里找到被撤回的叫法")
        if not obj.get("canonical_name"):
            raise ValueError("写回后丢失了标准名")
    except Exception as exc:
        raise AliasSyncError(
            f"库已写入（change_id={change_id}），词表文件未同步，两处可能不一致：{exc}"
        ) from exc
    return change_id