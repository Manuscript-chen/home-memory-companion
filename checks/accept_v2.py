"""v2.1 总验收：真实库/证据清单与哈希复核 + 原有 v2 六条命令 + 内存 J/细位置自检 + 语音入口。

输出写到 data/acceptance-logs/v2.1-<时间戳>/：
- 每条命令一个 .log；
- 语音命令各自的 evidence 目录与 summary.json（--output 固定在本轮日志目录下）；
- 本文件写总 summary.json。

总判定：全部正向命令达到各自期望（退出 0，语音摘要 verdict 为 pass/pass_with_pending
且 real_data_unchanged=true），4 条隔离反向检查退出 2，真实 data/memory.db 与
data/evidence 的 size/mtime/sha256 前后一致，语音相关配置哈希不变，才退出 0。
human/tv/compare 按要求不执行，只在 summary 里记为 not_run / not_executed。

不打开、不清理真实库；所有演示命令自己会新建 data/acceptance/ 下的隔离目录。
老的 data/acceptance-logs/v2-*/summary.json 保持不动。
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
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = _REPO_ROOT
REAL_DB = ROOT / "data" / "memory.db"
REAL_EVIDENCE = ROOT / "data" / "evidence"
LOG_ROOT = ROOT / "data" / "acceptance-logs"
PASS_SENTENCE = "演示通过。配置、像素、状态机、触发、数据库和问答均符合说明书。"
SUITE = "v2.1"

# 语音验收会读取/引用、但不得改动的配置与词表文件。
VOICE_CONFIG_FILES = [
    ROOT / "config" / "voice.yaml",
    ROOT / "voice" / "prompts.yaml",
    ROOT / "config" / "vocab.yaml",
    ROOT / "config" / "hotwords.txt",
]

# run_h2 的当前基线（仅别名问法 20 条 + 未收录说法 20 条后统计的路径计数）。
RUN_H2_BASELINE = {"精确命中": 21, "向量召回": 24}

# 每条：序号、名称、用例构建（参数为日志目录）、超时秒、校验种类。
COMMANDS = [
    (1, "check_config", lambda d: [sys.executable, "config/check_config.py", "--phase", "1"],
     600, "exit"),
    (2, "run_demo", lambda d: [sys.executable, "demo/run_demo.py"], 600, "run_demo"),
    (3, "run_h2", lambda d: [sys.executable, "demo/run_h2.py"], 600, "run_h2"),
    (4, "harness", lambda d: [sys.executable, "demo/harness.py"], 900, "exit"),
    (5, "replay_demo", lambda d: [sys.executable, "demo/replay_demo.py", "--reset"],
     600, "exit"),
    (6, "py_compile", lambda d: [
        sys.executable, "-m", "py_compile",
        "memory/memory.py", "common/isolation.py", "common/accept_paths.py", "memory/positions.py",
        "config/pixel_budget.py", "state_machine/state_machine.py", "tracking/instances.py",
        "memory/evidence.py", "capture/streams.py", "qa/answer.py", "qa/dialog.py",
        "qa/ask.py", "qa/vocab_ops.py", "qa/vec_memory.py", "config/check_config.py",
        "demo/run_camera.py", "demo/run_demo.py", "demo/run_h2.py", "demo/harness.py",
        "demo/replay_demo.py", "demo/privacy_audit.py", "checks/accept_v2.py",
    ], 300, "exit"),
    (7, "memory_j", lambda d: [sys.executable, "checks/check_memory_j.py"],
     300, "exit"),
    (8, "proposer", lambda d: [sys.executable, "checks/check_proposer.py"],
     300, "exit"),
    (9, "voice_unittest", lambda d: [
        sys.executable, "-m", "unittest", "discover", "-s", "voice", "-p",
        "test_*.py",
    ], 300, "voice_unittest"),
    (10, "voice_preflight", lambda d: [
        sys.executable, "-m", "voice.acceptance", "preflight",
        "--config", "config/voice.yaml",
        "--output", str(Path(d) / "voice" / "preflight"),
    ], 300, "voice_preflight"),
    (11, "voice_fake", lambda d: [
        sys.executable, "-m", "voice.acceptance", "fake", "--json",
        "--output", str(Path(d) / "voice" / "fake"),
    ], 300, "voice_fake"),
    (12, "voice_session", lambda d: [
        sys.executable, "-m", "voice.acceptance", "session", "--json",
        "--output", str(Path(d) / "voice" / "session"),
    ], 300, "voice_session"),
    (13, "voice_fake_script", lambda d: [
        sys.executable, "voice/acceptance.py", "fake", "--json",
        "--output", str(Path(d) / "voice" / "fake-script"),
    ], 300, "voice_fake_script"),
]

NEGATIVE = [
    ("run_demo_refuses_real_db", [sys.executable, "demo/run_demo.py", "--db", str(REAL_DB)]),
    ("replay_refuses_real_evidence",
     [sys.executable, "demo/replay_demo.py", "--evidence", str(REAL_EVIDENCE)]),
    ("harness_refuses_real_db", [sys.executable, "demo/harness.py", "--db", str(REAL_DB)]),
    ("ask_refuses_real_db",
     [sys.executable, "qa/ask.py", "钥匙", "在哪", "--db", str(REAL_DB), "--acceptance"]),
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest() -> dict[str, dict[str, object]]:
    """真实库与证据目录的清单；路径相对仓库根，便于写进 summary。

    只收 data/memory.db 与 data/evidence/ 下的普通文件；-wal/-shm 是 SQLite
    临时边车文件，不计入（只读打开也可能刷新 -shm 的时间戳）。
    """
    entries: dict[str, dict[str, object]] = {}
    if REAL_DB.exists():
        entries[REAL_DB.relative_to(ROOT).as_posix()] = {
            "size": REAL_DB.stat().st_size,
            "mtime": REAL_DB.stat().st_mtime,
            "sha256": sha256(REAL_DB),
        }
    if REAL_EVIDENCE.exists():
        for path in sorted(REAL_EVIDENCE.rglob("*")):
            if path.is_file():
                entries[path.relative_to(ROOT).as_posix()] = {
                    "size": path.stat().st_size,
                    "mtime": path.stat().st_mtime,
                    "sha256": sha256(path),
                }
    return entries


def config_manifest() -> dict[str, dict[str, object]]:
    entries: dict[str, dict[str, object]] = {}
    for path in VOICE_CONFIG_FILES:
        if path.exists():
            entries[path.relative_to(ROOT).as_posix()] = {
                "size": path.stat().st_size,
                "mtime": path.stat().st_mtime,
                "sha256": sha256(path),
            }
    return entries


def run_one(log_dir: Path, index: int, name: str, argv: list[str],
            timeout: int) -> dict:
    started = time.time()
    timed_out = False
    try:
        result = subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
        stdout, stderr, code = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = f"超时：超过 {timeout}s"
        code = 124
    except OSError as exc:
        stdout, stderr, code = "", f"启动失败：{exc}", 127
    elapsed = round(time.time() - started, 2)
    log_path = log_dir / f"{index:02d}-{name}.log"
    log_path.write_text(
        f"$ {' '.join(argv)}\n\n[stdout]\n{stdout}\n[stderr]\n{stderr}\n"
        f"[exit] {code}\n[seconds] {elapsed}\n[timeout] {timeout}s"
        f"{'（超时）' if timed_out else ''}\n",
        encoding="utf-8",
    )
    return {
        "name": name,
        "command": " ".join(argv),
        "exit_code": code,
        "status": "passed" if code == 0 else "failed",
        "seconds": elapsed,
        "timeout_seconds": timeout,
        "timed_out": timed_out,
        "log": log_path.relative_to(ROOT).as_posix(),
        "stdout_tail": stdout.strip().splitlines()[-3:],
        "stderr_tail": stderr.strip().splitlines()[-3:],
    }


def run_negative(log_dir: Path, index: int, name: str, argv: list[str]) -> dict:
    started = time.time()
    result = subprocess.run(
        argv, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300,
    )
    elapsed = round(time.time() - started, 2)
    ok = result.returncode == 2 and "拒绝" in (result.stdout + result.stderr)
    log_path = log_dir / f"{index:02d}-{name}.log"
    log_path.write_text(
        f"$ {' '.join(argv)}\n\n[stdout]\n{result.stdout}\n[stderr]\n{result.stderr}\n"
        f"[exit] {result.returncode}\n[expected] 2 且输出含“拒绝”\n[seconds] {elapsed}\n",
        encoding="utf-8",
    )
    return {
        "name": name,
        "command": " ".join(argv),
        "exit_code": result.returncode,
        "expected_exit_code": 2,
        "status": "passed" if ok else "failed",
        "seconds": elapsed,
        "log": log_path.relative_to(ROOT).as_posix(),
    }


def _voice_summary(run_dir: Path) -> tuple[dict | None, Path]:
    path = run_dir / "summary.json"
    if not path.exists():
        return None, path
    try:
        return json.loads(path.read_text(encoding="utf-8")), path
    except (OSError, json.JSONDecodeError):
        return None, path


def check_voice(row: dict, run_dir: Path, *,
                expected_counts: dict[str, int],
                allowed_verdicts: tuple[str, ...] = ("pass", "pass_with_pending"),
                require_pending_p13: bool = False) -> dict:
    """把一个语音命令的结果接进总判定；返回写进 summary 的 voice 片段。"""
    payload, path = _voice_summary(run_dir)
    info: dict = {
        "name": row["name"],
        "command": row["command"],
        "exit_code": row["exit_code"],
        "seconds": row["seconds"],
        "log": row["log"],
        "summary": path.relative_to(ROOT).as_posix(),
        "summary_found": payload is not None,
    }
    row["voice_summary"] = info["summary"]
    problems: list[str] = []
    if row["exit_code"] != 0:
        problems.append(f"退出码 {row['exit_code']}，期望 0")
    if payload is None:
        problems.append("缺少 voice summary.json")
    else:
        verdict = payload.get("verdict")
        counts = payload.get("case_counts") or {}
        pending = payload.get("pending") or []
        info.update({
            "verdict": verdict,
            "case_counts": counts,
            "pending": [item.get("id") for item in pending],
            "real_data_unchanged": payload.get("real_data_unchanged"),
            "real_db_sha_before": payload.get("real_db_sha_before"),
            "real_db_sha_after": payload.get("real_db_sha_after"),
            "db": (payload.get("extra") or {}).get("db"),
            "evidence": (payload.get("extra") or {}).get("evidence"),
        })
        if verdict not in allowed_verdicts:
            problems.append(f"verdict={verdict}，期望 {allowed_verdicts}")
        if payload.get("real_data_unchanged") is not True:
            problems.append("voice summary 报真实库/证据指纹变化")
        if payload.get("real_db_sha_before") != payload.get("real_db_sha_after"):
            problems.append("voice summary 的真实库 sha 前后不一致")
        if int(counts.get("fail", 0) or 0) > 0:
            problems.append(f"voice 用例有失败：{counts}")
        for key, value in expected_counts.items():
            if int(counts.get(key, 0) or 0) != value:
                problems.append(f"用例计数 {key}={counts.get(key)}，期望 {value}")
        if require_pending_p13 and "P13" not in info["pending"]:
            problems.append("preflight 未把 Q-I-02/USB 按钮记为 pending P13")
    info["problems"] = problems
    if problems:
        row["status"] = "failed"
        row["note"] = "；".join(problems)
    return info


def check_voice_unittest(row: dict, log_dir: Path) -> dict:
    text = (ROOT / row["log"]).read_text(encoding="utf-8")
    match = re.search(r"Ran (\d+) tests?", text)
    ran = int(match.group(1)) if match else None
    ok = row["exit_code"] == 0 and ran == 38 and re.search(r"^OK\b", text, re.M)
    info = {
        "name": row["name"],
        "exit_code": row["exit_code"],
        "seconds": row["seconds"],
        "tests_run": ran,
        "expected_tests": 38,
        "log": row["log"],
    }
    if not ok:
        row["status"] = "failed"
        row["note"] = f"单测 ran={ran}，期望 38 且 OK"
    return info


def main() -> int:
    started_at = datetime.now()
    stamp = started_at.strftime("%Y%m%d-%H%M%S")
    log_dir = LOG_ROOT / f"{SUITE}-{stamp}"
    log_dir.mkdir(parents=True, exist_ok=False)
    print(f"验收日志：{log_dir}")
    print(f"Python：{sys.version.split()[0]}  {sys.executable}")
    print(f"套件：{SUITE}（保留既有 v2-*/summary.json 不动）")

    before = manifest()
    config_before = config_manifest()
    print(f"真实库/证据清单：{len(before)} 个文件（验收前）")

    commands: list[dict] = []
    negatives: list[dict] = []
    run_h2_summary: dict | None = None
    voice: dict = {
        "unittest": None,
        "preflight": None,
        "fake": None,
        "session": None,
        "script_entry": None,
        "human": "not_run",
        "tv": "not_run",
        "compare": "not_executed",
    }

    for index, name, build_argv, timeout, kind in COMMANDS:
        argv = build_argv(log_dir)
        print(f"[{index}] {name} …", flush=True)
        row = run_one(log_dir, index, name, argv, timeout)
        commands.append(row)
        print(f"    exit {row['exit_code']}  {row['seconds']}s  {row['log']}")
        if kind == "run_demo" and row["exit_code"] == 0:
            log_text = (ROOT / row["log"]).read_text(encoding="utf-8")
            if PASS_SENTENCE not in log_text:
                row["status"] = "failed"
                row["note"] = "run_demo 输出缺完整通过句"
                print("    缺少完整通过句")
        if kind == "run_h2" and row["exit_code"] == 0:
            log_text = (ROOT / row["log"]).read_text(encoding="utf-8")
            match = re.search(
                r"'精确命中':\s*(\d+),\s*'向量召回':\s*(\d+)", log_text
            )
            counts = (
                {"精确命中": int(match.group(1)), "向量召回": int(match.group(2))}
                if match else None
            )
            run_h2_summary = {
                "baseline": RUN_H2_BASELINE,
                "counts": counts,
                "pass_sentence": "向量召回通过" in log_text,
            }
            if counts is None or counts != RUN_H2_BASELINE:
                row["status"] = "failed"
                row["note"] = f"run_h2 路径计数偏离基线：{counts}"
                print(f"    run_h2 路径计数 {counts} 与基线 {RUN_H2_BASELINE} 不符")
            if "向量召回通过" not in log_text:
                row["status"] = "failed"
                row["note"] = "run_h2 输出缺通过句"
                print("    run_h2 缺少通过句")
        if kind == "voice_unittest":
            voice["unittest"] = check_voice_unittest(row, log_dir)
        if kind == "voice_preflight":
            voice["preflight"] = check_voice(
                row, log_dir / "voice" / "preflight",
                expected_counts={"pass": 14, "pending": 1},
                require_pending_p13=True,
            )
        if kind == "voice_fake":
            voice["fake"] = check_voice(
                row, log_dir / "voice" / "fake",
                expected_counts={"pass": 20},
            )
        if kind == "voice_session":
            voice["session"] = check_voice(
                row, log_dir / "voice" / "session",
                expected_counts={"pass": 14},
            )
        if kind == "voice_fake_script":
            voice["script_entry"] = check_voice(
                row, log_dir / "voice" / "fake-script",
                expected_counts={"pass": 20},
            )
        if row["status"] != "passed":
            print(f"    失败：{row.get('note', '')}")
        else:
            extra = row.get("voice_summary")
            if extra:
                print(f"    voice summary：{extra}")

    for index, (name, argv) in enumerate(NEGATIVE, start=len(COMMANDS) + 1):
        print(f"[{index}] 隔离反向检查 {name} …", flush=True)
        row = run_negative(log_dir, index, name, argv)
        negatives.append(row)
        print(f"    exit {row['exit_code']}（应为 2）  {row['log']}")

    after = manifest()
    config_after = config_manifest()
    changed = sorted(
        key for key in set(before) | set(after)
        if before.get(key) != after.get(key)
    )
    config_changed = sorted(
        key for key in set(config_before) | set(config_after)
        if config_before.get(key) != config_after.get(key)
    )
    if changed:
        print(f"真实库/证据发生变化：{changed}")
    else:
        print(f"真实库/证据清单前后一致：{len(after)} 个文件未被触碰")
    if config_changed:
        print(f"语音相关配置发生变化：{config_changed}")
    else:
        print("语音相关配置/词表哈希前后一致")

    failed = [row for row in commands + negatives if row["status"] != "passed"]
    passed = not failed and not changed and not config_changed
    real_db_sha_before = (before.get("data/memory.db") or {}).get("sha256")
    real_db_sha_after = (after.get("data/memory.db") or {}).get("sha256")

    summary = {
        "suite": SUITE,
        "verdict": "pass" if passed else "fail",
        "pass": passed,
        "started_at": started_at.strftime("%Y-%m-%dT%H:%M:%S"),
        "finished_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable,
        "cwd": str(ROOT),
        "commands": commands,
        "voice": voice,
        "isolation_checks": negatives,
        "run_h2": run_h2_summary,
        "real_db_sha_before": real_db_sha_before,
        "real_db_sha_after": real_db_sha_after,
        "real_evidence_before": {
            key: value for key, value in before.items()
            if key.startswith("data/evidence/")
        },
        "real_evidence_after": {
            key: value for key, value in after.items()
            if key.startswith("data/evidence/")
        },
        "real_files": {
            "before": before,
            "after": after,
            "changed": changed,
            "unchanged": not changed,
        },
        "voice_config": {
            "before": config_before,
            "after": config_after,
            "changed": config_changed,
            "unchanged": not config_changed,
        },
        "not_run": [
            {"item": "human", "status": "not_run", "exit_code": 3,
             "reason": "没有节点 H 书面 20 条通过报告，也没有接真人；不得写成通过。"},
            {"item": "tv", "status": "not_run", "exit_code": 3,
             "reason": "没有电视混响测试；不得写成通过。"},
            {"item": "compare", "status": "not_executed",
             "reason": "Q-I-03 两识别器对照未裁定；本轮未执行 compare --execute。"},
            {"item": "A3-A5", "status": "not_run",
             "reason": "夜间、24 小时连续、硬件按钮本轮未执行，不得写成通过。"},
        ],
        "notes": [
            "run_demo/harness/replay 只在 data/acceptance/ 下新建目录。",
            "真实文件清单只含 data/memory.db 与 data/evidence/；-wal/-shm 是 SQLite 临时边车文件，不计入。",
            "check_config --phase 2 不在本验收内：缺实拍 measured_px_far 时它应失败。",
            "语音 preflight 的 P12 是开发键盘、P13（USB/脚踏，Q-I-02）pending；不能写成老人按钮或真机已通过。",
            "fake/session 是仿真：假识别/真 ask_once（隔离库）/假朗读；不是真人验收，也不是出声时限验收。",
            "human/tv/compare 本轮未执行，见 not_run；12:12 删除、Q10、Q-DEL-1 仍未实现。",
            "A3–A5（夜间、24 小时连续、硬件）本轮未执行，不得写成通过。",
            "回放、线束与语音 fake/session 使用固定历史场景、合成前景或假设备，不是真机结果。",
            "旧的 data/acceptance-logs/v2-*/summary.json 保留未动；本文件写 v2.1-* 新目录。",
        ],
    }
    summary_path = log_dir / "summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"summary.json：{summary_path}")

    if failed:
        print("\n验收失败：")
        for row in failed:
            print(f"  - {row['name']} exit {row['exit_code']}"
                  f"{'：' + row.get('note', '') if row.get('note') else ''}"
                  f"（{row['log']}）")
        return 1
    if changed:
        print("\n验收失败：真实库或真实证据目录被改动。")
        return 1
    if config_changed:
        print("\n验收失败：语音相关配置或词表被改动。")
        return 1
    print("\n总验收通过（v2.1）：check_config phase1、run_demo、run_h2、harness、"
          "replay、py_compile、memory_j、proposer、语音单测 38、preflight、"
          "fake 20/20、session 14/14、脚本入口 fake 20/20 全部退出 0；"
          "4 条隔离反向检查退出 2；真实库与真实证据目录未被触碰。")
    print("未执行：human、tv（not_run，exit 3）、compare --execute（Q-I-03 未裁定）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())