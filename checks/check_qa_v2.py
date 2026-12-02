"""t4 自检：问答 v2、多分记、细位置、叫法同步、向量开关。

只写隔离路径（系统临时目录 / data/acceptance/）。真实 `data/memory.db`、
`data/evidence/`、`config/vocab.yaml`、`config/sites.yaml` 一律只读；
叫法用例使用词表副本。

运行：.venv\\Scripts\\python.exe checks\\check_qa_v2.py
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
import sqlite3
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import answer
import isolation
import memory
import positions
import vec_memory as vec
import vocab_ops
from ask import ask_once

VOCAB_PATH = ROOT / "config" / "vocab.yaml"
SITES_PATH = ROOT / "config" / "sites.yaml"
TS1 = "2026-11-29T09:00:01"
TS2 = "2026-11-29T09:05:02"
TS3 = "2026-11-29T09:10:03"

POSITIONS_FIXTURE = """# 自检用临时位置文件，不是 config/positions.yaml
positions:
  - slot_id: entry.cabinet.top
    cam_id: cam_entry
    area_name: 玄关
    install_corner: 左上
    install_height_m: 1.2
    tilt_deg: 15
    coverage_note: 覆盖门口
    install_photo_path: data/evidence/install_entry.jpg
    answer_place_name: 玄关柜上
    fine_location_text: ""
    fine_location_confirmed_at: ""
    fine_location_confirmed_by: ""
  - slot_id: living.coffee.top
    cam_id: cam_living
    area_name: 客厅
    install_corner: 右下
    install_height_m: null
    tilt_deg: null
    coverage_note: 覆盖茶几
    install_photo_path: ""
    answer_place_name: 茶几上
    fine_location_text: ""
    fine_location_confirmed_at: ""
    fine_location_confirmed_by: ""
"""

CASES = []
_META = {}

with VOCAB_PATH.open(encoding="utf-8") as _handle:
    import yaml

    VOCAB = yaml.safe_load(_handle)


def case(fn):
    CASES.append(fn)
    return fn


def _table_exists(conn, name) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def _columns(conn, name):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({name})")]


def _count(conn, sql, args=()):
    return int(conn.execute(sql, args).fetchone()[0])


def _expect_error(fn, error_cls=ValueError, label=""):
    try:
        fn()
    except error_cls as exc:
        return exc
    raise AssertionError(f"本应抛 {error_cls.__name__}：{label}")


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _fingerprint():
    """真实库、真实证据、真实词表与检测名单的指纹。"""
    db = None
    if isolation.REAL_DB.exists():
        db = _sha256(isolation.REAL_DB)
    evidence = []
    if isolation.REAL_EVIDENCE.exists():
        for path in sorted(isolation.REAL_EVIDENCE.iterdir()):
            if path.is_file():
                evidence.append((path.name, path.stat().st_size))
    return db, evidence, _sha256(VOCAB_PATH), _sha256(SITES_PATH)


def _new_conn(tmp):
    return memory.connect(Path(tmp) / "qa.db")


def _sentence(conn, object_id):
    states = memory.get_states(conn, object_id)
    return answer.sentence_for_states(
        VOCAB, object_id, states, answer.load_fine_locations(conn)
    )


@case
def case_recall_config_and_table44():
    assert vec.recall_enabled() is True, "出厂配置 enabled 应为 true"
    for field in (
        "enabled",
        "score_floor",
        "score_gap",
        "top_k",
        "model_dir",
        "embedding_dim",
        "time_lexicon",
    ):
        assert field in vec.RECALL, f"recall.yaml 缺字段 {field}"
    assert vec.RECALL["score_floor"] == 0.55
    assert vec.RECALL["score_gap"] == 0.05
    assert isinstance(vec.RECALL["time_lexicon"], dict) and vec.RECALL["time_lexicon"]

    with tempfile.TemporaryDirectory() as tmp:
        conn = _new_conn(tmp)
        try:
            assert _columns(conn, "recall_vectors") == [
                "vector_id",
                "kind",
                "event_id",
                "object_id",
                "instance_id",
                "source_text",
                "embedding",
                "created_at",
            ], f"表 44 列不对：{_columns(conn, 'recall_vectors')}"
            event_id = memory.apply_event(
                conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", ""
            )
            row = conn.execute(
                "SELECT kind, event_id, object_id, instance_id, source_text, embedding"
                " FROM recall_vectors WHERE kind = 'event'"
            ).fetchone()
            assert row is not None, "写事件后应有 kind=event 的向量行"
            assert row["event_id"] == event_id
            assert row["object_id"] == "keys" and row["instance_id"] == 1
            assert "钥匙" in row["source_text"] and "玄关柜" in row["source_text"]
            assert len(row["embedding"]) == vec.embedding_dim() * 4
        finally:
            conn.close()


@case
def case_multi_instance_all_positions():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _new_conn(tmp)
        try:
            first = memory.apply_event(
                conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", "",
                instance_id=1,
            )
            second = memory.apply_event(
                conn, TS2, "keys", "living.coffee.top", "placed", 0.92, "cam_coffee", "",
                instance_id=2,
            )
            assert first != second
            states = memory.get_states(conn, "keys")
            assert [state["instance_id"] for state in states] == [1, 2]
            reply = _sentence(conn, "keys")
            assert reply.count("摄像头看到钥匙") == 2, f"两条分记都应说出来：{reply!r}"
            assert "玄关柜" in reply and "茶几垫" in reply, reply
            assert "尚未分开" not in reply
        finally:
            conn.close()


@case
def case_unseparated_temp_sentence():
    assert "Q-MEM-4" in answer.UNSEPARATED_NOTE
    with tempfile.TemporaryDirectory() as tmp:
        conn = _new_conn(tmp)
        try:
            memory.apply_event(
                conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", "",
                instance_id=1,
            )
            memory.apply_event(
                conn, TS2, "keys", "entry.cabinet.top", "unseparated", 0.45, "", "",
                instance_id=2,
            )
            reply = _sentence(conn, "keys")
            assert reply == answer.UNSEPARATED_TEMP, f"多行含 unseparated 应说临时句：{reply!r}"
            for slot in VOCAB["slots"]:
                assert slot["canonical_name"] not in reply, "临时句不得挑一件的位置"
            assert not any(ch.isdigit() for ch in reply), "临时句不得播具体数量"

            # 单行 unseparated 也走临时句，不退化成“没有记录”。
            memory.apply_event(
                conn, TS3, "glasses_case", "living.coffee.top", "unseparated", 0.45, "", "",
                instance_id=1,
            )
            single = _sentence(conn, "glasses_case")
            assert single == answer.UNSEPARATED_TEMP, single
            assert "眼镜盒" not in single, "临时句不得只挑其中一件"
        finally:
            conn.close()


@case
def case_fine_location_confirmed_only():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "positions.yaml"
        path.write_text(POSITIONS_FIXTURE, encoding="utf-8")
        conn = _new_conn(tmp)
        try:
            positions.sync_from_file(conn, path)
            memory.apply_event(
                conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", ""
            )
            plain = _sentence(conn, "keys")
            assert "玄关柜" in plain and "玄关柜第二层抽屉" not in plain

            # 只写文本、没有确认时间和确认人：不算已确认，回答不变。
            conn.execute(
                "UPDATE positions SET fine_location_text = '玄关柜第二层抽屉'"
                " WHERE slot_id = 'entry.cabinet.top'"
            )
            conn.commit()
            assert "玄关柜第二层抽屉" not in _sentence(conn, "keys")

            positions.update_fine_location(
                conn,
                "entry.cabinet.top",
                "玄关柜第二层抽屉",
                "2026-11-29T10:00",
                "女儿",
                path=path,
            )
            reply = _sentence(conn, "keys")
            assert "玄关柜第二层抽屉" in reply, f"已确认细位置应进位置句：{reply!r}"
            assert "玄关柜" not in reply.replace("玄关柜第二层抽屉", ""), reply
            assert "玄关柜第二层抽屉" in path.read_text(encoding="utf-8")
            assert answer.load_fine_locations(conn)["entry.cabinet.top"] == "玄关柜第二层抽屉"
        finally:
            conn.close()


@case
def case_alias_add_withdraw_sync():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_vocab = Path(tmp) / "vocab.yaml"
        tmp_vocab.write_text(VOCAB_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        conn = _new_conn(tmp)
        try:
            change_id = vocab_ops.add_alias(
                conn,
                "keys",
                "大门钥匙串",
                confirmed_at="2026-11-29T10:00",
                confirmed_by="女儿",
                vocab_path=tmp_vocab,
            )
            row = conn.execute(
                "SELECT * FROM alias_changes WHERE change_id = ?", (change_id,)
            ).fetchone()
            assert row["action"] == "add" and row["withdrawn"] == 0
            assert row["confirmed_by"] == "女儿"
            loaded = vocab_ops.load_vocab(tmp_vocab)
            keys = [obj for obj in loaded["objects"] if obj["id"] == "keys"][0]
            assert "大门钥匙串" in keys["aliases"]
            assert keys["canonical_name"] == "钥匙", "加叫法不能改标准名"
            assert len(loaded["objects"]) == len(VOCAB["objects"])
            text = tmp_vocab.read_text(encoding="utf-8")
            assert "# “看报纸的眼镜”是 Q2 未定的残留叫法" in text, "词表注释应保留"

            prompt = vocab_ops.alias_prompt(loaded, "keys", "大门钥匙串")
            assert "钥匙" in prompt and "大门钥匙串" in prompt

            withdraw_id = vocab_ops.withdraw_alias(
                conn,
                "keys",
                "大门钥匙串",
                confirmed_at="2026-11-29T10:05",
                confirmed_by="女儿",
                vocab_path=tmp_vocab,
            )
            row = conn.execute(
                "SELECT * FROM alias_changes WHERE change_id = ?", (withdraw_id,)
            ).fetchone()
            assert row["action"] == "withdraw" and row["source_change_id"] == change_id
            add_row = conn.execute(
                "SELECT withdrawn FROM alias_changes WHERE change_id = ?", (change_id,)
            ).fetchone()
            assert add_row["withdrawn"] == 1
            loaded = vocab_ops.load_vocab(tmp_vocab)
            keys = [obj for obj in loaded["objects"] if obj["id"] == "keys"][0]
            assert "大门钥匙串" not in keys["aliases"]
            assert keys["canonical_name"] == "钥匙"
            _expect_error(
                lambda: vocab_ops.withdraw_alias(
                    conn,
                    "keys",
                    "大门钥匙串",
                    confirmed_at="2026-11-29T10:10",
                    confirmed_by="女儿",
                    vocab_path=tmp_vocab,
                ),
                ValueError,
                "同一添加只能撤一次",
            )
            assert _sha256(SITES_PATH) == _META["sites_before"], "加叫法不得改检测名单"
        finally:
            conn.close()


@case
def case_alias_file_failure_warns():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_vocab = Path(tmp) / "vocab.yaml"
        tmp_vocab.write_text(VOCAB_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        conn = _new_conn(tmp)
        original = vocab_ops._write_vocab
        try:
            def boom(path, text):
                raise OSError("模拟写盘失败")

            vocab_ops._write_vocab = boom
            error = _expect_error(
                lambda: vocab_ops.add_alias(
                    conn,
                    "keys",
                    "备用钥匙串",
                    confirmed_at="2026-11-29T10:00",
                    confirmed_by="女儿",
                    vocab_path=tmp_vocab,
                ),
                vocab_ops.AliasSyncError,
                "文件写失败",
            )
            assert "两处可能不一致" in str(error), str(error)
            # 库已经写入，文件没有：这正是要提示人工核对的状态。
            assert _count(
                conn,
                "SELECT COUNT(*) FROM alias_changes"
                " WHERE alias_text = '备用钥匙串' AND action = 'add'",
            ) == 1
            assert "备用钥匙串" not in tmp_vocab.read_text(encoding="utf-8")
        finally:
            vocab_ops._write_vocab = original
            conn.close()


@case
def case_recall_switch_off_keeps_rows():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _new_conn(tmp)
        try:
            vec.RECALL["enabled"] = True
            memory.apply_event(
                conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", ""
            )
            vec.prepare(conn)
            before_events = _count(
                conn, "SELECT COUNT(*) FROM recall_vectors WHERE kind = 'event'"
            )
            before_aliases = _count(
                conn, "SELECT COUNT(*) FROM recall_vectors WHERE kind = 'alias'"
            )
            assert before_events >= 1 and before_aliases >= 1

            vec.RECALL["enabled"] = False
            assert vec.recall_enabled() is False
            memory.apply_event(
                conn, TS2, "keys", "entry.cabinet.top", "removed", 0.85, "cam_entry", ""
            )
            assert vec.prepare(conn) is None
            assert _count(
                conn, "SELECT COUNT(*) FROM recall_vectors WHERE kind = 'event'"
            ) == before_events, "关闭后不得写新行"
            assert _count(
                conn, "SELECT COUNT(*) FROM recall_vectors WHERE kind = 'alias'"
            ) == before_aliases, "关闭后不得删旧行"

            reply, _, path = ask_once(conn, VOCAB, "钥匙早上放哪了", None)
            assert "这个时间段" not in reply, f"关闭后不得按时间段过滤：{reply!r}"
            assert "最后出现在玄关柜" in reply, reply
            assert path == "精确命中", f"关闭后应按第 10 章精确回答，实际 {path}"

            vec.RECALL["enabled"] = True
            vec.prepare(conn)
            assert _count(
                conn, "SELECT COUNT(*) FROM recall_vectors WHERE kind = 'event'"
            ) == 2, "重开后应补齐缺的事件行"
            assert _count(
                conn, "SELECT COUNT(*) FROM recall_vectors WHERE kind = 'alias'"
            ) == sum(len(obj["aliases"]) for obj in VOCAB["objects"])
        finally:
            vec.RECALL["enabled"] = True
            conn.close()


@case
def case_legacy_vec_events_rebuilt():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _new_conn(tmp)
        try:
            conn.execute("CREATE TABLE vec_events (id INTEGER PRIMARY KEY, blob BLOB)")
            conn.execute("INSERT INTO vec_events (id, blob) VALUES (1, x'00')")
            conn.commit()
            memory.apply_event(
                conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", ""
            )
            vec.prepare(conn)
            assert not _table_exists(conn, "vec_events"), "首次重建后旧 vec_events 应删除"
            assert _count(
                conn, "SELECT COUNT(*) FROM recall_vectors WHERE kind = 'event'"
            ) >= 1
            assert vec._meta_get(conn, "recall_model_sig") == vec.embedder().signature()
        finally:
            conn.close()


@case
def case_ask_acceptance_cli():
    # 非隔离库：拒绝，且不打开真实库。
    result = subprocess.run(
        [
            sys.executable,
            "qa/ask.py",
            "--acceptance",
            "--db",
            str(isolation.REAL_DB),
            "钥匙在哪",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode != 0, "验收模式必须拒绝真实库"
    assert "拒绝" in result.stderr, result.stderr

    # 隔离库：正常回答。库必须落在 data/acceptance/ 下，不能再用临时目录。
    run_dir = ROOT / "data" / "acceptance" / "ask-cli-check"
    run_dir.mkdir(parents=True, exist_ok=True)
    db = run_dir / "ask.db"
    conn = memory.connect(db)
    try:
        memory.apply_event(
            conn, TS1, "keys", "entry.cabinet.top", "placed", 0.91, "cam_entry", ""
        )
    finally:
        conn.close()
    result = subprocess.run(
        [
            sys.executable,
            "qa/ask.py",
            "--acceptance",
            "--db",
            str(db),
            "钥匙在哪",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "摄像头看到钥匙在玄关柜" in result.stdout, result.stdout
    assert "路径：精确命中" in result.stderr, result.stderr


@case
def case_real_data_untouched():
    after = _fingerprint()
    assert _META["real_before"] == after, (
        f"真实库/证据/词表/检测名单被改动了：{_META['real_before']} -> {after}"
    )


def main() -> int:
    _META["real_before"] = _fingerprint()
    _META["sites_before"] = _sha256(SITES_PATH)

    failures = []
    for fn in CASES:
        try:
            fn()
        except Exception:
            failures.append(fn.__name__)
            print(f"[FAIL] {fn.__name__}")
            traceback.print_exc()
        else:
            print(f"[PASS] {fn.__name__}")

    print()
    if failures:
        print(f"{len(failures)} 项失败：" + "、".join(failures))
        return 1
    print(f"全部 {len(CASES)} 项通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())