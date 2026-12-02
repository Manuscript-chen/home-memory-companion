"""节点 I（语音入口）独立验收器。

本文件只做“验收”：预检查、假设备自测、隔离库多轮会话、两识别器对照，
以及真人/电视套件的未执行登记。它不改 voice 业务代码，也不碰真实
`data/memory.db` / `data/evidence`；每次运行前后都对真实数据做指纹。

两种跑法：
    python -m voice.acceptance preflight
    python voice/acceptance.py preflight

子命令：
    preflight   本机能否开跑（模型、词表、热词、设备、tkinter、开发键盘）
    fake        假设备 + 真 ask_once（隔离库）+ 假朗读，跑节点 I 自动反例
    session     隔离库多轮：代词继承、取消/再按、口述复述、学叫法、unseparated
    compare     两种识别器同一批文本对照；默认不执行，Q-I-03 未裁定
    human       真人安静 20 轮：本轮没有节点 H 书面报告/真人，exit 3
    tv          电视混响：本轮未接真机，exit 3
    loopback    合成回环（melo→sherpa→ask_once），仍是仿真
    all         依次跑 preflight / fake / session

证据默认写到 `data/acceptance-logs/voice-<suite>-<stamp>/`：
summary.json（结构化）+ console.txt（命令输出）。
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
import copy
import hashlib
import json
import os
import platform
import shutil
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

if __package__ in (None, ""):  # 支持 python voice/acceptance.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice import config as vconfig
from voice import hotwords as hotwords_module
from voice import voice_gate
from voice import voice_session

ROOT = _REPO_ROOT
CASES_PATH = Path(__file__).resolve().parent / "acceptance_cases.json"
LOG_ROOT = ROOT / "data" / "acceptance-logs"
SCHEMA = "node-i-acceptance/1"
SIMULATION_NOTE = "仿真：假识别/真 ask_once（隔离库）/假朗读；不是老人验收，也不是出声时限验收。"

ALL_CASES = [
    {"id": "A01", "desc": "preflight 退出 0"},
    {"id": "A02", "desc": "fake 退出 0"},
    {"id": "A03", "desc": "session 退出 0"},
]


# ---------------------------------------------------------------- 基础工具
def write_json(payload, path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _under(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def load_cases() -> dict:
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


def cases_for(suite: str):
    return list((load_cases().get("suites") or {}).get(suite) or [])


def _sherpa_version() -> str:
    try:
        import sherpa_onnx

        return str(getattr(sherpa_onnx, "__version__", "版本未知"))
    except Exception as exc:  # pragma: no cover - 本机应已安装
        return f"未安装（{type(exc).__name__}: {exc}）"


class CaseBook:
    """一条用例只记一次；没跑到的是 skip，不冒充通过。"""

    def __init__(self, suite: str, cases):
        self.suite = suite
        self.order = []
        self.rows = {}
        for item in cases:
            cid = str(item.get("id") or f"case-{len(self.order)+1}")
            self.order.append(cid)
            self.rows[cid] = {
                "id": cid,
                "desc": str(item.get("desc") or ""),
                "status": "skip",
                "detail": "",
                "ref": item.get("ref") or "",
            }

    def record(self, cid: str, status: str, detail=""):
        if cid not in self.rows:
            self.order.append(cid)
            self.rows[cid] = {"id": cid, "desc": "", "status": "skip", "detail": "", "ref": ""}
        self.rows[cid]["status"] = status
        self.rows[cid]["detail"] = str(detail)

    def check(self, cid: str, ok: bool, detail=""):
        self.record(cid, "pass" if ok else "fail", detail)

    def pending(self, cid: str, detail=""):
        self.record(cid, "pending", detail)

    def not_run(self, cid: str, detail=""):
        self.record(cid, "not_run", detail)

    def rows_list(self):
        return [self.rows[cid] for cid in self.order]

    def counts(self) -> dict:
        out = {}
        for row in self.rows.values():
            out[row["status"]] = out.get(row["status"], 0) + 1
        return out

    def failures(self):
        return [row for row in self.rows.values() if row["status"] == "fail"]

    def pending_rows(self):
        return [row for row in self.rows.values() if row["status"] == "pending"]

    def not_run_rows(self):
        return [row for row in self.rows.values() if row["status"] == "not_run"]


@dataclass
class RunContext:
    suite: str
    run_dir: Path
    book: CaseBook
    before: dict
    notes: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    commands: list = field(default_factory=list)

    def check(self, cid, ok, detail=""):
        self.book.check(cid, ok, detail)

    def pending(self, cid, detail=""):
        self.book.pending(cid, detail)

    def not_run(self, cid, detail=""):
        self.book.not_run(cid, detail)


class Tee:
    def __init__(self, *streams):
        self.streams = [stream for stream in streams if stream is not None]

    def write(self, text):
        for stream in self.streams:
            try:
                stream.write(text)
                stream.flush()
            except Exception:
                pass
        return len(text)

    def flush(self):
        for stream in self.streams:
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return "utf-8"


# ---------------------------------------------------------------- 真实数据指纹
def _data_dir() -> Path:
    import isolation

    return Path(isolation.REAL_DB).parent


def db_fingerprint() -> dict:
    import isolation

    base = Path(isolation.REAL_DB).parent
    out = {}
    for name in ("memory.db", "memory.db-wal", "memory.db-shm"):
        path = base / name
        if not path.exists():
            out[name] = {"missing": True}
            continue
        stat = path.stat()
        out[name] = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "sha256": sha256_file(path),
        }
    return out


def evidence_fingerprint() -> dict:
    import isolation

    root = Path(isolation.REAL_EVIDENCE)
    if not root.exists():
        return {"missing": True, "count": 0, "files": []}
    rows = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        stat = path.stat()
        rows.append(
            {
                "path": str(path.relative_to(root)).replace("\\", "/"),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": sha256_file(path),
            }
        )
    return {"missing": False, "count": len(rows), "files": rows}


def fingerprints() -> dict:
    return {"db": db_fingerprint(), "evidence": evidence_fingerprint()}


def _primary_sha(db_fp: dict) -> str:
    row = (db_fp or {}).get("memory.db") or {}
    return str(row.get("sha256") or ("missing" if row.get("missing") else "unknown"))


# ---------------------------------------------------------------- 运行目录
def resolve_run_dir(value, suite: str) -> Path:
    import isolation

    if value:
        path = Path(value)
        if path.suffix.lower() == ".json":
            path = path.parent
        if not (_under(path, LOG_ROOT) or _under(path, Path(isolation.ACCEPTANCE_ROOT))):
            raise ValueError(
                f"--output 只能指向 {LOG_ROOT} 或 {isolation.ACCEPTANCE_ROOT} 下（收到 {path}）"
            )
        path.mkdir(parents=True, exist_ok=True)
        return path.resolve()

    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = LOG_ROOT / f"voice-{suite}-{stamp}"
    index = 2
    while path.exists():
        path = LOG_ROOT / f"voice-{suite}-{stamp}-{index:02d}"
        index += 1
    path.mkdir(parents=True, exist_ok=False)
    return path


# ---------------------------------------------------------------- 执行与汇总
def _command_line(cmd: str, args) -> str:
    parts = [sys.executable or "python", "-m", "voice.acceptance", cmd]
    if getattr(args, "config", None):
        parts += ["--config", str(args.config)]
    if getattr(args, "tag", None):
        parts += ["--tag", str(args.tag)]
    if getattr(args, "execute", False):
        parts.append("--execute")
    if getattr(args, "limit", None):
        parts += ["--limit", str(args.limit)]
    return " ".join(parts)


def _finish(ctx: RunContext, code: int, after: dict) -> dict:
    rows = ctx.book.rows_list()
    counts = ctx.book.counts()
    failures = ctx.book.failures()

    if code == 3:
        verdict = "not_run"
    elif failures or code != 0:
        verdict = "fail"
    elif ctx.book.pending_rows():
        verdict = "pass_with_pending"
    else:
        verdict = "pass"

    payload = {
        "schema": SCHEMA,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "python": sys.version.split()[0],
        "sherpa": _sherpa_version(),
        "suite": ctx.suite,
        "simulation": ctx.suite in ("fake", "session", "loopback"),
        "command": _command_line(ctx.suite, argparse.Namespace()),
        "commands": ctx.commands,
        "cases": rows,
        "case_counts": counts,
        "pending": [
            {"id": row["id"], "desc": row["desc"], "detail": row["detail"]}
            for row in ctx.book.pending_rows()
        ],
        "real_db_sha_before": _primary_sha(ctx.before.get("db") or {}),
        "real_db_sha_after": _primary_sha(after.get("db") or {}),
        "real_db_before": ctx.before.get("db") or {},
        "real_db_after": after.get("db") or {},
        "real_evidence_before": ctx.before.get("evidence") or {},
        "real_evidence_after": after.get("evidence") or {},
        "verdict": verdict,
        "exit_code": int(code),
        "notes": ctx.notes,
        "extra": ctx.extra,
    }

    unchanged = (
        payload["real_db_before"] == payload["real_db_after"]
        and payload["real_evidence_before"] == payload["real_evidence_after"]
    )
    payload["real_data_unchanged"] = bool(unchanged)
    if not unchanged:
        payload["notes"].append("真实库或证据指纹发生变化，这台机器上可能有人同时用了真实入口。")

    write_json(payload, ctx.run_dir / "summary.json")
    return payload


def execute_command(cmd: str, args, run_dir: Path, *, echo: bool = True):
    before = fingerprints()
    book = CaseBook(cmd, ALL_CASES if cmd == "all" else cases_for(cmd))
    ctx = RunContext(cmd, run_dir, book, before)
    run_dir.mkdir(parents=True, exist_ok=True)
    console_path = run_dir / "console.txt"

    real_out, real_err = sys.stdout, sys.stderr
    started = time.monotonic()
    with console_path.open("w", encoding="utf-8") as handle:
        out = Tee(handle, real_out if echo else None)
        err = Tee(handle, real_err)
        from contextlib import redirect_stderr, redirect_stdout

        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = int(DISPATCH[cmd](args, ctx))
            except SystemExit as exc:
                code = int(exc.code or 0)
            except Exception:
                traceback.print_exc()
                ctx.notes.append("运行异常，详见 console.txt")
                code = 1
    elapsed = round(time.monotonic() - started, 3)
    ctx.commands.append({"cmd": _command_line(cmd, args), "exit": int(code), "sec": elapsed})
    after = fingerprints()
    return int(code), _finish(ctx, int(code), after)


# ---------------------------------------------------------------- 会话辅助
class FakeAsr:
    def __init__(self, texts):
        self.texts = list(texts)
        self.calls = 0
        self.seconds = []

    def transcribe(self, samples, sample_rate=None):
        self.calls += 1
        self.seconds.append(len(samples) / float(sample_rate or 16000))
        return self.texts.pop(0) if self.texts else ""


class FakeSpeaker:
    def __init__(self, ok=True, hook=None):
        self.said = []
        self.stopped = 0
        self.ok = ok
        self.hook = hook
        self.last_start_time = None

    def say(self, text):
        self.said.append(text)
        if self.hook is not None:
            self.hook(self)
        self.last_start_time = time.monotonic()
        return self.ok

    def stop(self):
        self.stopped += 1


def speech_block(session, seconds=0.6, amplitude=0.05):
    import numpy as np

    return np.full(int(session.gate.sample_rate * seconds), amplitude, dtype=np.float32)


def make_session(conn=None, *, texts, prompts, allow=False, speaker=None, responder=None, vocab=None,
                 last_object_id=None):
    from voice import voice as voice_entry

    gate = voice_gate.PushToTalk(sample_rate=16000, min_speech_s=0.30)
    asr = FakeAsr(texts)
    if responder is None:
        if conn is not None:
            responder = voice_entry.make_responder(conn, vocab or hotwords_module.load_vocab())
        else:
            responder = lambda text, last: ("我在测试里没有接库。", last, "")  # noqa: E731
    speaker = speaker if speaker is not None else FakeSpeaker()
    session = voice_session.VoiceSession(
        gate=gate,
        transcriber=asr,
        responder=responder,
        speaker=speaker,
        prompts=prompts,
        allow_unapproved_prompts=allow,
        last_object_id=last_object_id,
    )
    return session, asr, speaker


def run_round(session, seconds=0.6):
    session.on_press("fake")
    session.push_audio(speech_block(session, seconds))
    return session.on_release("fake")


def _count(conn, sql, params=()):
    return conn.execute(sql, params).fetchone()[0]


def _aliases_of(vocab: dict, object_id: str):
    for item in vocab.get("objects") or []:
        if isinstance(item, dict) and item.get("id") == object_id:
            return list(item.get("aliases") or [])
    return []


def _write_counts(counts: dict) -> dict:
    """只比较会落库的计数：确认单可以多，事件/述列/向量不能因未确认而变。"""

    return {
        key: counts.get(key)
        for key in ("events", "speech_events", "speech_states", "recall_vectors")
    }


def db_counts(conn) -> dict:
    return {
        "events": _count(conn, "SELECT COUNT(*) FROM events"),
        "speech_events": _count(conn, "SELECT COUNT(*) FROM events WHERE source='user_speech'"),
        "speech_states": _count(
            conn,
            "SELECT COUNT(*) FROM object_states WHERE COALESCE(action_speech,'')<>'' OR COALESCE(utterance,'')<>''",
        ),
        "speech_confirms": _count(conn, "SELECT COUNT(*) FROM speech_confirms"),
        "alias_changes": _count(conn, "SELECT COUNT(*) FROM alias_changes"),
        "recall_vectors": _count(conn, "SELECT COUNT(*) FROM recall_vectors"),
    }


# ---------------------------------------------------------------- preflight
def _model_rows(files: dict):
    rows = []
    for key, path in (files or {}).items():
        if key == "dir":
            continue
        path = Path(path)
        rows.append(
            {
                "key": key,
                "path": str(path),
                "exists": path.exists(),
                "bytes": path.stat().st_size if path.exists() else 0,
                "sha256": sha256_file(path) if path.exists() else "",
            }
        )
    return rows


def cmd_preflight(args, ctx: RunContext):
    from voice import audio_io
    from voice import asr as asr_module
    from voice import tts as tts_module

    config = vconfig.load_config(args.config)
    prompts = vconfig.load_prompts(config)
    cases = {row["id"] for row in ctx.book.rows_list()}

    # P01 sherpa-onnx 版本
    version = _sherpa_version()
    ctx.check("P01", version.strip() == "2.0.1", f"sherpa-onnx={version}")

    # P02/P03 识别模型
    try:
        transcriber = asr_module.Transcriber(config)
        rows = _model_rows(transcriber.model_files())
        ok = bool(rows) and all(row["exists"] and row["bytes"] > 1024 for row in rows)
        ctx.check("P02", ok, f"引擎={transcriber.engine}；" + "；".join(
            f"{row['key']}={row['bytes']}B" for row in rows))
        ctx.extra["asr_files"] = rows
    except Exception as exc:
        ctx.check("P02", False, f"{type(exc).__name__}: {exc}")

    try:
        cfg_trans = copy.deepcopy(config)
        cfg_trans.setdefault("asr", {})["engine"] = "transducer"
        trans = asr_module.Transcriber(cfg_trans)
        rows = _model_rows(trans.model_files())
        ok = bool(rows) and all(row["exists"] and row["bytes"] > 1024 for row in rows)
        ctx.check("P03", ok, f"引擎=transducer；" + "；".join(
            f"{row['key']}={row['bytes']}B" for row in rows))
        ctx.extra["transducer_files"] = rows
    except Exception as exc:
        ctx.check("P03", False, f"{type(exc).__name__}: {exc}")

    # P04 合成模型
    try:
        synthesizer = tts_module.Synthesizer(config)
        files = synthesizer.model_files()
        directory = Path(files["dir"])
        onnx = sorted(directory.glob("*.onnx")) if directory.exists() else []
        big = [path for path in onnx if path.stat().st_size > 1024]
        words = [Path(files[key]) for key in ("lexicon", "tokens") if files.get(key)]
        ok = bool(big) and all(path.exists() for path in words)
        ctx.check(
            "P04",
            ok,
            f"onnx={[(p.name, p.stat().st_size) for p in big]}；词表={[p.name for p in words if p.exists()]}",
        )
        ctx.extra["tts_files"] = [
            {"path": str(p), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
            for p in big + [p for p in words if p.exists()]
        ]
    except Exception as exc:
        ctx.check("P04", False, f"{type(exc).__name__}: {exc}")

    # P05 热词文件与已确认叫法一致
    try:
        vocab = hotwords_module.load_vocab()
        asr_cfg = config.get("asr") or {}
        exclude = tuple(asr_cfg.get("hotwords_exclude") or ())
        expected = hotwords_module.alias_lines(vocab, exclude=exclude)
        hotwords_path = vconfig.path_of(asr_cfg.get("hotwords_file") or "config/hotwords.txt", base=ROOT)
        actual = []
        if Path(hotwords_path).exists():
            actual = [line.strip() for line in Path(hotwords_path).read_text(encoding="utf-8").splitlines()
                      if line.strip()]
        leaked = sorted(set(exclude) & set(actual))
        ok = bool(expected) and actual == expected and not leaked
        ctx.check(
            "P05",
            ok,
            f"{hotwords_path} 共 {len(actual)} 行；期望 {len(expected)} 行"
            + (f"；不一致={sorted(set(expected) ^ set(actual))[:6]}" if actual != expected else "")
            + (f"；未确认叫法漏进={leaked}" if leaked else ""),
        )
    except Exception as exc:
        ctx.check("P05", False, f"{type(exc).__name__}: {exc}")

    # P06 提示句都标了未批准
    try:
        report = vconfig.unapproved_report(prompts)
        ok = bool(prompts) and len(report) == len(prompts) and all(
            (pending or "").strip() for _, pending, _ in report)
        ctx.check("P06", ok, "；".join(f"{key}={pending}" for key, pending, _ in report) or "没有提示句")
    except Exception as exc:
        ctx.check("P06", False, f"{type(exc).__name__}: {exc}")

    # P07/P08 设备
    devices = audio_io.list_devices()
    ctx.check(
        "P07",
        bool(devices.get("input")),
        devices.get("error") or f"输入 {len(devices.get('input') or [])} 个",
    )
    ctx.check(
        "P08",
        bool(devices.get("output")),
        devices.get("error") or f"输出 {len(devices.get('output') or [])} 个",
    )
    ctx.extra["devices"] = {
        "inputs": len(devices.get("input") or []),
        "outputs": len(devices.get("output") or []),
        "error": devices.get("error"),
    }

    # P09 识别模型真的加载（热词文件重定向到本轮目录，避免写真实 config/hotwords.txt）
    try:
        cfg_load = copy.deepcopy(config)
        cfg_load.setdefault("asr", {})["hotwords_file"] = str(ctx.run_dir / "preflight-hotwords.txt")
        loader = asr_module.Transcriber(cfg_load)
        loader.ensure_ready()
        ctx.check(
            "P09",
            True,
            f"引擎={loader.engine}；模型目录={loader.model_dir()}；热词副本={cfg_load['asr']['hotwords_file']}",
        )
    except Exception as exc:
        ctx.check("P09", False, f"{type(exc).__name__}: {exc}")

    # P10 合成模型真的加载
    try:
        synthesizer.ensure_ready()
        ctx.check("P10", True, f"{synthesizer.model_files()['dir']}")
    except Exception as exc:
        ctx.check("P10", False, f"{type(exc).__name__}: {exc}")

    # P11/P12 tkinter 与开发键盘
    keyboard_events = []
    try:
        import tkinter as tk

        ctx.check("P11", True, f"tkinter={tk.TkVersion}")
        root = tk.Tk()
        root.withdraw()
        try:
            from voice.input_adapter import KeyboardAdapter

            adapter = KeyboardAdapter(root, on_event=keyboard_events.append, key="space", source="keyboard-dev")
            adapter.bind()
            root.update()
            root.event_generate("<KeyPress-space>", when="now")
            root.update()
            root.event_generate("<KeyRelease-space>", when="now")
            root.update()
            kinds = [(event.kind, event.key) for event in keyboard_events]
            ok = ("press", "space") in kinds and ("release", "space") in kinds
            ctx.check("P12", ok, f"收到事件={kinds}；适配器统计={adapter.stats()}")
        finally:
            root.destroy()
    except Exception as exc:
        if "P11" not in {row["id"] for row in ctx.book.rows_list() if row["status"] != "skip"}:
            ctx.check("P11", False, f"{type(exc).__name__}: {exc}")
        ctx.check("P12", False, f"{type(exc).__name__}: {exc}")

    # P13 老人按钮：未接，pending，不算失败
    ctx.pending(
        "P13",
        "Q-I-02 未裁定：本轮没有接 USB/脚踏等老人日常按钮；开发键盘见 P12（pass），"
        "不能写成老人按钮已通过。",
    )

    # P14 CPU/线程
    asr_cfg = config.get("asr") or {}
    ctx.check(
        "P14",
        True,
        f"处理器={platform.processor() or platform.machine() or '未知'}；"
        f"threads={asr_cfg.get('threads')}；quant={asr_cfg.get('quant')}；"
        f"平台={platform.platform()}",
    )
    ctx.extra["cpu"] = {
        "processor": platform.processor(),
        "machine": platform.machine(),
        "platform": platform.platform(),
        "threads": asr_cfg.get("threads"),
        "quant": asr_cfg.get("quant"),
    }

    # P15 配置/词表/热词哈希
    try:
        files = {
            "config/voice.yaml": ROOT / "config" / "voice.yaml",
            "voice/prompts.yaml": ROOT / "voice" / "prompts.yaml",
            "config/vocab.yaml": ROOT / "config" / "vocab.yaml",
            "config/hotwords.txt": vconfig.path_of(
                (config.get("asr") or {}).get("hotwords_file") or "config/hotwords.txt", base=ROOT),
        }
        rows = {
            name: ({"bytes": path.stat().st_size, "sha256": sha256_file(path)} if path.exists()
                   else {"missing": True})
            for name, path in files.items()
        }
        ok = all("sha256" in row for row in rows.values())
        ctx.check("P15", ok, "；".join(f"{name}={row.get('sha256', 'missing')[:16]}…" for name, row in rows.items()))
        ctx.extra["file_hashes"] = rows
    except Exception as exc:
        ctx.check("P15", False, f"{type(exc).__name__}: {exc}")

    for row in ctx.book.rows_list():
        if row["id"] in cases:
            print(f"{row['id']} {row['status']} {row['detail']}")

    blocking = ctx.book.failures()
    print(f"预检查：{len(blocking)} 项失败；pending={len(ctx.book.pending_rows())}")
    return 1 if blocking else 0


# ---------------------------------------------------------------- fake
def cmd_fake(args, ctx: RunContext):
    import isolation
    import memory
    from voice import voice as voice_entry

    db_path, evidence_dir = isolation.prepare_run(args.tag or "voice-fake")
    isolation.assert_isolated(db_path)
    conn = memory.connect(db_path)
    voice_entry.seed_demo_events(conn, ts="2026-11-29T09:00:00")
    prompts = vconfig.load_prompts()
    ctx.extra["db"] = str(db_path)
    ctx.extra["evidence"] = str(evidence_dir)

    counts_start = db_counts(conn)
    real_responder = voice_entry.make_responder(conn, hotwords_module.load_vocab())

    # F01 窗口外声音
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts)
    for _ in range(3):
        session.push_audio(speech_block(session, 0.2))
    ctx.check(
        "F01",
        asr.calls == 0 and session.stats["submitted"] == 0 and session.stats["outside_blocks"] == 3,
        f"识别调用={asr.calls} 丢掉块数={session.stats['outside_blocks']}",
    )

    # F02 一按一松只提交一次
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts)
    trace = run_round(session, 0.5)
    ctx.check(
        "F02",
        asr.calls == 1 and session.stats["submitted"] == 1 and trace.result == "ok" and len(speaker.said) == 1,
        f"识别调用={asr.calls} 提交={session.stats['submitted']} 结果={trace.result} 念出={speaker.said}",
    )

    # F03 重复按下
    session, asr, speaker = make_session(conn, texts=["药盒在哪"], prompts=prompts)
    session.on_press("fake")
    session.push_audio(speech_block(session, 0.3))
    again = session.gate.press(session.request_id)
    session.push_audio(speech_block(session, 0.3))
    trace = session.on_release("fake")
    ctx.check(
        "F03",
        again is False and trace.result == "ok" and bool(asr.seconds) and asr.seconds[0] > 0.5
        and session.gate.stats.repeat_presses == 1,
        f"重复按下返回={again} 送识别时长={asr.seconds} 结果={trace.result}",
    )

    # F04 没有按下的松开
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts)
    trace = session.on_release("fake")
    ctx.check(
        "F04",
        trace is None and asr.calls == 0 and speaker.said == [],
        f"松开返回={trace} 识别调用={asr.calls}",
    )

    # F05 取消
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts)
    session.on_press("fake")
    session.push_audio(speech_block(session, 0.4))
    session.on_cancel("fake")
    trace = session.on_release("fake")
    ctx.check(
        "F05",
        trace is None and asr.calls == 0 and speaker.said == [] and session.state == "cancelled",
        f"松开返回={trace} 识别调用={asr.calls} 状态={session.state}",
    )

    # F06 设备断开
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts)
    session.on_press("fake")
    session.push_audio(speech_block(session, 0.4))
    session.on_device_lost()
    trace = session.on_release("fake")
    ctx.check(
        "F06",
        trace is None and asr.calls == 0 and speaker.said == [],
        f"松开返回={trace} 识别调用={asr.calls}",
    )

    # F07 空识别
    session, asr, speaker = make_session(conn, texts=[""], prompts=prompts)
    trace = run_round(session, 0.5)
    ctx.check(
        "F07",
        trace.result == "empty_asr" and session.stats["submitted"] == 1 and speaker.said == []
        and trace.prompt_key == "not_heard" and trace.prompt_spoken is False,
        f"结果={trace.result} 候选句={trace.prompt_key} 已念={trace.prompt_spoken}",
    )

    # F08 回答逐字朗读
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts, responder=real_responder)
    trace = run_round(session, 0.5)
    ctx.check(
        "F08",
        bool(speaker.said) and speaker.said[0] == trace.reply and "玄关柜" in trace.reply,
        f"回答原文={trace.reply!r} 念出={speaker.said!r}",
    )

    # F09 路径整段不念
    session, asr, speaker = make_session(
        conn,
        texts=["钥匙在哪"],
        prompts=prompts,
        responder=lambda text, last: (r"看 data\evidence\keys.jpg", "keys", r"data\evidence\keys.jpg"),
    )
    trace = run_round(session, 0.5)
    ctx.check(
        "F09",
        trace.result.startswith("speech_skipped") and speaker.said == [],
        f"结果={trace.result} 念出={speaker.said}",
    )

    # F10 去掉内部取值后朗读剩下的中文，不另写一句
    session, asr, speaker = make_session(
        conn,
        texts=["钥匙在哪"],
        prompts=prompts,
        responder=lambda text, last: ("状态 unseparated，instance_id=2", "keys", ""),
    )
    trace = run_round(session, 0.5)
    spoken = speaker.said[0] if speaker.said else ""
    ctx.check(
        "F10",
        spoken == "状态"
        and "unseparated" not in spoken
        and "instance" not in spoken.lower()
        and "尚未分开" not in spoken,
        f"念出={spoken!r}",
    )

    # F11 问答异常不读成没有记录
    def boom(text, last):
        raise RuntimeError("记忆库打不开（模拟）")

    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts, responder=boom)
    trace = run_round(session, 0.5)
    ctx.check(
        "F11",
        trace.result == "ask_error" and trace.prompt_key == "service_error"
        and speaker.said == [] and "的记录" not in (trace.prompt_text or ""),
        f"结果={trace.result} 候选句={trace.prompt_text!r}",
    )

    # F12 开发模式读故障候选句
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts, responder=boom, allow=True)
    trace = run_round(session, 0.5)
    ctx.check(
        "F12",
        trace.prompt_spoken is True and bool(speaker.said) and "的记录" not in speaker.said[0],
        f"念出={speaker.said}",
    )

    # F13 问答期间再按：旧答不念、不回填
    holder = {}

    def press_during(text, last):
        holder["session"].on_press("fake")
        return ("摄像头看到钥匙在玄关柜。", "keys", "")

    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts, responder=press_during)
    holder["session"] = session
    trace = run_round(session, 0.5)
    ctx.check(
        "F13",
        trace.result == "stale" and speaker.said == [] and session.last_object_id is None,
        f"结果={trace.result} 念出={speaker.said} 上一件={session.last_object_id}",
    )

    # F14 问答期间取消：旧答播放 0、状态写入 0
    counts_before = db_counts(conn)
    cancel_holder = {}

    def cancel_during(text, last):
        cancel_holder["session"].on_cancel("fake")
        return ("摄像头看到钥匙在玄关柜。", "keys", "")

    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts, responder=cancel_during)
    cancel_holder["session"] = session
    trace = run_round(session, 0.5)
    counts_after = db_counts(conn)
    ctx.check(
        "F14",
        trace.result in ("stale", "cancelled") and speaker.said == [] and counts_before == counts_after,
        f"结果={trace.result} 念出={speaker.said} 之前={counts_before} 之后={counts_after}",
    )

    # F15 超时重试前后计数不变
    calls = {"n": 0}

    def flaky(text, last):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("模拟问答超时")
        return real_responder(text, last)

    counts_before = db_counts(conn)
    session, asr, speaker = make_session(conn, texts=["钥匙在哪", "钥匙在哪"], prompts=prompts, responder=flaky)
    first = run_round(session, 0.5)
    second = run_round(session, 0.5)
    counts_after = db_counts(conn)
    ctx.check(
        "F15",
        first.result == "ask_error" and second.result == "ok" and counts_before == counts_after,
        f"第一次={first.result} 第二次={second.result} 之前={counts_before} 之后={counts_after}",
    )

    # F16 不把“第一个”改写成编号
    session, asr, speaker = make_session(
        conn,
        texts=["第一个在哪"],
        prompts=prompts,
        responder=lambda text, last: ("第一个在玄关柜。", "keys", ""),
    )
    trace = run_round(session, 0.5)
    spoken = speaker.said[0] if speaker.said else ""
    ctx.check(
        "F16",
        spoken == "第一个在玄关柜。" and "object_id" not in spoken and "instance_id" not in spoken,
        f"念出={spoken!r}",
    )

    # F17 播放失败
    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts, speaker=FakeSpeaker(ok=False))
    trace = run_round(session, 0.5)
    ctx.check(
        "F17",
        session.stats["playback_failed"] >= 1 and session.stats["played"] == 0
        and trace.result == "playback_failed",
        f"播放失败={session.stats['playback_failed']} 已播放={session.stats['played']} 结果={trace.result}",
    )

    # F18 问位置只读
    session, asr, speaker = make_session(conn, texts=["钥匙在哪", "它呢"], prompts=prompts)
    counts_before = db_counts(conn)
    run_round(session, 0.5)
    run_round(session, 0.5)
    counts_after = db_counts(conn)
    ctx.check(
        "F18",
        counts_before == counts_after,
        f"之前={counts_before} 之后={counts_after}",
    )

    # F19 20 轮都没实际播放
    session, asr, speaker = make_session(
        conn, texts=["钥匙在哪"] * 20, prompts=prompts, speaker=FakeSpeaker(ok=False)
    )
    for _ in range(20):
        run_round(session, 0.35)
    ctx.check(
        "F19",
        session.stats["played"] == 0 and session.stats["rounds"] == 20,
        f"轮数={session.stats['rounds']} 已播放={session.stats['played']}（不能签出声时限）",
    )

    # F20 barge-in
    holder = {}

    def hook(sp):
        if not holder.get("done"):
            holder["done"] = True
            holder["session"].on_press("fake")

    session, asr, speaker = make_session(
        conn, texts=["钥匙在哪"], prompts=prompts, speaker=FakeSpeaker(hook=hook)
    )
    holder["session"] = session
    trace = run_round(session, 0.5)
    ctx.check(
        "F20",
        trace.result == "barged_in" and speaker.stopped >= 1 and session.state == "listening",
        f"结果={trace.result} 停播={speaker.stopped} 状态={session.state}",
    )

    counts_end = db_counts(conn)
    ctx.extra["counts_start"] = counts_start
    ctx.extra["counts_end"] = counts_end

    for row in ctx.book.rows_list():
        print(f"{row['id']} {row['status']} {row['detail']}")
    print(f"[仿真] {SIMULATION_NOTE}")
    print(f"隔离库：{db_path}")
    return 1 if ctx.book.failures() else 0


# ---------------------------------------------------------------- session
def cmd_session(args, ctx: RunContext):
    import isolation
    import memory
    import vocab_ops
    from voice import voice as voice_entry
    from answer import NO_RECORD

    db_path, evidence_dir = isolation.prepare_run(args.tag or "voice-session")
    isolation.assert_isolated(db_path)
    conn = memory.connect(db_path)
    voice_entry.seed_demo_events(conn, ts="2026-11-29T10:00:00")
    vocab = hotwords_module.load_vocab()
    prompts = vconfig.load_prompts()
    ctx.extra["db"] = str(db_path)
    ctx.extra["evidence"] = str(evidence_dir)

    # S01 无上文不猜
    session, asr, speaker = make_session(conn, texts=["它呢"], prompts=prompts, vocab=vocab)
    trace = run_round(session, 0.5)
    ctx.check(
        "S01",
        trace.reply == "请说出物品的名字。" and session.last_object_id is None,
        f"回答={trace.reply!r} 上一件={session.last_object_id}",
    )

    # S02/S03 先问钥匙，再问“它呢”
    session, asr, speaker = make_session(conn, texts=["钥匙在哪", "它呢"], prompts=prompts, vocab=vocab)
    first = run_round(session, 0.5)
    ctx.check(
        "S02",
        "玄关柜" in first.reply and session.last_object_id == "keys",
        f"回答={first.reply!r} 上一件={session.last_object_id}",
    )
    second = run_round(session, 0.5)
    ctx.check(
        "S03",
        "玄关柜" in second.reply and second.spoken == second.reply and session.last_object_id == "keys",
        f"回答={second.reply!r} 念出={second.spoken!r} 上一件={session.last_object_id}",
    )

    # S04 新会话再问“它呢”
    session, asr, speaker = make_session(conn, texts=["它呢"], prompts=prompts, vocab=vocab)
    trace = run_round(session, 0.5)
    ctx.check(
        "S04",
        trace.reply == "请说出物品的名字。" and session.last_object_id is None,
        f"回答={trace.reply!r} 上一件={session.last_object_id}",
    )

    # S05 分不开：朗读“尚未分开”
    db2, ev2 = isolation.prepare_run((args.tag or "voice-session") + "-unseparated")
    conn2 = memory.connect(db2)
    memory.apply_event(
        conn2, "2026-11-29T10:05:00", "keys", "entry.cabinet.top", "placed", 0.92, "cam_entry", "", instance_id=1
    )
    memory.apply_event(
        conn2, "2026-11-29T10:06:00", "keys", "living.coffee.top", "unseparated", 0.86, "cam_living", "", instance_id=2
    )
    counts_before = db_counts(conn2)
    session, asr, speaker = make_session(conn2, texts=["钥匙在哪"], prompts=prompts, vocab=vocab)
    trace = run_round(session, 0.5)
    spoken = speaker.said[0] if speaker.said else ""
    counts_after = db_counts(conn2)
    ctx.check(
        "S05",
        "尚未分开" in trace.reply and "尚未分开" in spoken
        and "unseparated" not in spoken and "conflict" not in spoken and "instance" not in spoken
        and counts_before == counts_after,
        f"回答={trace.reply!r} 念出={spoken!r} 计数不变={counts_before == counts_after}",
    )
    ctx.extra["unseparated_db"] = str(db2)

    # S06 复述后说不是：不写
    counts_before = db_counts(conn)
    result = memory.confirm_speech(
        conn,
        ts="2026-11-29T10:10:00",
        object_id="keys",
        instance_id=1,
        utterance="我把钥匙放到抽屉里了",
        restatement_text="您是说钥匙放在抽屉里，对吗？",
        agreed=0,
        confirmed_at="2026-11-29T10:10:30",
        slot_id="living.coffee.top",
        action="placed",
        confirmed_by="acceptance",
    )
    counts_after = db_counts(conn)
    ctx.check(
        "S06",
        result is None and _write_counts(counts_before) == _write_counts(counts_after)
        and counts_after["speech_confirms"] == counts_before["speech_confirms"] + 1,
        f"返回={result} 之前={counts_before} 之后={counts_after}（确认单+1，事件/述列不变）",
    )

    # S07 同意：只写一笔口述并回填述列
    counts_before = db_counts(conn)
    event_id = memory.confirm_speech(
        conn,
        ts="2026-11-29T10:12:00",
        object_id="keys",
        instance_id=1,
        utterance="我把钥匙放到茶几上了",
        restatement_text="您是说钥匙放在茶几上，对吗？",
        agreed=1,
        confirmed_at="2026-11-29T10:12:20",
        slot_id="living.coffee.top",
        action="placed",
        confirmed_by="acceptance",
    )
    counts_after = db_counts(conn)
    state = memory.get_state(conn, "keys", 1) or {}
    ctx.check(
        "S07",
        bool(event_id) and counts_after["events"] == counts_before["events"] + 1
        and counts_after["speech_events"] == counts_before["speech_events"] + 1
        and state.get("utterance") == "我把钥匙放到茶几上了"
        and state.get("action_speech") == "placed"
        and state.get("slot_id_speech") == "living.coffee.top",
        f"event_id={event_id} 之前={counts_before} 之后={counts_after} 述列={state.get('utterance')!r}",
    )

    # S08 改口：未再确认不写；再确认按改后内容写
    counts_before = db_counts(conn)
    wrong = memory.confirm_speech(
        conn,
        ts="2026-11-29T10:14:00",
        object_id="keys",
        instance_id=1,
        utterance="我后来把钥匙放到玄关柜上了",
        restatement_text="您是改口说钥匙放到玄关柜上了，对吗？",
        agreed=0,
        confirmed_at="2026-11-29T10:14:30",
        slot_id="entry.cabinet.top",
        action="placed",
        confirmed_by="acceptance",
    )
    counts_mid = db_counts(conn)
    corrected = memory.confirm_speech(
        conn,
        ts="2026-11-29T10:15:00",
        object_id="keys",
        instance_id=1,
        utterance="我后来把钥匙放到玄关柜上了",
        restatement_text="您是改口说钥匙放到玄关柜上了，对吗？",
        agreed=1,
        confirmed_at="2026-11-29T10:15:20",
        slot_id="entry.cabinet.top",
        action="placed",
        confirmed_by="acceptance",
    )
    counts_after = db_counts(conn)
    state = memory.get_state(conn, "keys", 1) or {}
    ctx.check(
        "S08",
        wrong is None and _write_counts(counts_mid) == _write_counts(counts_before) and bool(corrected)
        and counts_after["events"] == counts_before["events"] + 1
        and state.get("utterance") == "我后来把钥匙放到玄关柜上了"
        and state.get("slot_id_speech") == "entry.cabinet.top",
        f"未确认={wrong} 中间={counts_mid} 确认后={counts_after} 述列={state.get('utterance')!r}",
    )

    # S09 学叫法：只写 alias_changes 与词表文件
    temp_vocab = ctx.run_dir / "vocab-session.yaml"
    shutil.copy2(ROOT / "config" / "vocab.yaml", temp_vocab)
    counts_before = db_counts(conn)
    change_id = vocab_ops.add_alias(
        conn,
        "keys",
        "车钥匙",
        confirmed_at="2026-11-29T10:20:00",
        confirmed_by="acceptance",
        vocab_path=temp_vocab,
    )
    counts_after = db_counts(conn)
    vocab2 = vocab_ops.load_vocab(temp_vocab)
    reply, last, path = __import__("ask").ask_once(conn, vocab2, "车钥匙在哪", None)
    ctx.check(
        "S09",
        bool(change_id) and counts_after["alias_changes"] == counts_before["alias_changes"] + 1
        and counts_after["events"] == counts_before["events"]
        and "车钥匙" in _aliases_of(vocab2, "keys")
        and "车钥匙" in temp_vocab.read_text(encoding="utf-8")
        and last == "keys" and "玄关柜" in reply,
        f"change_id={change_id} 别名={_aliases_of(vocab2, 'keys')} 回答={reply!r}",
    )

    # S10 撤回叫法
    counts_before = db_counts(conn)
    withdraw_id = vocab_ops.withdraw_alias(
        conn,
        "keys",
        "车钥匙",
        confirmed_at="2026-11-29T10:22:00",
        confirmed_by="acceptance",
        vocab_path=temp_vocab,
    )
    counts_after = db_counts(conn)
    vocab3 = vocab_ops.load_vocab(temp_vocab)
    state = memory.get_state(conn, "keys", 1) or {}
    second = None
    try:
        vocab_ops.withdraw_alias(
            conn,
            "keys",
            "车钥匙",
            confirmed_at="2026-11-29T10:23:00",
            confirmed_by="acceptance",
            vocab_path=temp_vocab,
        )
    except Exception as exc:
        second = exc
    ctx.check(
        "S10",
        bool(withdraw_id) and counts_after["alias_changes"] == counts_before["alias_changes"] + 1
        and counts_after["events"] == counts_before["events"]
        and "车钥匙" not in _aliases_of(vocab3, "keys")
        and "车钥匙" not in temp_vocab.read_text(encoding="utf-8")
        and state.get("object_id") == "keys"
        and isinstance(second, Exception),
        f"withdraw_id={withdraw_id} 二次撤回={type(second).__name__ if second else None} "
        f"别名={_aliases_of(vocab3, 'keys')}",
    )

    # S11 问答期间取消/再按：不播放、不写状态
    counts_before = db_counts(conn)
    holder = {}

    def cancel_answer(text, last):
        holder["session"].on_cancel("fake")
        return ("摄像头看到钥匙在玄关柜。", "keys", "")

    session, asr, speaker = make_session(conn, texts=["钥匙在哪"], prompts=prompts, responder=cancel_answer, vocab=vocab)
    holder["session"] = session
    trace = run_round(session, 0.5)
    counts_after = db_counts(conn)
    ctx.check(
        "S11",
        trace.result in ("stale", "cancelled") and speaker.said == [] and counts_before == counts_after,
        f"结果={trace.result} 念出={speaker.said} 之前={counts_before} 之后={counts_after}",
    )

    # S12 朗读时再按（barge-in）
    holder = {}

    def hook(sp):
        if not holder.get("done"):
            holder["done"] = True
            holder["session"].on_press("fake")

    counts_before = db_counts(conn)
    session, asr, speaker = make_session(
        conn, texts=["钥匙在哪"], prompts=prompts, speaker=FakeSpeaker(hook=hook), vocab=vocab
    )
    holder["session"] = session
    trace = run_round(session, 0.5)
    counts_after = db_counts(conn)
    ctx.check(
        "S12",
        trace.result == "barged_in" and speaker.stopped >= 1 and counts_before == counts_after,
        f"结果={trace.result} 停播={speaker.stopped} 计数不变={counts_before == counts_after}",
    )

    # S13 问位置多轮只读
    counts_before = db_counts(conn)
    session, asr, speaker = make_session(conn, texts=["钥匙在哪", "它呢"], prompts=prompts, vocab=vocab)
    run_round(session, 0.5)
    run_round(session, 0.5)
    counts_after = db_counts(conn)
    ctx.check(
        "S13",
        counts_before == counts_after,
        f"之前={counts_before} 之后={counts_after}",
    )

    # S14 未确认陈述在取消后不入库
    counts_before = db_counts(conn)
    holder = {}

    def restatement_then_cancel(text, last):
        holder["session"].on_cancel("fake")
        return ("您是说钥匙放在抽屉里，对吗？", "keys", "")

    session, asr, speaker = make_session(
        conn, texts=["钥匙放到抽屉里了"], prompts=prompts, responder=restatement_then_cancel, vocab=vocab
    )
    holder["session"] = session
    trace = run_round(session, 0.5)
    counts_after = db_counts(conn)
    ctx.check(
        "S14",
        trace.result in ("stale", "cancelled") and speaker.said == []
        and counts_after["speech_confirms"] == counts_before["speech_confirms"]
        and counts_after["events"] == counts_before["events"],
        f"结果={trace.result} 念出={speaker.said} 确认单={counts_after['speech_confirms']}",
    )

    for row in ctx.book.rows_list():
        print(f"{row['id']} {row['status']} {row['detail']}")
    print(f"[仿真] 多轮会话：{SIMULATION_NOTE}")
    print(f"隔离库：{db_path}")
    return 1 if ctx.book.failures() else 0


# ---------------------------------------------------------------- compare
def cmd_compare(args, ctx: RunContext):
    from voice import asr as asr_module
    from voice import tts as tts_module

    config = vconfig.load_config(args.config)
    texts = [item["desc"] for item in cases_for("human")]
    limit = max(0, int(args.limit or 0))
    if limit:
        texts = texts[:limit]

    if not args.execute:
        for cid in ("C01", "C02", "C03", "C04", "C05"):
            ctx.not_run(
                cid,
                "本轮未执行：Q-I-03 两识别器对照未裁定；没有改 config/voice.yaml 的默认引擎。"
                "加 --execute 只在本轮证据目录里跑合成对照，不写回配置。",
            )
        ctx.extra["executed"] = False
        ctx.extra["texts"] = texts
        ctx.notes.append("compare 本轮未执行；只确认没有改动默认配置。Q-I-03 未裁定，不得写成两识别器对照已通过。")
        print("compare 未执行（Q-I-03 未裁定）；已确认没有改动默认配置。")
        return 3

    config_hash_before = sha256_file(ROOT / "config" / "voice.yaml")
    ctx.extra["config_sha_before"] = config_hash_before
    rows = {}
    load_sec = {}
    text_sec = {}
    transcripts = {}
    synthesizer = tts_module.Synthesizer(config)

    samples_by_text = []
    try:
        synthesizer.ensure_ready()
        for text in texts:
            samples, rate = synthesizer.synthesize(text)
            samples_by_text.append((text, samples, rate))
        ctx.check("C01", True, f"合成 {len(samples_by_text)} 句完成")
    except Exception as exc:
        for cid in ("C01", "C02", "C03", "C04", "C05"):
            ctx.not_run(cid, f"合成器不可用，未执行：{type(exc).__name__}: {exc}")
        ctx.extra["executed"] = False
        return 3

    missing = []
    for engine in ("paraformer", "transducer"):
        cfg = copy.deepcopy(config)
        cfg.setdefault("asr", {})["engine"] = engine
        cfg["asr"]["hotwords_file"] = str(ctx.run_dir / f"compare-hotwords-{engine}.txt")
        started = time.monotonic()
        try:
            transcriber = asr_module.Transcriber(cfg)
            transcriber.ensure_ready()
        except Exception as exc:
            missing.append((engine, f"{type(exc).__name__}: {exc}"))
            continue
        load_sec[engine] = round(time.monotonic() - started, 3)
        rows[engine] = []
        transcripts[engine] = []
        started = time.monotonic()
        for text, samples, rate in samples_by_text:
            heard = transcriber.transcribe(samples, rate) if len(samples) else ""
            transcripts[engine].append(heard)
            rows[engine].append({"text": text, "heard": heard, "ok": bool(heard.strip())})
        text_sec[engine] = round(time.monotonic() - started, 3)

    if missing:
        for cid in ("C01", "C02", "C03", "C04", "C05"):
            ctx.not_run(cid, f"识别器不可用，未执行：{missing}")
        ctx.extra["executed"] = False
        return 3

    ctx.check(
        "C01",
        all(row["ok"] for engine in rows for row in rows[engine]),
        f"两引擎各 {len(texts)} 句；非空={ {engine: sum(r['ok'] for r in rows[engine]) for engine in rows} }",
    )
    config_hash_after = sha256_file(ROOT / "config" / "voice.yaml")
    ctx.check(
        "C02",
        config_hash_after == config_hash_before
        and (vconfig.load_config().get("asr") or {}).get("engine") == "paraformer",
        f"配置哈希 {config_hash_before[:16]}… → {config_hash_after[:16]}…；默认引擎="
        f"{(vconfig.load_config().get('asr') or {}).get('engine')}",
    )
    ctx.check(
        "C03",
        set(load_sec) == {"paraformer", "transducer"} and set(text_sec) == {"paraformer", "transducer"},
        f"加载秒={load_sec}；识别秒={text_sec}（分别是各自耗时，不相加）",
    )
    ctx.check(
        "C04",
        bool((config.get("asr") or {}).get("hotwords_score")) and config_hash_after == config_hash_before,
        f"hotwords_score={(config.get('asr') or {}).get('hotwords_score')}（未调优、未写回）",
    )
    ctx.pending(
        "C05",
        "本轮只有合成回环，没有真人同批对照；不能写成真人对照已通过（Q-I-03 未裁定）。",
    )
    ctx.extra.update(
        {
            "executed": True,
            "texts": texts,
            "load_sec": load_sec,
            "text_sec": text_sec,
            "engine_default": (vconfig.load_config().get("asr") or {}).get("engine"),
            "transcripts": transcripts,
            "total_sec_summed": False,
        }
    )
    for engine in ("paraformer", "transducer"):
        print(f"{engine}: 加载 {load_sec[engine]}s，识别 {text_sec[engine]}s")
        for row in rows[engine]:
            print(f"  听成：{row['heard']!r}（原句：{row['text']}）")
    print("对照只在本轮证据目录；config/voice.yaml 未改动。真人对照未做。")
    return 0


# ---------------------------------------------------------------- human / tv
def _cmd_not_run(suite: str, args, ctx: RunContext):
    catalog = cases_for(suite)
    for item in catalog:
        ctx.not_run(
            item["id"],
            "本轮未执行：没有节点 H 书面 20 条通过报告，也没有接真人/电视；"
            "不得写成已通过（项目说明书.md:946）。",
        )
    ctx.extra["executed"] = False
    ctx.extra["required"] = (
        "先在 experiments/results/node-H/ 有书面 20 条通过报告，再在用户本机接真人跑；"
        "电视混响单独报告，不与安静合并。"
    )
    ctx.notes.append(
        f"{suite} 本轮未执行：没有节点 H 书面 20 条通过报告，也没有接真人；"
        "冻结的 20 句只是登记，不能当作已通过。"
    )
    print(f"{suite}：本轮未执行（exit 3）。冻结的 20 句只登记，不算通过。")
    return 3


def cmd_human(args, ctx: RunContext):
    return _cmd_not_run("human", args, ctx)


def cmd_tv(args, ctx: RunContext):
    return _cmd_not_run("tv", args, ctx)


# ---------------------------------------------------------------- all
def cmd_all(args, ctx: RunContext):
    results = {}
    ok = True
    for index, name in enumerate(("preflight", "fake", "session"), start=1):
        sub_dir = ctx.run_dir / name
        sub_dir.mkdir(parents=True, exist_ok=True)
        code, payload = execute_command(name, args, sub_dir, echo=False)
        results[name] = {"exit": code, "summary": str(sub_dir / "summary.json"), "verdict": payload["verdict"]}
        ctx.check(f"A0{index}", code == 0, f"{name} 退出码={code}；证据={sub_dir / 'summary.json'}")
        ok = ok and code == 0
    ctx.extra["children"] = results
    ctx.notes.append("human/tv/compare 本轮未执行；真人 20 轮、电视混响、两识别器对照都不在本命令里。")
    print(f"all：preflight/fake/session 退出码={ {name: row['exit'] for name, row in results.items()} }")
    return 0 if ok else 1


# ---------------------------------------------------------------- loopback
def cmd_loopback(args, ctx: RunContext):
    import isolation
    import memory
    from voice import asr as asr_module
    from voice import tts as tts_module
    from voice import voice as voice_entry

    config = vconfig.load_config(args.config)
    db_path, evidence_dir = isolation.prepare_run(args.tag or "voice-loopback")
    isolation.assert_isolated(db_path)
    conn = memory.connect(db_path)
    voice_entry.seed_demo_events(conn)
    vocab = hotwords_module.load_vocab()
    transcriber = asr_module.Transcriber(config)
    synthesizer = tts_module.Synthesizer(config)
    questions = args.text or ["请问一下家里的钥匙放在哪里了", "眼镜盒在哪", "我想找一下我的钥匙串"]

    counts_before = db_counts(conn)
    responder = voice_entry.make_responder(conn, vocab)
    rounds = []
    for question in questions:
        samples, rate = synthesizer.synthesize(question)
        heard = transcriber.transcribe(samples, rate) if len(samples) else ""
        reply, last, path = responder(heard, None)
        speech = voice_session.safe_for_speech(reply)
        rounds.append(
            {
                "question": question,
                "heard": heard,
                "reply": reply,
                "last_object": last,
                "spoken": speech.text,
                "speech_reason": speech.reason,
                "answer_path": str(path) if path else "",
                "rate": rate,
                "samples": int(len(samples)),
                "ok": bool(heard.strip()),
            }
        )
    counts_after = db_counts(conn)
    ctx.check("L01", bool(rounds) and all(row["ok"] for row in rounds), f"{len(rounds)} 句；非空={sum(r['ok'] for r in rounds)}")
    ctx.check("L02", counts_before == counts_after, f"之前={counts_before} 之后={counts_after}")
    ctx.extra.update({"db": str(db_path), "rounds": rounds, "counts": counts_after})
    for row in rounds:
        print(f"问：{row['question']}")
        print(f"  识别：{row['heard']!r}")
        print(f"  回答：{row['reply']!r}")
        print(f"  要念：{row['spoken']!r}（{row['speech_reason']}）")
    print("合成回环仍是仿真：不是真人，也不是出声时限。")
    return 0 if not ctx.book.failures() else 1


DISPATCH = {
    "preflight": cmd_preflight,
    "fake": cmd_fake,
    "session": cmd_session,
    "compare": cmd_compare,
    "human": cmd_human,
    "tv": cmd_tv,
    "all": cmd_all,
    "loopback": cmd_loopback,
}


def _common(parser):
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="只输出 JSON 摘要（命令输出只进 console.txt）")
    parser.add_argument("--output", help="证据目录（只允许 data/acceptance-logs/ 或 data/acceptance/ 下）")


def build_parser():
    parser = argparse.ArgumentParser(description="节点 I 语音入口独立验收器（不是老人验收）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 摘要")
    sub = parser.add_subparsers(dest="command")

    preflight = sub.add_parser("preflight", help="本机能不能开跑")
    _common(preflight)
    preflight.add_argument("--config")
    preflight.set_defaults(func=cmd_preflight)

    fake = sub.add_parser("fake", help="假设备+隔离库+假朗读的自动反例（仿真）")
    _common(fake)
    fake.add_argument("--tag", default="voice-fake")
    fake.add_argument("--config")
    fake.set_defaults(func=cmd_fake)

    session = sub.add_parser("session", help="隔离库多轮会话（仿真）")
    _common(session)
    session.add_argument("--tag", default="voice-session")
    session.add_argument("--config")
    session.set_defaults(func=cmd_session)

    compare = sub.add_parser("compare", help="两识别器同批对照（默认不执行，Q-I-03 未裁定）")
    _common(compare)
    compare.add_argument("--execute", action="store_true", help="在本轮证据目录里执行合成对照")
    compare.add_argument("--limit", type=int, default=0, help="只跑前 N 句（0=全部 20 句）")
    compare.add_argument("--tag", default="voice-compare")
    compare.add_argument("--config")
    compare.set_defaults(func=cmd_compare)

    human = sub.add_parser("human", help="真人安静 20 轮（本轮未做，exit 3）")
    _common(human)
    human.add_argument("--suite", default="I03-I04")
    human.add_argument("--tag", default="voice-human")
    human.set_defaults(func=cmd_human)

    tv = sub.add_parser("tv", help="电视混响套件（本轮未做，exit 3）")
    _common(tv)
    tv.add_argument("--tag", default="voice-tv")
    tv.set_defaults(func=cmd_tv)

    all_parser = sub.add_parser("all", help="依次跑 preflight / fake / session")
    _common(all_parser)
    all_parser.add_argument("--tag", default="voice-all")
    all_parser.add_argument("--config")
    all_parser.set_defaults(func=cmd_all)

    loopback = sub.add_parser("loopback", help="合成回环（仍是仿真）")
    _common(loopback)
    loopback.add_argument("--text", action="append", help="要合成的问题，可给多次")
    loopback.add_argument("--tag", default="voice-loopback")
    loopback.add_argument("--config")
    loopback.set_defaults(func=cmd_loopback)

    return parser


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 2

    try:
        run_dir = resolve_run_dir(getattr(args, "output", None), args.command)
    except ValueError as exc:
        print(f"拒绝：{exc}", file=sys.stderr)
        return 2

    json_mode = bool(getattr(args, "json", False))
    code, payload = execute_command(args.command, args, run_dir, echo=not json_mode)

    if json_mode:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        print(f"证据：{run_dir / 'summary.json'}")
        print(f"结论：{payload['verdict']}（退出码 {code}）")
        counts = payload.get("case_counts") or {}
        print("用例：" + " ".join(f"{key}={value}" for key, value in counts.items()))
        if payload.get("real_data_unchanged") is False:
            print("警告：真实库或证据指纹变了，见 summary.json。", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())