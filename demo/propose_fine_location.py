"""细位置提出程序（第 4 章“细位置怎样先提出”）。

只做可测试的接口与**假提出器**：不加载视觉语言模型，不调用采集、检测、跟踪、
状态机和第 13.3 节的核对器，不写数据库，不改 `config/positions.yaml`，不另存图。

来请发生在第 9 章已有的本机界面上（程序路径尚未写出）。界面把某一次放下已经
存下的证据 JPEG 路径，连同该处已登记的 cam_id、slot_id、area_name、
coverage_note、answer_place_name 交给这里。只有同时满足下面几条才提出一次：

1. 有人来请（调用方显式传 `request=True`；默认不自动提出）；
2. 这一处 `fine_location_text` 仍为空；
3. 那张 JPEG 仍是允许的证据目录里的一个可读文件。

提出器给出的至多一句中文只留在这一次界面的内存里，不写 `fine_location_text`、
`fine_location_confirmed_at`、`fine_location_confirmed_by`，也不写进附录文件。
确认之后怎样写库，见第 9 章 `positions.update_fine_location`，本程序不调用它。

假提出器同样把下列输入当成“未提出”：附近、旁边、应该、大概、可能，另一路的
区域名称，指到尚未登记的地点，空的、只有标点的、不止一句的、带问号的，以及
只把这一路 area_name 再说一遍、并没有更细的地方。

Q-V-01（夜间红外）、Q-V-02（用什么模型、怎样加载）、Q-V-04（同一处多张放下图
时来请用哪一张）都还没定；本程序按白天已存的放下 JPEG 处理，不选图，也不加载
真模型。`--proposer none` 表示没有可用的提出模型：返回未提出，不编模板句充数。
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import argparse
import json
import sqlite3
import sys
from pathlib import Path, PurePosixPath

ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from accept_paths import ACCEPTANCE_ROOT, AcceptancePathError, assert_acceptance_path  # noqa: E402

REAL_DB = ROOT / "data" / "memory.db"
EVIDENCE_ROOTS = (ACCEPTANCE_ROOT,)

ROW_FIELDS = (
    "slot_id",
    "cam_id",
    "area_name",
    "coverage_note",
    "answer_place_name",
    "fine_location_text",
)

# 计划书写明要当成“未提出”的模糊说法（第 4 章、第 9 章）。
FUZZY_WORDS = ("附近", "旁边", "应该", "大概", "可能")
QUESTION_WORDS = ("？", "?", "吗", "哪")
TERMINATORS = "。！？!?"

# 尚未登记的房间叫法：说法里指到这些地方，不拿去请人确认。
UNREGISTERED_PLACES = ("厨房", "卧室", "卫生间", "浴室", "阳台", "书房", "走廊", "车库")

# 只重复区域名时，去掉这些通用词以后应当还剩不下内容。
SCAFFOLD_WORDS = (
    "就在",
    "是在",
    "在",
    "这一带",
    "一带",
    "这里",
    "里面",
    "里边",
    "的",
    "是",
    "了",
    "吧",
    "呢",
)

PUNCTUATION = "，。！？、；：,.!?;:…—－- \t\r\n“”‘’\"'（）()《》"


class ProposalError(ValueError):
    """调用方给的东西不对（例如把真实库当隔离库递进来）。"""


def real_db_refused(path) -> bool:
    """判断 --db 是否指向真实的 data/memory.db；真实库一律不打开。"""
    if str(path or "").strip() == "":
        return False
    try:
        return Path(path).resolve() == REAL_DB.resolve()
    except OSError:
        return False


def _connect_readonly(db_path) -> sqlite3.Connection:
    """只读打开隔离库；真实库和 acceptance 以外的路径一律拒绝。"""
    try:
        path = assert_acceptance_path(db_path)
    except AcceptancePathError as exc:
        raise ProposalError(str(exc)) from exc
    if real_db_refused(path):
        raise ProposalError(f"拒绝打开真实库：只允许隔离库（{REAL_DB.name} 不打开）。")
    if not path.is_file():
        raise ProposalError(f"隔离库不存在：{path}")
    uri = f"file:{path.as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def load_slot(conn, slot_id: str) -> dict | None:
    """读该 slot 已登记的位置行；读不到、或表还不存在时返回 None。"""
    try:
        cursor = conn.execute(
            "SELECT slot_id, cam_id, area_name, coverage_note,"
            " answer_place_name, fine_location_text"
            " FROM positions WHERE slot_id = ?",
            (str(slot_id or "").strip(),),
        )
    except sqlite3.OperationalError:
        return None
    row = cursor.fetchone()
    if row is None:
        return None
    return dict(zip(ROW_FIELDS, row))


def other_area_names(conn, slot_id: str) -> list[str]:
    """其他几路已经登记的区域名；说法里落到这些地方就算对不上。"""
    try:
        rows = conn.execute(
            "SELECT slot_id, area_name FROM positions"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    names = []
    for row_slot, area in rows:
        area = str(area or "").strip()
        if not area or row_slot == slot_id:
            continue
        if area not in names:
            names.append(area)
    return names


def _is_blank(text: str) -> bool:
    return all(char in PUNCTUATION or char.isspace() for char in text)


def _sentence_shape(text: str) -> str | None:
    """返回未提出的原因；成句时返回 None。"""
    text = str(text or "").strip()
    if not text or _is_blank(text):
        return "空的或只有标点，不成句"
    if "\n" in text or "\r" in text:
        return "不止一句"
    marks = [index for index, char in enumerate(text) if char in TERMINATORS]
    if len(marks) > 1:
        return "不止一句"
    if len(marks) == 1 and marks[0] != len(text) - 1:
        return "不止一句"
    if any(word in text for word in QUESTION_WORDS):
        return "是问句，不拿去请人确认"
    return None


def _finer_than_area_name(text: str, row: dict) -> bool:
    """除了区域名/回答用名称以外，必须还剩一点更细的地方。"""
    residue = text
    for word in (str(row.get("area_name") or ""), str(row.get("answer_place_name") or "")):
        if word:
            residue = residue.replace(word, "")
    for word in SCAFFOLD_WORDS:
        residue = residue.replace(word, "")
    residue = "".join(char for char in residue if char not in PUNCTUATION)
    return len(residue) >= 2


def validate_sentence(sentence, row: dict, other_areas=()) -> tuple[bool, str]:
    """按第 4 章的规则核对一句候选细位置；返回 (是否可以请人确认, 原因)。"""
    shape_reason = _sentence_shape(str(sentence or ""))
    if shape_reason is not None:
        return False, shape_reason

    text = str(sentence).strip()
    for word in FUZZY_WORDS:
        if word in text:
            return False, f"含未批准的模糊说法“{word}”"

    area = str(row.get("area_name") or "").strip()
    place = str(row.get("answer_place_name") or "").strip()
    if not area and not place:
        return False, "这一路没有登记区域名，无法核对"

    for name in other_areas:
        name = str(name or "").strip()
        if name and name not in (area, place) and name in text:
            return False, f"说法落到了另一路已登记的区域“{name}”"

    if area and area not in text and place and place not in text:
        return False, "对不上这一路已经登记的区域"

    for place_name in UNREGISTERED_PLACES:
        if place_name in text and place_name not in (area, place):
            return False, f"指到尚未登记的地点“{place_name}”"

    if not _finer_than_area_name(text, row):
        return False, "只是把区域名再说一遍，没有更细的地方"

    return True, "成句，且对得上这一路已登记的区域"


def _evidence_path_error(image_path, root: Path) -> str | None:
    """路径必须在许可的证据目录内，且不能是绝对路径或带 `..`。"""
    raw = str(image_path or "").strip()
    if not raw:
        return "这次放下没有存下证据图"
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("//") or (len(normalized) > 1 and normalized[1] == ":"):
        return "证据图路径不能用绝对路径"
    parts = PurePosixPath(normalized).parts
    if ".." in parts:
        return "证据图路径不能带上一级目录"
    target = (root / normalized).resolve()
    for allowed in EVIDENCE_ROOTS:
        allowed = allowed.resolve()
        if target == allowed or allowed in target.parents:
            break
    else:
        return "证据图不在允许的证据目录内"
    if not target.is_file():
        return "那张证据图已经不在磁盘上"
    return None


def _read_image_ok(target: Path) -> bool:
    try:
        import cv2  # noqa: PLC0415 - 只有真要读图时才需要
    except Exception:  # noqa: BLE001 - 没有 cv2 时按读失败处理
        return False
    try:
        image = cv2.imread(str(target))
    except Exception:  # noqa: BLE001 - 读失败不抛给调用方
        return False
    return image is not None and getattr(image, "size", 0) > 0


def _fake_sentence(row: dict) -> str:
    """待实现。假提出器不要编一句来充数，本函数目前不被 propose 调用。"""
    raise NotImplementedError("假提出器待实现，不编一句充数")


def propose(
    row: dict,
    image_path,
    proposer: str = "fake",
    request: bool = False,
    other_areas=(),
    sentence=None,
    root: Path = ROOT,
) -> tuple[bool, str | None, str]:
    """算一次提出；返回 (是否提出, 那一句或 None, 原因)。

    不写库、不写文件、不打印路径。`sentence` 只给核对脚本注入已有句子用，
    不是提出器自己编出来的。
    """
    if not request:
        return False, None, "没有人来请，不提出"
    if str(row.get("fine_location_text") or "").strip():
        return False, None, "这一处已有确认过的细位置说明，不再提出"

    proposer = str(proposer or "").strip().lower()
    if proposer == "none":
        return False, None, "没有可用的提出模型（未加载视觉语言模型，Q-V-02 未定）"
    if proposer != "fake":
        return False, None, f"不认识的提出器：{proposer!r}"

    # 假提出器待实现：没有真模型时不编一句。核对脚本如果自己注入了句子，
    # 只走核对，不把它当成模型提出的结果。
    if sentence is None:
        return False, None, "假提出器待实现，没有可用的真模型，不编一句"

    path_error = _evidence_path_error(image_path, Path(root))
    if path_error is not None:
        return False, None, path_error

    candidate = sentence
    ok, reason = validate_sentence(candidate, row, other_areas=other_areas)
    if not ok:
        return False, None, reason
    return True, candidate, reason


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "细位置提出程序：只返回至多一句中文供确认，不写库、不写 positions.yaml；"
            "假提出器不加载视觉语言模型（Q-V-02 未定）。"
        )
    )
    parser.add_argument("--db", required=True, help="隔离库路径；指向真实 data/memory.db 时拒绝")
    parser.add_argument("--slot-id", required=True, help="位置编号，例如 entry.cabinet.top")
    parser.add_argument("--image", required=True, help="这次放下已存下的证据 JPEG（仓库相对路径）")
    parser.add_argument(
        "--proposer",
        choices=("fake", "none"),
        default="fake",
        help="fake 用固定假提出器；none 表示没有可用的提出模型",
    )
    parser.add_argument("--json", action="store_true", help="用 JSON 输出到 stdout")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if real_db_refused(args.db):
        print("拒绝：--db 指向真实的 data/memory.db；提出程序只在隔离库上核对。")
        return 2
    try:
        conn = _connect_readonly(args.db)
    except ProposalError as exc:
        print(f"未提出：{exc}")
        return 2

    try:
        row = load_slot(conn, args.slot_id)
        if row is None:
            ok, sentence, reason = False, None, "库里没有这个位置，或位置表还没建立"
        else:
            ok, sentence, reason = propose(
                row,
                args.image,
                proposer=args.proposer,
                request=True,
                other_areas=other_area_names(conn, args.slot_id),
            )
    finally:
        conn.close()

    if args.proposer == "none":
        print("未加载视觉语言模型，Q-V-02 未定。")

    if args.json:
        print(
            json.dumps(
                {"ok": ok, "sentence": sentence, "reason": reason, "proposer": args.proposer},
                ensure_ascii=False,
            )
        )
    elif ok:
        print(f"提出（未确认，不写库）：{sentence}")
    else:
        print(f"未提出：{reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())