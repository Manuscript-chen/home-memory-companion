"""隔离守卫：验收用的库和证据只能落在 data/acceptance/ 或系统临时目录。

真实库 `data/memory.db` 和真实证据 `data/evidence/` 是长期数据。任何会写盘的
检查、演练、验收都必须先过这里，避免测试把真实记忆冲掉。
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
import re
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = _REPO_ROOT
REAL_DB = ROOT / "data" / "memory.db"
REAL_EVIDENCE = ROOT / "data" / "evidence"
DATA_ROOT = ROOT / "data"
ACCEPTANCE_ROOT = ROOT / "data" / "acceptance"

# 有的运行环境把 TEMP 指到仓库根；这时只靠“在临时目录下”会把真实 data/ 也放进来，
# 所以额外规定：data/ 下除 acceptance/ 以外一律不算隔离。
_TEMP_ROOT = Path(tempfile.gettempdir())


class IsolationError(RuntimeError):
    """在非隔离路径上做写操作时抛出。"""


def _normalize(path) -> Path:
    # 解析符号链接、`..` 和 Windows 8.3 短名；路径不存在也给出绝对路径。
    return Path(path).expanduser().resolve(strict=False)


def _same(left: Path, right: Path) -> bool:
    # Windows 下大小写不敏感；os.path.normcase 在 POSIX 上原样返回。
    return os.path.normcase(str(left)) == os.path.normcase(str(right))


def _under(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root)
    except ValueError:  # pragma: no cover - 仅防御旧版 Python
        return False


def is_isolated(path) -> bool:
    """路径是否在隔离区：ROOT/data/acceptance/ 下或系统临时目录下，且不是真实路径。

    若运行环境的 TEMP 意外退回到仓库根目录（ROOT），则禁止把 ROOT 下的任意
    普通文件/业务目录当成隔离路径，仅允许 data/acceptance/ 或 ROOT/tmp* 临时子目录。
    """
    candidate = _normalize(path)
    root = _normalize(ROOT)
    acceptance = _normalize(ACCEPTANCE_ROOT)
    data_root = _normalize(DATA_ROOT)
    temp_root = _normalize(_TEMP_ROOT)
    if _same(candidate, _normalize(REAL_DB)) or _same(candidate, _normalize(REAL_EVIDENCE)):
        return False
    if _under(candidate, _normalize(REAL_EVIDENCE)):
        return False
    if _under(candidate, data_root) and not _under(candidate, acceptance):
        return False
    if _under(candidate, acceptance):
        return True
    if _under(temp_root, root):
        # TEMP 退回到仓库内部时，绝不放行仓库根下的普通路径（如 ROOT/foo.db）；
        # 只放行 tempfile.TemporaryDirectory() 生成的 tmp* 临时子目录。
        if not _under(candidate, temp_root) or _same(candidate, temp_root):
            return False
        rel = candidate.relative_to(temp_root)
        return bool(rel.parts) and rel.parts[0].lower().startswith("tmp")
    return _under(candidate, temp_root)


def assert_isolated(path) -> Path:
    """返回规范化后的路径；不是隔离路径就抛 IsolationError。"""
    candidate = _normalize(path)
    if not is_isolated(candidate):
        raise IsolationError(
            f"拒绝在非隔离路径上操作：{candidate}\n"
            f"只允许 {ACCEPTANCE_ROOT} 或系统临时目录（{_TEMP_ROOT}）下的路径；"
            f"真实库 {REAL_DB} 与真实证据 {REAL_EVIDENCE} 一律拒绝。"
        )
    return candidate


def _safe_tag(tag) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "-", str(tag or "")).strip("-._")
    return cleaned or "run"


def prepare_run(tag, db=None, evidence=None) -> tuple[Path, Path]:
    """准备一轮隔离的库与证据目录，返回 (db_path, evidence_dir)。

    不给路径时落在 data/acceptance/<tag>-<YYYYmmdd-HHMMSS>/ 下，只创建这一轮
    自己的目录，绝不清空或复用别的轮次。给了路径就必须已经在隔离区里。
    """
    if db is None and evidence is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = f"{_safe_tag(tag)}-{stamp}"
        run_dir = ACCEPTANCE_ROOT / base
        suffix = 1
        while run_dir.exists():
            suffix += 1
            run_dir = ACCEPTANCE_ROOT / f"{base}-{suffix:02d}"
        db = run_dir / "memory.db"
        evidence = run_dir / "evidence"
    elif db is None:
        evidence = Path(evidence)
        db = evidence.parent / "memory.db"
    elif evidence is None:
        db = Path(db)
        evidence = db.parent / "evidence"

    db = assert_isolated(db)
    evidence = assert_isolated(evidence)
    db.parent.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(parents=True, exist_ok=True)
    return db, evidence