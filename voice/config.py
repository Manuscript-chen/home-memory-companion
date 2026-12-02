"""读 config/voice.yaml 与 voice/prompts.yaml。

只做配置解析：不加载模型、不开麦、不连库，导入本模块没有任何副作用
（项目说明书.md:974 要求导入测试不加载模型、不连在用库）。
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

# 参考实现/voice/config.py -> 参考实现
ROOT = _REPO_ROOT
DEFAULT_CONFIG = ROOT / "config" / "voice.yaml"
DEFAULT_PROMPTS = ROOT / "voice" / "prompts.yaml"


def path_of(value, base=None):
    """把配置里的路径变成绝对路径；None 原样返回。相对路径相对 参考实现/。"""
    if value is None or value == "":
        return None
    text = str(value)
    target = Path(text)
    if target.is_absolute():
        return target
    return (Path(base) if base else ROOT) / target


def load_config(path=None):
    """读 voice.yaml。缺文件或不是映射就直接报错，不悄悄用默认值顶上。"""
    config_path = Path(path) if path else DEFAULT_CONFIG
    with config_path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{config_path} 不是一个 YAML 映射")
    return data


def load_prompts(config=None, path=None):
    """读提示句表。返回 {key: {"text", "approved", "pending"}}。"""
    if path is not None:
        prompts_path = Path(path)
    else:
        config = load_config() if config is None else config
        prompts_path = path_of(config.get("prompts_file"), base=ROOT) or DEFAULT_PROMPTS
    if not prompts_path.exists():
        raise FileNotFoundError(f"提示句文件不存在：{prompts_path}")
    with prompts_path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    table = data.get("prompts") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        raise ValueError(f"{prompts_path} 里没有 prompts 映射")
    return table


def phrase(table, key):
    """取一句候选话术。找不到就返回 None；不顺带编一句。"""
    entry = (table or {}).get(key)
    if not isinstance(entry, dict):
        return None
    return entry


def approved_phrase(table, key):
    """只有 approved: true 才当作可以对外念的正式话术。"""
    entry = phrase(table, key)
    if not entry or entry.get("approved") is not True:
        return None
    return entry.get("text")


def unapproved_report(table):
    """把未批准的话术列出来，给控制台/预检查展示。"""
    rows = []
    for key, entry in (table or {}).items():
        if not isinstance(entry, dict):
            continue
        if entry.get("approved") is not True:
            rows.append((key, entry.get("pending") or "未标注", entry.get("text") or ""))
    return rows