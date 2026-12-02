"""到点在屏幕上提问。确认只能记成口述，不能从摄像头推断已经做完。

命令行必须同时给出 --acceptance 和 --db，库必须在 data/acceptance/ 下。
不能默认打开日常库 data/memory.db。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import sys
from datetime import datetime
from pathlib import Path

from accept_paths import AcceptancePathError, assert_acceptance_path
from memory import add_plan, confirm_plan, connect, due_plans, list_plans

ROOT = _REPO_ROOT

USAGE = """用法：
  python remind.py --acceptance --db <隔离库> add 吃药 2026-11-18T08:00:00
  python remind.py --acceptance --db <隔离库> list
  python remind.py --acceptance --db <隔离库> due
  python remind.py --acceptance --db <隔离库> confirm 1
必须同时给出 --acceptance 和 --db，库必须在 data/acceptance/ 下。
不能默认打开日常库 data/memory.db。
时间写成 2026-11-18T08:00:00 这种形式。确认来源固定是口述。"""


def take_flags(argv):
    """从参数里取出 --acceptance 和 --db，其余保持原顺序。"""
    acceptance = False
    db = None
    rest = []
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--acceptance":
            acceptance = True
            index += 1
            continue
        if item == "--db":
            if index + 1 >= len(argv):
                raise AcceptancePathError("拒绝：--db 后面要有隔离库路径。")
            db = argv[index + 1]
            index += 2
            continue
        rest.append(item)
        index += 1
    return acceptance, db, rest


def main():
    if len(sys.argv) < 2 or sys.argv[1] in {"-h", "--help"}:
        raise SystemExit(USAGE)
    try:
        acceptance, db, rest = take_flags(sys.argv[1:])
        if (not acceptance) or (not db):
            raise AcceptancePathError(
                "拒绝：必须同时使用 --acceptance 和 --db，指向 data/acceptance/ 下的隔离库。"
                "不能默认打开日常库 data/memory.db。"
            )
        db_path = assert_acceptance_path(db)
    except AcceptancePathError as exc:
        text = str(exc)
        print(text if text.startswith("拒绝") else f"拒绝：{text}", file=sys.stderr)
        return 2
    if not rest:
        raise SystemExit(USAGE)
    command = rest[0]
    conn = connect(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    if command == "add":
        if len(rest) != 3:
            raise SystemExit(USAGE)
        title, due = rest[1], rest[2]
        datetime.fromisoformat(due)
        plan_id = add_plan(conn, title, due)
        print(f"已记下 #{plan_id} {title}，到 {due} 提问。")
    elif command == "list":
        rows = list_plans(conn)
        if not rows:
            print("还没有计划。")
        for row in rows:
            state = "已口述确认" if row["done"] else "未确认"
            print(f"#{row['id']} {row['title']} 到点 {row['due_ts']} {state}")
    elif command == "due":
        rows = due_plans(conn, now)
        if not rows:
            print("现在没有到点的事。")
        for row in rows:
            print(
                f"到点了：{row['title']}。做了吗？"
                f"做了请运行 python remind.py --acceptance --db <隔离库> confirm {row['id']}"
            )
    elif command == "confirm":
        if len(rest) != 2:
            raise SystemExit(USAGE)
        confirm_plan(conn, int(rest[1]), now)
        print(f"#{rest[1]} 已记为口述确认。这不是摄像头看见的结果。")
    else:
        raise SystemExit(USAGE)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except ValueError as exc:
        raise SystemExit(f"参数不对：{exc}") from exc
