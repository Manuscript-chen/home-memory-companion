"""证据 JPEG 的命名与写盘（附录 C）。

文件名五段：cam_id、object_id、instance_id、action、时间，下划线连接，
扩展名 jpg：`cam_entry_keys_1_placed_20261129T025600.jpg`。
`instance_id` 写成不加前导零的整数；时间取本机 Asia/Shanghai 墙上时钟、
精确到秒、形如 `20261129T025600`（不带冒号和空格，便于 Windows 建文件）。

同一秒、同一路、同一物品、同一分记、同一动作已有文件时，从 `-02` 起追加，
后缀加在扩展名之前；用 `cv2.imencode` + 独占创建写盘，绝不覆盖已有文件。
返回相对仓库根目录的 POSIX 路径；编码或写盘失败返回空串，由调用方入库
空路径并打日志。

被挡住（occluded）、判不出来（unknown）和尚未分开（unseparated）不存图：
`build_name` / `save_frame` 对这三种动作直接抛 `ValueError`，调用方不得调用。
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
from datetime import datetime
from pathlib import Path

import cv2

ROOT = _REPO_ROOT
PHOTO_ACTIONS = frozenset({"placed", "removed"})


def _check_text(value, field):
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"证据文件名缺 {field}")
    if "/" in text or "\\" in text:
        raise ValueError(f"{field} 不能含路径分隔符：{value!r}")
    return text


def _check_instance(instance_id):
    try:
        value = int(instance_id)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"instance_id 必须是整数：{instance_id!r}") from exc
    if isinstance(instance_id, bool) or value < 1:
        raise ValueError(f"instance_id 必须是从 1 起的整数：{instance_id!r}")
    return value


def _check_action(action):
    if action not in PHOTO_ACTIONS:
        raise ValueError(
            f"只有 placed/removed 存图，{action!r} 不得调用 evidence（occluded/"
            "unseparated/unknown 不存图）"
        )
    return action


def build_name(cam_id, object_id, instance_id, action, dt) -> str:
    """返回五段文件名；动作不是 placed/removed 时抛 ValueError。"""
    cam_id = _check_text(cam_id, "cam_id")
    object_id = _check_text(object_id, "object_id")
    instance = _check_instance(instance_id)
    action = _check_action(action)
    if not isinstance(dt, datetime):
        raise ValueError(f"dt 必须是 datetime：{dt!r}")
    return f"{cam_id}_{object_id}_{instance}_{action}_{dt:%Y%m%dT%H%M%S}.jpg"


def _repo_relative(path) -> str:
    """仓库根相对的 POSIX 路径；不在仓库内时退回 os.path.relpath。"""
    target = Path(path).resolve()
    try:
        return target.relative_to(ROOT).as_posix()
    except ValueError:
        return Path(os.path.relpath(target, ROOT)).as_posix()


def _write_exclusive(target: Path, payload: bytes) -> bool:
    """独占创建写盘；目标已存在返回 False，其他写盘错误抛出 OSError。"""
    handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
    except Exception:
        # fdopen 成功后句柄归 with 管理；这里只把异常继续抛出。
        raise
    return True


def save_frame(frame, evidence_dir, cam_id, object_id, instance_id, action, dt) -> str:
    """把一帧存成 JPEG，返回仓库根相对路径；失败返回空串（不抛写盘异常）。"""
    try:
        name = build_name(cam_id, object_id, instance_id, action, dt)
    except ValueError:
        raise

    stem, extension = name[:-4], name[-4:]
    directory = Path(evidence_dir) if str(evidence_dir or "").strip() else None
    if directory is None:
        print(f"[证据] 没有证据目录，{name} 不保存。")
        return ""
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"[证据] 证据目录不可用：{directory}（{exc}）")
        return ""

    try:
        ok, buffer = cv2.imencode(extension, frame)
    except Exception as exc:  # noqa: BLE001 - 编码失败按返回空串处理
        print(f"[证据] JPEG 编码失败：{name}（{exc}）")
        return ""
    if not ok:
        print(f"[证据] JPEG 编码失败：{name}")
        return ""
    payload = buffer.tobytes()

    suffix = 1
    while suffix <= 999:
        tail = "" if suffix == 1 else f"-{suffix:02d}"
        target = directory / f"{stem}{tail}{extension}"
        try:
            _write_exclusive(target, payload)
        except FileExistsError:
            suffix += 1
            continue
        except OSError as exc:
            print(f"[证据] 写图失败：{target}（{exc}）")
            return ""
        return _repo_relative(target)
    print(f"[证据] 同一秒同名文件过多（超过 999 个），{name} 不保存。")
    return ""