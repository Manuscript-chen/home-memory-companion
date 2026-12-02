"""规划用像素估算（v2）。

公式只用来判断“最远处估算是否还值得去实拍”，不能代替 measured_px_far。
- 地面宽度 = 2 × 距离 × tan(视场角/2)
- 原图短边像素 = 主码流宽度 × 物品短边 ÷ 地面宽度
- 缩放后短边像素 = 原图短边像素 × 缩放比

缩放比必须来自与检测推理同一段等比缩放（letterbox）函数：
scale = min(imgsz / width, imgsz / height)。
不能用检测边长除以主码流宽度来代替。本模块只做公式估算，
真实测量由 tools/calibrate_pixels.py 在缩放后的实拍图上量取。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import functools
import math
from pathlib import Path

import yaml

PASS_PX = 32
ROOT = _REPO_ROOT


def ground_width_m(distance_m, fov_deg):
    """该距离处水平方向能看到的地面宽度（米）。"""
    if distance_m <= 0 or fov_deg <= 0 or fov_deg >= 180:
        raise ValueError("距离和视场角超出范围")
    return 2 * distance_m * math.tan(math.radians(fov_deg) / 2)


def world_width_m(distance_m, fov_deg):
    """旧名保留，含义同 ground_width_m。"""
    return ground_width_m(distance_m, fov_deg)


def letterbox_scale(width, height, imgsz):
    """与检测 letterbox 同一段等比缩放比：缩进 imgsz×imgsz，不拉扁。"""
    if width <= 0 or height <= 0 or imgsz <= 0:
        raise ValueError("宽度、高度和检测输入边长必须为正数")
    return min(imgsz / width, imgsz / height)


def short_edge_px(width, imgsz, short_edge_m, distance_m, fov_deg, height):
    """物品在最远处、按检测输入边长缩放后的短边像素。

    放大不会增加真实像素：如果缩放比大于 1，结果按原图短边封顶。
    height 必填，不要用宽度代替高度。
    """
    if width <= 0 or imgsz <= 0 or short_edge_m <= 0 or height <= 0:
        raise ValueError("宽度、高度、检测输入边长和物品短边必须为正数")
    ground = ground_width_m(distance_m, fov_deg)
    native = width * short_edge_m / ground
    scale = letterbox_scale(width, height, imgsz)
    scaled = native * scale
    return min(scaled, native)


def evaluate(width, imgsz, short_edge_m, distance_m, fov_deg, height):
    """兼容旧调用：返回缩放后短边像素（float）。

    旧版返回包含 effective_px/pass 的字典；v2 起检查脚本按两阶段读取
    measured_px_far，本函数只负责公式复算。height 必填。
    """
    return short_edge_px(width, imgsz, short_edge_m, distance_m, fov_deg, height)


@functools.lru_cache(maxsize=1)
def _vocab_short_sides():
    with (ROOT / "config" / "vocab.yaml").open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return {
        item["id"]: float(item["short_side_m"])
        for item in data.get("objects", [])
        if "short_side_m" in item
    }


def evaluate_site(cam, object_id, which="far"):
    """按某一路摄像头配置，估算指定物品在 near/far 距离的缩放后短边像素。

    cam 是 sites.yaml 里的一路字典；which 取 "near" 或 "far"。
    返回 {"px": float, "ok": bool, "distance_m": float}。
    """
    if which == "near":
        distance = cam["distance_near_m"]
    elif which == "far":
        distance = cam["distance_far_m"]
    else:
        raise ValueError("which 只能是 near 或 far")
    short_sides = _vocab_short_sides()
    if object_id not in short_sides:
        raise KeyError(f"词表中没有物品 {object_id} 的短边长度")
    height = cam.get("height")
    if height is None or float(height) <= 0:
        raise ValueError("摄像头配置缺少正数 height，不能用宽度代替")
    px = short_edge_px(
        width=cam["width"],
        imgsz=cam["imgsz"],
        short_edge_m=short_sides[object_id],
        distance_m=distance,
        fov_deg=cam["fov_deg"],
        height=float(height),
    )
    return {"px": px, "ok": px >= PASS_PX, "distance_m": distance}
