"""细位置提出程序自检：假提出器、触发条件、拒绝规则、隔离与“不写库”。

只碰隔离库与隔离证据目录（`data/acceptance/` 下），真实 `data/memory.db`、
`data/evidence/` 与 `config/positions.yaml` 前后指纹必须一致。不加载视觉语言
模型；Q-V-01、Q-V-02、Q-V-04 仍标未定。

跑法（在 参考实现/ 下）：
    .\\.venv\\Scripts\\python.exe checks\\check_proposer.py
"""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import isolation  # noqa: E402
import positions  # noqa: E402
from demo.propose_fine_location import (  # noqa: E402
    other_area_names,
    load_slot,
    propose,
    real_db_refused,
    validate_sentence,
)

POSITIONS_FILE = ROOT / "config" / "positions.yaml"
SCRIPT = ROOT / "demo" / "propose_fine_location.py"

SEED = (
    ("entry.cabinet.top", "cam_entry", "玄关", "一路覆盖玄关柜柜面及柜前一小片地面。", "玄关柜"),
    ("living.coffee.top", "cam_coffee", "客厅", "一路覆盖茶几垫所在的一片区域。", "茶几垫"),
    ("dining.table.top", "cam_dining", "餐厅", "一路覆盖餐桌垫所在的一片区域。", "餐桌垫"),
)

passed = 0
failed = 0


def check(condition, label: str) -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"  通过：{label}")
    else:
        failed += 1
        print(f"  失败：{label}")


def _file_fingerprint(folder: Path) -> dict:
    result = {}
    if folder.exists():
        for item in sorted(folder.rglob("*")):
            if item.is_file():
                stat = item.stat()
                result[item.relative_to(folder).as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return result


def _sha256(path: Path):
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _db_rows(db: Path) -> list[tuple]:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return [tuple(row) for row in conn.execute("SELECT * FROM positions ORDER BY slot_id")]
    finally:
        conn.close()


def _seed(conn) -> None:
    positions.ensure_table(conn)
    for slot, cam, area, note, answer in SEED:
        conn.execute(
            "INSERT INTO positions (slot_id, cam_id, area_name, coverage_note,"
            " answer_place_name, fine_location_text, fine_location_confirmed_at,"
            " fine_location_confirmed_by) VALUES (?, ?, ?, ?, ?, '', '', '')",
            (slot, cam, area, note, answer),
        )
    conn.commit()


def _make_jpeg(path: Path) -> None:
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    frame[:, :] = (40, 90, 160)
    ok = cv2.imwrite(str(path), frame)
    if not ok:
        raise SystemExit(f"测试用 JPEG 写不出来：{path}")


def _run_cli(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def main() -> int:
    real_db_before = _sha256(isolation.REAL_DB)
    real_evidence_before = _file_fingerprint(isolation.REAL_EVIDENCE)
    file_before = POSITIONS_FILE.read_bytes()

    db, evidence = isolation.prepare_run("proposer-check")
    check(str(db).startswith(str(isolation.ACCEPTANCE_ROOT)), "隔离库落在 data/acceptance/ 下")
    check(
        str(evidence).startswith(str(isolation.ACCEPTANCE_ROOT)),
        "隔离证据目录落在 data/acceptance/ 下",
    )

    conn = sqlite3.connect(str(db))
    _seed(conn)
    slot_id = "entry.cabinet.top"
    row = load_slot(conn, slot_id)
    areas = other_area_names(conn, slot_id)
    before_rows = _db_rows(db)

    image = evidence / "cam_entry_keys_1_placed_20261129T090001.jpg"
    _make_jpeg(image)
    image_rel = image.relative_to(ROOT).as_posix()
    evidence_before = _file_fingerprint(evidence)
    sentence_count = lambda text: sum(1 for char in text if char in "。！？!?")  # noqa: E731

    print("\n一、触发条件")
    ok, sentence, reason = propose(row, "no/such.jpg", request=False)
    check(ok is False and sentence is None and "来请" in reason, "无人来请时不提出（也不去读图）")
    ok, sentence, reason = propose(row, image_rel, request=True)
    check(
        ok is False and sentence is None and ("待实现" in reason or "未提出" in reason or "不编一句" in reason),
        "假提出器没有真模型时不编一句，返回未提出",
    )
    injected_ok, injected, injected_reason = propose(
        row, image_rel, request=True, sentence="就在玄关柜靠里一点。"
    )
    check(
        injected_ok is True and injected and "玄关" in injected,
        "来请且核对手动注入的成句时可以通过（这不是假提出器编出来的）",
    )
    check(injected is not None and sentence_count(injected) == 1, "至多一句")
    check(all(word not in injected for word in ("附近", "旁边", "应该", "大概", "可能")), "句中没有模糊说法")
    check("\n" not in injected and not injected.startswith("data/"), "输出只有中文句子，不带路径")

    print("\n二、模糊说法、跨区、未登记地点")
    bad_sentences = {
        "就在玄关柜附近吧。": "附近",
        "就在玄关柜旁边。": "旁边",
        "应该在玄关柜。": "应该",
        "大概是玄关柜。": "大概",
        "可能是玄关柜。": "可能",
        "就在客厅茶几上。": "客厅",
        "就在玄关柜，厨房那边。": "厨房",
    }
    for bad, needle in bad_sentences.items():
        ok, result, reason = propose(row, image_rel, request=True, sentence=bad, other_areas=areas)
        check(ok is False and result is None and needle in reason, f"拒绝“{bad}”（{needle}）")

    print("\n三、不成句")
    for bad in ("", "，。！", "就在玄关柜这一带。靠里一点。", "就在玄关柜这一带吗？", "在玄关柜哪一带？"):
        ok, result, _ = propose(row, image_rel, request=True, sentence=bad, other_areas=areas)
        check(ok is False and result is None, f"拒绝“{bad}”")

    print("\n四、只重复区域名、图像与目录")
    ok, result, _ = propose(row, image_rel, request=True, sentence="玄关柜。", other_areas=areas)
    check(ok is False and result is None, "只把区域名再说一遍，不算提出成功")
    ok, _reason = validate_sentence("玄关柜第二层抽屉。", row, areas)
    check(ok is True, "更细的一句（玄关柜第二层抽屉）通过核对")
    ok, result, _ = propose(row, "data/acceptance/not-there.jpg", request=True)
    check(ok is False and result is None, "图像不存在时不提出")
    ok, result, _ = propose(row, str(image), request=True)
    check(ok is False and result is None, "绝对路径被拒绝")
    ok, result, _ = propose(row, "../memory.db", request=True)
    check(ok is False and result is None, "带上一级目录的路径被拒绝")
    ok, result, _ = propose(row, "config/sites.yaml", request=True)
    check(ok is False and result is None, "证据目录以外的文件被拒绝")

    print("\n五、已确认说明与没有模型")
    conn.execute("UPDATE positions SET fine_location_text = '玄关柜第二层' WHERE slot_id = ?", (slot_id,))
    conn.commit()
    row_confirmed = load_slot(conn, slot_id)
    ok, result, reason = propose(row_confirmed, image_rel, request=True)
    check(ok is False and result is None and "已有确认" in reason, "已有确认过的细位置说明时不再提出")
    conn.execute("UPDATE positions SET fine_location_text = '' WHERE slot_id = ?", (slot_id,))
    conn.commit()

    ok, result, reason = propose(row, image_rel, request=True, proposer="none")
    check(ok is False and result is None and "Q-V-02" in reason, "没有可用提出模型时返回未提出")
    check("未加载视觉语言模型" in reason, "并写明未加载视觉语言模型")

    print("\n六、不写库、不写文件、不存新图")
    check(_db_rows(db) == before_rows, "隔离库的 positions 行前后一致")
    check(_file_fingerprint(evidence) == evidence_before, "证据目录没有多出或改动文件")
    check(POSITIONS_FILE.read_bytes() == file_before, "config/positions.yaml 未被改动")
    check(not real_db_refused(image), "隔离证据路径不会被误判成真实库")

    print("\n七、命令行")
    proc = _run_cli(
        ["--db", str(db), "--slot-id", slot_id, "--image", image_rel, "--proposer", "fake", "--json"]
    )
    check(proc.returncode == 0, f"--proposer fake --json 退出码为 0（实际 {proc.returncode}）")
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        payload = {}
    reason = payload.get("reason") or ""
    check(
        payload.get("ok") is False and not payload.get("sentence") and ("待实现" in reason or "不编一句" in reason),
        "假提出器没有真模型时 JSON 为未提出，不编一句",
    )
    check(_db_rows(db) == before_rows, "命令行跑完库仍未被写")

    proc = _run_cli(
        ["--db", str(db), "--slot-id", slot_id, "--image", image_rel, "--proposer", "none"]
    )
    check(proc.returncode == 0, f"--proposer none 退出码为 0（实际 {proc.returncode}）")
    check("未加载视觉语言模型，Q-V-02 未定" in proc.stdout, "--proposer none 明确打印未定")
    check("未提出" in proc.stdout, "--proposer none 返回未提出")

    proc = _run_cli(
        ["--db", str(isolation.REAL_DB), "--slot-id", slot_id, "--image", image_rel]
    )
    check(proc.returncode == 2, f"指向真实库时退出码为 2（实际 {proc.returncode}）")
    check("真实" in proc.stdout, "指向真实库时明确拒绝")

    proc = _run_cli(["--db", str(ROOT / "data" / "acceptance" / "no-such.db"), "--slot-id", slot_id, "--image", image_rel])
    check(proc.returncode == 2, f"隔离库不存在时退出码为 2（实际 {proc.returncode}）")

    check(_run_cli(["--help"]).returncode == 0, "--help 退出码为 0")

    print("\n八、真实数据前后未变")
    check(_sha256(isolation.REAL_DB) == real_db_before, "真实 data/memory.db 未被触碰")
    check(_file_fingerprint(isolation.REAL_EVIDENCE) == real_evidence_before, "真实 data/evidence/ 未被触碰")

    conn.close()

    print(f"\n细位置提出程序自检：{passed}/{passed + failed} 条通过。")
    if failed:
        print(f"失败 {failed} 条。")
        return 1
    print("未加载视觉语言模型；Q-V-01 / Q-V-02 / Q-V-04 仍未定。")
    return 0


if __name__ == "__main__":
    sys.exit(main())