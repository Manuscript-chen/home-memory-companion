"""本机只读 Web 查看器（T20）。

``webapp.server`` 只用标准库 ``http.server`` + ``sqlite3``，以只读方式打开
记忆库。不是计划书第 9 章的最终老人界面：最终查看入口（Q-PE-5）与来请操作
（Q-V-04）仍未定。
"""
import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

