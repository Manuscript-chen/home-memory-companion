"""验证 v2 两阶段配置检查本身（检查器的自检）。

覆盖：
  1) 真实配置 check_config.py --phase 1 退出 0；
  2) 真实配置 --phase 2 因缺 measured_px_far 退出 1（不预填通过值）；
  3) 临时副本注入 measured_px_far=32 后 phase 2 通过；
  4) 临时副本注入 31 后 phase 2 失败；
  5) 宽度低于 2560、视场角超出 60–70、房间提醒列表缺房间时只告警、不失败；
  6) positions.yaml 与词表/库不一致能被抓到（文件内部错 + 库内字段漂移）。

临时副本建在 data/acceptance/ 下的隔离目录里，结束即删除；不碰真实配置与真实库。
退出码：0 全部自检通过；1 有自检失败。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import check_config  # noqa: E402

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    mark = "通过" if ok else "失败"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""))


def run_cli(*args):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(ROOT / "config" / "check_config.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=120,
    )


def load_yaml(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def save_yaml(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, allow_unicode=True, sort_keys=False)


def run_checks(root, phase, db=None):
    return check_config.run_checks(root, phase=phase, db_path=db)


def fails(results):
    return [item for item in results if item["level"] == "fail"]


def codes(results):
    return {item["code"] for item in results}


def inject_measured(tmp, value):
    path = tmp / "config" / "sites.yaml"
    data = load_yaml(path)
    for cam in data.get("cameras") or []:
        cam["measured_px_far"] = {object_id: value for object_id in cam.get("objects") or []}
    save_yaml(path, data)


def reset_config(tmp):
    """从真实 config 重新拷一份，保证每个场景互不影响。"""
    target = tmp / "config"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(ROOT / "config", target)


def make_positions_db(tmp, mutate=None):
    """按 positions.yaml 建一个只用于自检的临时库；mutate 可改坏它。"""
    data_path = tmp / "data" / "memory.db"
    data_path.parent.mkdir(parents=True, exist_ok=True)
    if data_path.exists():
        data_path.unlink()
    positions = load_yaml(tmp / "config" / "positions.yaml")["positions"]
    fields = check_config.POSITION_FIELDS
    conn = sqlite3.connect(data_path)
    try:
        conn.execute(f"CREATE TABLE positions ({', '.join(field + ' TEXT' for field in fields)})")
        conn.executemany(
            f"INSERT INTO positions ({', '.join(fields)}) VALUES ({', '.join('?' for _ in fields)})",
            [tuple(row.get(field) for field in fields) for row in positions],
        )
        conn.commit()
        if mutate is not None:
            mutate(conn)
            conn.commit()
    finally:
        conn.close()
    return data_path


def main():
    (ROOT / "data" / "acceptance").mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="check_config_v2_", dir=str(ROOT / "data" / "acceptance")))
    try:
        # 1) 真实配置：第 1 阶段退出 0
        proc = run_cli("--phase", "1", "--json")
        payload = None
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = None
        record(
            "真实配置 --phase 1 退出 0",
            proc.returncode == 0 and payload is not None and payload.get("ok") is True,
            f"退出码 {proc.returncode}",
        )
        record(
            "真实配置第 1 阶段没有失败项",
            payload is not None and payload.get("counts", {}).get("fail", 1) == 0,
            f"counts={payload.get('counts') if payload else '无法解析 JSON'}",
        )
        record(
            "真实配置仍保留占位 RTSP 且只提示",
            payload is not None and "RTSP_PLACEHOLDER" in {item["code"] for item in payload.get("results", [])},
            "演示配置保留 USER:PASS 占位",
        )

        # 2) 真实配置：第 2 阶段因缺 measured_px_far 退出 1
        proc = run_cli("--phase", "2", "--json")
        phase2 = None
        try:
            phase2 = json.loads(proc.stdout)
        except json.JSONDecodeError:
            phase2 = None
        phase2_codes = {item["code"] for item in (phase2 or {}).get("results", [])}
        record(
            "真实配置 --phase 2 退出 1（缺实拍值）",
            proc.returncode == 1 and phase2 is not None and phase2.get("ok") is False,
            f"退出码 {proc.returncode}",
        )
        record(
            "缺 measured_px_far 被报为失败而不是跳过",
            "MEASURED_MISSING" in phase2_codes,
            f"失败码包含 MEASURED_MISSING={('MEASURED_MISSING' in phase2_codes)}",
        )
        record(
            "真实 sites.yaml 没有被预填 measured_px_far",
            all("measured_px_far" not in cam for cam in load_yaml(ROOT / "config" / "sites.yaml").get("cameras", [])),
            "第 1 周不允许写通过值",
        )

        # 3) 临时副本：注入 32 → phase 2 通过
        reset_config(tmp)
        baseline = run_checks(tmp, 1)
        record("临时副本第 1 阶段基线通过", not fails(baseline), f"失败 {len(fails(baseline))} 项")
        inject_measured(tmp, 32)
        injected_ok = run_checks(tmp, 2)
        record(
            "临时副本每件注入 32 后 phase 2 通过",
            not fails(injected_ok),
            f"失败 {len(fails(injected_ok))} 项",
        )
        record(
            "注入的 32 被当作达到通过线",
            "MEASURED_OK" in codes(injected_ok),
            "MEASURED_OK 出现",
        )

        # 4) 临时副本：注入 31 → phase 2 失败
        reset_config(tmp)
        inject_measured(tmp, 31)
        bad = run_checks(tmp, 2)
        bad_fails = fails(bad)
        record("临时副本每件注入 31 后 phase 2 失败", bool(bad_fails), f"失败 {len(bad_fails)} 项")
        record(
            "31 的失败码是 MEASURED_LOW",
            any(item["code"] == "MEASURED_LOW" for item in bad_fails),
            "低于 32 被抓住",
        )

        # 5) 宽度、视场角、房间名只告警
        reset_config(tmp)
        sites_path = tmp / "config" / "sites.yaml"
        sites = load_yaml(sites_path)
        for cam in sites["cameras"]:
            cam["width"] = 1920
            cam["fov_deg"] = 45
        save_yaml(sites_path, sites)
        privacy_path = tmp / "config" / "privacy.yaml"
        privacy = load_yaml(privacy_path)
        privacy["rooms_without_camera"] = []
        save_yaml(privacy_path, privacy)
        soft = run_checks(tmp, 1)
        soft_fails = fails(soft)
        soft_codes = codes(soft)
        record("宽度/视场角/房间名场景不失败", not soft_fails, f"失败 {len(soft_fails)} 项")
        record(
            "宽度 <2560 记为提示",
            "WIDTH_SOFT" in soft_codes,
            "WIDTH_SOFT 出现",
        )
        record(
            "视场角超出 60–70 记为提示",
            "FOV_SOFT" in soft_codes,
            "FOV_SOFT 出现",
        )
        record(
            "房间提醒列表缺 bedroom/bathroom 只提示",
            "ROOM_LIST_HINT" in soft_codes and not any("bedroom" in item["message"] and item["level"] == "fail" for item in soft),
            "不因房间名失败",
        )

        # 6) positions 文件内部不一致被抓到
        reset_config(tmp)
        positions_path = tmp / "config" / "positions.yaml"
        positions = load_yaml(positions_path)
        positions["positions"][0]["answer_place_name"] = "阳台柜"
        save_yaml(positions_path, positions)
        pos = run_checks(tmp, 1)
        record(
            "positions 的回答地点不在词表叫法里被抓到",
            any(item["code"] == "POSITIONS_ANSWER_NAME" for item in fails(pos)),
            "POSITIONS_ANSWER_NAME",
        )

        # 7) 文件与库不一致被抓到（库内字段漂移、库缺行）
        reset_config(tmp)
        db = make_positions_db(tmp)
        matched = run_checks(tmp, 1, db)
        record(
            "位置文件与库一致时通过对照",
            not fails(matched) and "POSITIONS_DB" in codes(matched),
            f"失败 {len(fails(matched))} 项",
        )
        db = make_positions_db(
            tmp,
            mutate=lambda conn: conn.execute(
                "UPDATE positions SET coverage_note = '现场改了但没写文件' WHERE slot_id = ?",
                (load_yaml(tmp / "config" / "positions.yaml")["positions"][0]["slot_id"],),
            ),
        )
        drift = run_checks(tmp, 1, db)
        record(
            "库内字段与文件不一致被抓到",
            any(item["code"] == "POSITIONS_DB_MISMATCH" for item in fails(drift)),
            "POSITIONS_DB_MISMATCH",
        )
        db = make_positions_db(
            tmp,
            mutate=lambda conn: conn.execute(
                "DELETE FROM positions WHERE slot_id = ?",
                (load_yaml(tmp / "config" / "positions.yaml")["positions"][1]["slot_id"],),
            ),
        )
        missing_row = run_checks(tmp, 1, db)
        record(
            "库缺位置行被抓到",
            any(item["code"] == "POSITIONS_DB_MISMATCH" for item in fails(missing_row)),
            "文件有、库没有",
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [item for item in RESULTS if not item["ok"]]
    print(f"自检 {len(RESULTS)} 项：通过 {len(RESULTS) - len(failed)} 项，失败 {len(failed)} 项")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())