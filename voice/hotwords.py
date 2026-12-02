"""热词文件只从 config/vocab.yaml 的别名生成，不另维护第二份名单。

项目说明书.md:896：热词文件由词表叫法生成去重；未确认叫法不进热词。
vocab.yaml 里注明“Q2 未定的残留叫法”的别名，由 config/voice.yaml 的
asr.hotwords_exclude 明确排除——排除项写在配置里，不在代码里猜。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

from pathlib import Path

import yaml

ROOT = _REPO_ROOT


def load_vocab(path=None):
    with (Path(path) if path else ROOT / "config" / "vocab.yaml").open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def alias_lines(vocab, exclude=()):
    """按 objects、slots 顺序取别名，去重、稳定排序，跳过被排除的叫法。"""
    banned = {str(item).strip() for item in (exclude or ()) if str(item).strip()}
    seen = set()
    lines = []
    for key in ("objects", "slots"):
        for item in vocab.get(key) or []:
            for alias in item.get("aliases") or []:
                text = str(alias).strip()
                if not text or text in banned or text in seen:
                    continue
                seen.add(text)
                lines.append(text)
    # 稳定排序：同一份词表每次生成的 hotwords.txt 逐字节相同。
    return sorted(lines)


def write_hotwords(vocab, path, exclude=()):
    """写热词文件，返回写入的行。不写空行，不写注释。"""
    lines = alias_lines(vocab, exclude=exclude)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines)
    if text:
        text += "\n"
    target.write_text(text, encoding="utf-8")
    return lines


def ensure_hotwords(config):
    """按配置生成热词文件，返回 (行, 路径)。asr 段缺字段时用默认路径。"""
    asr = (config or {}).get("asr") or {}
    target = asr.get("hotwords_file") or "config/hotwords.txt"
    path = Path(target) if Path(str(target)).is_absolute() else ROOT / str(target)
    vocab = load_vocab()
    lines = write_hotwords(vocab, path, exclude=asr.get("hotwords_exclude") or ())
    return lines, path