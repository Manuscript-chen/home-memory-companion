"""让各节点目录里的模块仍用原来的写法：from memory import connect。

每个节点一个目录，方便几个人分头改。这些目录被加进 sys.path，
所以模块名就是文件名，不带目录前缀。因此全仓库的 .py 文件名不能重名。
voice/ 与 webapp/ 是带 __init__.py 的 Python 包，随 REPO_ROOT 自动可导入，
不把它们自身放进 sys.path，避免包内 config.py 遮蔽其他模块。

入口脚本在 import 本项目其他模块之前，先把 common 放进 sys.path，再 import nodepath。
"""

import sys

from paths import REPO_ROOT

# 检测节点目前没有单独的 .py，调用写在 demo/run_camera.py 里。
NODE_DIRS = (
    "common",
    "config",
    "capture",
    "gating",
    "tracking",
    "state_machine",
    "memory",
    "qa",
    "reminders",
    "demo",
    "tools",
)


def install():
    root_str = str(REPO_ROOT)
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    for name in NODE_DIRS:
        path = str(REPO_ROOT / name)
        if path not in sys.path:
            sys.path.append(path)


install()
