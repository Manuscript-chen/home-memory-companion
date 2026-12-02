"""验收路径判断：只允许 data/acceptance/ 下的库和证据目录。

不 import isolation，不调用 gettempdir。真实库、真实证据、
data 下 acceptance 以外的路径一律拒绝。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import os
from pathlib import Path

ROOT = _REPO_ROOT
REAL_DB = ROOT / "data" / "memory.db"
REAL_EVIDENCE = ROOT / "data" / "evidence"
DATA_ROOT = ROOT / "data"
ACCEPTANCE_ROOT = ROOT / "data" / "acceptance"


class AcceptancePathError(ValueError):
    """路径不是 data/acceptance/ 下的隔离库或隔离证据目录。"""


def _norm(path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _same(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left)) == os.path.normcase(str(right))


def _under(path: Path, root: Path) -> bool:
    path, root = _norm(path), _norm(root)
    try:
        return path.is_relative_to(root)
    except ValueError:
        return False


def is_acceptance_path(path) -> bool:
    """路径是否在 data/acceptance/ 下，且不是真实库或真实证据。"""
    candidate = _norm(path)
    if _same(candidate, REAL_DB) or _same(candidate, REAL_EVIDENCE):
        return False
    if _under(candidate, REAL_EVIDENCE):
        return False
    if _under(candidate, DATA_ROOT) and not _under(candidate, ACCEPTANCE_ROOT):
        return False
    return _under(candidate, ACCEPTANCE_ROOT)


def assert_acceptance_path(path) -> Path:
    """通过则返回规范化路径；否则抛 AcceptancePathError，不打开任何库。"""
    candidate = _norm(path)
    if not is_acceptance_path(candidate):
        raise AcceptancePathError(
            f"拒绝：{candidate} 不是隔离路径。只允许 {ACCEPTANCE_ROOT} 下的库和证据目录。"
            f"真实库 {REAL_DB} 与真实证据 {REAL_EVIDENCE} 一律拒绝。"
        )
    return candidate
