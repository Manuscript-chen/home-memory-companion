"""启动前配置检查（v2，两阶段）。

第 1 阶段（默认，--phase 1）只核对当时已经能填的字段：
  - sites.yaml 必填字段、slot_id/objects、两个距离且 near < far、objects 在词表；
  - 词表中文名在叫法里、每项至少 3 条叫法、检测用名称已填写；
  - 像素公式能对 near/far 两个距离分别算出最远处短边（只是复算，不是实拍）；
  - privacy.yaml 每路的 id/physical_mask/note、房间提醒列表；
  - positions.yaml 字段、位置编号与词表一致，并与库内 positions 表对照（库还没有该表时只提示）；
  - bytetrack 换算（track_buffer = round(1.5*fps)）与跟踪取值；
  - recall.yaml 字段。
  宽度、视场角、房间名、占位 RTSP、缺少 measured_px_far 都不判失败，只打印提示。

第 2 阶段（--phase 2）在第 1 阶段基础上，要求名单内每件物品都有
measured_px_far 且 >= 32（第 2 周最远处实拍后写入）；缺失或不足判失败。

退出码：0 表示没有失败项；1 表示有失败项。--json 输出结构化结果。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import argparse
import json
import math
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import yaml

from pixel_budget import PASS_PX, short_edge_px

ROOT = _REPO_ROOT

LEVEL_PASS = "pass"
LEVEL_WARN = "warn"
LEVEL_FAIL = "fail"

PLACEHOLDER = "USER:PASS"
KNOWN_CAMERAS = ("cam_entry", "cam_coffee", "cam_dining")
CAM_REQUIRED = (
    "id",
    "slot_id",
    "area_name",
    "rtsp_sub",
    "rtsp_main",
    "width",
    "height",
    "fov_deg",
    "distance_near_m",
    "distance_far_m",
    "imgsz",
    "fps",
    "objects",
)
CAM_NUMERIC = ("width", "height", "fov_deg", "distance_near_m", "distance_far_m", "imgsz", "fps")
POSITION_FIELDS = (
    "slot_id",
    "cam_id",
    "area_name",
    "install_corner",
    "install_height_m",
    "tilt_deg",
    "coverage_note",
    "install_photo_path",
    "answer_place_name",
    "fine_location_text",
    "fine_location_confirmed_at",
    "fine_location_confirmed_by",
)
FINE_FIELDS = ("fine_location_text", "fine_location_confirmed_at", "fine_location_confirmed_by")
RECALL_FIELDS = (
    "enabled",
    "score_floor",
    "score_gap",
    "top_k",
    "model_dir",
    "embedding_dim",
    "time_lexicon",
)
RECALL_V1_HINTS = ("dim", "min_sim", "min_gap")
# v1 与 v2 共用的字段是 top_k/model_dir；下面这些只在 v2 出现，用来判断是否已迁移。
RECALL_V2_MARKERS = ("enabled", "score_floor", "score_gap", "embedding_dim", "time_lexicon")
BYTETRACK_EXPECTED = {
    "track_high_thresh": 0.25,
    "track_low_thresh": 0.1,
    "new_track_thresh": 0.25,
    "match_thresh": 0.8,
}


def _add(results, level, code, target, message):
    results.append({"level": level, "code": code, "target": str(target), "message": message})


def _num(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _load_yaml(root, name, results):
    path = Path(root) / "config" / name
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        _add(results, LEVEL_FAIL, f"CONFIG_MISSING:{name}", name, f"读不到 {path}：{exc}")
        return None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        _add(results, LEVEL_FAIL, f"CONFIG_YAML:{name}", name, f"{name} 不是合法 YAML：{exc}")
        return None
    if data is None:
        _add(results, LEVEL_FAIL, f"CONFIG_EMPTY:{name}", name, f"{name} 为空")
        return None
    return data


def run_checks(root=ROOT, phase=1, db_path=None):
    """对 root 下的 config/ 做检查，返回结果列表（level/code/target/message）。"""
    root = Path(root)
    results = []
    sites = _load_yaml(root, "sites.yaml", results)
    vocab = _load_yaml(root, "vocab.yaml", results)
    privacy = _load_yaml(root, "privacy.yaml", results)
    positions = _load_yaml(root, "positions.yaml", results)

    cams = _check_sites(sites, vocab, results, phase) if isinstance(sites, dict) else []
    if isinstance(vocab, dict):
        _check_vocab(vocab, results)
    if isinstance(privacy, dict):
        _check_privacy(privacy, cams, results)
    _check_bytetrack(root, cams, results)
    _check_recall(root, results)
    if isinstance(positions, (dict, list)):
        _check_positions(positions, cams, vocab, results, db_path, root)
    return results


def _site_vocab(vocab):
    objects = {}
    slots = {}
    if isinstance(vocab, dict):
        for item in vocab.get("objects") or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                objects[item["id"]] = item
        for item in vocab.get("slots") or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                slots[item["id"]] = item
    return objects, slots


def _check_sites(sites, vocab, results, phase):
    cameras = sites.get("cameras")
    if not isinstance(cameras, list) or not cameras:
        _add(results, LEVEL_FAIL, "SITES_STRUCTURE", "sites.yaml", "sites.yaml 缺少非空 cameras 列表")
        return []

    vocab_objects, vocab_slots = _site_vocab(vocab)
    cams = []
    seen = set()

    for index, cam in enumerate(cameras):
        label = f"cameras[{index}]"
        if not isinstance(cam, dict):
            _add(results, LEVEL_FAIL, "SITES_ENTRY", label, "这一路不是映射（键值对）")
            continue
        cid = cam.get("id")
        if not isinstance(cid, str) or not cid.strip():
            _add(results, LEVEL_FAIL, "SITES_CAM_ID", label, "缺少摄像头编号 id")
            continue
        cid = cid.strip()
        if cid in seen:
            _add(results, LEVEL_FAIL, "SITES_CAM_DUP", cid, "摄像头编号重复")
            continue
        seen.add(cid)
        cams.append(cam)

        missing = [field for field in CAM_REQUIRED if cam.get(field) in (None, "")]
        if missing:
            _add(results, LEVEL_FAIL, "SITES_FIELD", cid, f"缺少必填字段：{', '.join(missing)}")
        else:
            _add(results, LEVEL_PASS, "SITES_FIELDS", cid, "必填字段齐全（含 area_name、双 RTSP、双距离、objects 列表）")

        for field in CAM_NUMERIC:
            value = cam.get(field)
            if field in missing:
                continue
            if not _num(value):
                _add(results, LEVEL_FAIL, "SITES_NUMERIC", f"{cid}/{field}", f"{field} 必须是数字，当前是 {value!r}")
                continue
            if field == "fov_deg":
                if not 0 < float(value) < 180:
                    _add(results, LEVEL_FAIL, "SITES_NUMERIC", f"{cid}/{field}", f"fov_deg 必须在 (0, 180) 内，当前是 {value}")
                elif not 60 <= float(value) <= 70:
                    _add(results, LEVEL_WARN, "FOV_SOFT", cid, f"水平视场角 {value}° 不在建议的 60–70°（Q7 未裁定，只提示）")
            elif float(value) <= 0:
                _add(results, LEVEL_FAIL, "SITES_NUMERIC", f"{cid}/{field}", f"{field} 必须大于 0，当前是 {value}")

        width = cam.get("width")
        imgsz = cam.get("imgsz")
        if _num(width):
            if float(width) < 2560:
                _add(results, LEVEL_WARN, "WIDTH_SOFT", cid, f"主码流宽度 {width} 低于建议的 2560（Q7 未裁定，只提示）")
        if _num(width) and _num(imgsz) and float(imgsz) > float(width):
            _add(results, LEVEL_WARN, "IMGSZ_UPSCALE", cid, f"检测边长 {imgsz} 大于主码流宽度 {width}，放大不增加真实像素")

        slot = cam.get("slot_id")
        if isinstance(slot, str) and slot.strip():
            slot = slot.strip()
            if vocab_slots:
                if slot not in vocab_slots:
                    _add(results, LEVEL_FAIL, "SITES_SLOT", cid, f"slot_id {slot} 不在词表位置里")
                else:
                    _add(results, LEVEL_PASS, "SITES_SLOT", cid, f"slot_id {slot} 在词表中")

        objects = cam.get("objects")
        if not isinstance(objects, list) or not objects:
            _add(results, LEVEL_FAIL, "SITES_OBJECTS", cid, "objects 必须是非空列表")
            objects = []
        else:
            if any(not isinstance(item, str) or not item.strip() for item in objects):
                _add(results, LEVEL_FAIL, "SITES_OBJECTS", cid, "objects 里每一项都必须是非空物品编号")
                objects = [item for item in objects if isinstance(item, str) and item.strip()]
            if len(set(objects)) != len(objects):
                _add(results, LEVEL_FAIL, "SITES_OBJECTS", cid, "objects 里有重复物品")
            if objects:
                _add(results, LEVEL_PASS, "SITES_OBJECTS", cid, f"检测名单：{', '.join(objects)}")

        for object_id in objects:
            if vocab_objects and object_id not in vocab_objects:
                _add(results, LEVEL_FAIL, "SITES_OBJECT_UNKNOWN", f"{cid}/{object_id}", "物品不在词表中")
                continue
            item = vocab_objects.get(object_id, {})
            short = item.get("short_side_m")
            if not _num(short) or float(short) <= 0:
                continue  # 词表检查会报
            for which, distance_field in (("near", "distance_near_m"), ("far", "distance_far_m")):
                distance = cam.get(distance_field)
                height = cam.get("height")
                if not (
                    _num(distance)
                    and _num(width)
                    and _num(height)
                    and _num(imgsz)
                    and _num(cam.get("fov_deg"))
                ):
                    continue
                try:
                    px = short_edge_px(
                        float(width),
                        float(imgsz),
                        float(short),
                        float(distance),
                        float(cam["fov_deg"]),
                        float(height),
                    )
                except (ValueError, ZeroDivisionError) as exc:
                    _add(results, LEVEL_FAIL, "PIXEL_FORMULA", f"{cid}/{object_id}", f"{which} 距离复算失败：{exc}")
                else:
                    _add(
                        results,
                        LEVEL_PASS,
                        "PIXEL_FORMULA",
                        f"{cid}/{object_id}",
                        f"{which} 距离 {distance} m 估算缩放后短边 {px:.1f} px（填写值复算，不是实拍）",
                    )

        near = cam.get("distance_near_m")
        far = cam.get("distance_far_m")
        if _num(near) and _num(far):
            if float(near) >= float(far):
                _add(results, LEVEL_FAIL, "DISTANCE_ORDER", cid, f"distance_near_m {near} 必须小于 distance_far_m {far}")
            else:
                _add(results, LEVEL_PASS, "DISTANCE_ORDER", cid, f"最近 {near} m < 最远 {far} m")

        _check_measured(cid, cam, objects, results, phase)

        for field in ("rtsp_sub", "rtsp_main"):
            value = cam.get(field)
            if isinstance(value, str) and PLACEHOLDER in value:
                _add(results, LEVEL_WARN, "RTSP_PLACEHOLDER", f"{cid}/{field}", "仍是占位账号：演示可继续，真机运行前必须替换")

    for cid in KNOWN_CAMERAS:
        if cid not in seen:
            _add(results, LEVEL_FAIL, "SITES_MISSING_CAM", cid, "首版三路（cam_entry、cam_coffee、cam_dining）缺这一路")
    for cid in sorted(seen):
        if cid not in KNOWN_CAMERAS:
            _add(results, LEVEL_WARN, "SITES_EXTRA_CAM", cid, "多出一路；请同步 privacy.yaml 与 positions.yaml（本检查会核对）")
    return cams


def _check_measured(cid, cam, objects, results, phase):
    measured = cam.get("measured_px_far")
    if phase >= 2:
        if not isinstance(measured, dict):
            _add(results, LEVEL_FAIL, "MEASURED_MISSING", cid, "名单内每件物品都需要 measured_px_far（第 2 周最远处实拍后写入）")
            return
        for object_id in objects:
            value = measured.get(object_id)
            if not _num(value):
                _add(results, LEVEL_FAIL, "MEASURED_MISSING", f"{cid}/{object_id}", "缺少 measured_px_far 实拍值")
            elif float(value) < PASS_PX:
                _add(results, LEVEL_FAIL, "MEASURED_LOW", f"{cid}/{object_id}", f"measured_px_far={value}，低于 {PASS_PX}")
            else:
                _add(results, LEVEL_PASS, "MEASURED_OK", f"{cid}/{object_id}", f"measured_px_far={value}，达到 {PASS_PX}")
        return

    if measured is None:
        _add(results, LEVEL_PASS, "MEASURED_DEFERRED", cid, "本轮未填 measured_px_far（第 2 周实拍后写入，第 1 阶段不判失败）")
        return
    if not isinstance(measured, dict):
        _add(results, LEVEL_FAIL, "MEASURED_TYPE", cid, "measured_px_far 必须是“物品编号: 像素”的字典")
        return
    for object_id in objects:
        value = measured.get(object_id)
        if not _num(value):
            _add(results, LEVEL_WARN, "MEASURED_PENDING", f"{cid}/{object_id}", "第 1 阶段未写 measured_px_far，第 2 周实拍后补")
        elif float(value) < PASS_PX:
            _add(results, LEVEL_WARN, "MEASURED_LOW", f"{cid}/{object_id}", f"measured_px_far={value} 低于 {PASS_PX}，第 2 阶段会判失败")
        else:
            _add(results, LEVEL_PASS, "MEASURED_OK", f"{cid}/{object_id}", f"measured_px_far={value}，达到 {PASS_PX}")


def _check_vocab(vocab, results):
    for kind in ("slots", "objects"):
        items = vocab.get(kind)
        if not isinstance(items, list) or not items:
            _add(results, LEVEL_FAIL, "VOCAB_STRUCTURE", kind, f"词表缺少非空 {kind} 列表")
            continue
        seen = set()
        for index, item in enumerate(items):
            label = f"{kind}[{index}]"
            if not isinstance(item, dict):
                _add(results, LEVEL_FAIL, "VOCAB_ITEM", label, "这一项不是映射")
                continue
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id.strip():
                _add(results, LEVEL_FAIL, "VOCAB_ID", label, "缺少编号 id")
                continue
            item_id = item_id.strip()
            if item_id in seen:
                _add(results, LEVEL_FAIL, "VOCAB_DUP", item_id, "编号重复")
                continue
            seen.add(item_id)

            ok = True
            canonical = item.get("canonical_name")
            aliases = item.get("aliases")
            if not isinstance(canonical, str) or not canonical.strip():
                _add(results, LEVEL_FAIL, "VOCAB_CANONICAL", item_id, "缺少中文规范名 canonical_name")
                ok = False
            if not isinstance(aliases, list) or len(aliases) < 3:
                _add(results, LEVEL_FAIL, "VOCAB_ALIASES", item_id, "叫法 aliases 少于 3 条")
                ok = False
            else:
                clean = [alias.strip() for alias in aliases if isinstance(alias, str) and alias.strip()]
                if len(clean) != len(aliases):
                    _add(results, LEVEL_FAIL, "VOCAB_ALIASES", item_id, "叫法里混有空值或非文本")
                    ok = False
                elif isinstance(canonical, str) and canonical.strip() and canonical.strip() not in clean:
                    _add(results, LEVEL_FAIL, "VOCAB_CANONICAL", item_id, "中文规范名不在叫法 aliases 里")
                    ok = False
            if kind == "objects":
                prompt = item.get("prompt")
                if not isinstance(prompt, str) or not prompt.strip():
                    _add(results, LEVEL_FAIL, "VOCAB_PROMPT", item_id, "缺少检测用名称 prompt")
                    ok = False
                short = item.get("short_side_m")
                if not _num(short) or float(short) <= 0:
                    _add(results, LEVEL_FAIL, "VOCAB_SHORT", item_id, "缺少正的短边长度 short_side_m")
                    ok = False
            if ok:
                _add(results, LEVEL_PASS, "VOCAB_ITEM", item_id, "中文名在叫法里、叫法≥3、检测用名称已填")


def _check_privacy(privacy, cams, results):
    rooms = privacy.get("rooms_without_camera")
    if not isinstance(rooms, list):
        _add(results, LEVEL_FAIL, "PRIVACY_ROOMS", "privacy.yaml", "rooms_without_camera 必须是列表")
    else:
        missing = {"bedroom", "bathroom"} - {str(room) for room in rooms}
        if missing:
            _add(results, LEVEL_WARN, "ROOM_LIST_HINT", "privacy.yaml", f"房间提醒列表缺少 {', '.join(sorted(missing))}（只是提醒，不判失败）")
        else:
            _add(results, LEVEL_PASS, "PRIVACY_ROOMS", "privacy.yaml", "卧室、卫生间仍在房间提醒列表里（只提醒，不因房间名失败）")

    entries = privacy.get("cameras")
    if not isinstance(entries, list) or not entries:
        _add(results, LEVEL_FAIL, "PRIVACY_CAMERAS", "privacy.yaml", "privacy.yaml 缺少非空 cameras 列表")
        return
    by_id = {}
    for index, item in enumerate(entries):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip():
            _add(results, LEVEL_FAIL, "PRIVACY_ITEM", f"cameras[{index}]", "这一路缺少摄像头编号 id")
            continue
        by_id[item["id"].strip()] = item

    site_ids = [cam["id"] for cam in cams]
    missing = [cid for cid in site_ids if cid not in by_id]
    extra = sorted(set(by_id) - set(site_ids))
    if missing:
        _add(results, LEVEL_FAIL, "PRIVACY_CAMERAS", "privacy.yaml", f"这些路没有物理遮挡记录：{', '.join(missing)}")
    if extra:
        _add(results, LEVEL_FAIL, "PRIVACY_CAMERAS", "privacy.yaml", f"多写了这些路：{', '.join(extra)}")
    if not missing and not extra:
        _add(results, LEVEL_PASS, "PRIVACY_CAMERAS", "privacy.yaml", "每一路都有物理遮挡记录，且没有多写")

    for cid in site_ids:
        item = by_id.get(cid)
        if not isinstance(item, dict):
            continue
        if "physical_mask" not in item:
            _add(results, LEVEL_FAIL, "PRIVACY_MASK", cid, "缺少 physical_mask")
        elif not item["physical_mask"]:
            _add(results, LEVEL_WARN, "PRIVACY_MASK", cid, "physical_mask 为 false：运行前必须完成物理遮挡")
        else:
            _add(results, LEVEL_PASS, "PRIVACY_MASK", cid, "已记录物理遮挡")
        note = str(item.get("note") or "").strip()
        if not note:
            _add(results, LEVEL_FAIL, "PRIVACY_NOTE", cid, "缺少实际覆盖范围与遮挡做法的备注 note")
        elif "只含" in note:
            _add(results, LEVEL_WARN, "PRIVACY_NOTE_STALE", cid, "备注仍写成“只含……”，应按“一路覆盖一片区域”改写")
        else:
            _add(results, LEVEL_PASS, "PRIVACY_NOTE", cid, "备注按覆盖一片区域填写")


def _check_bytetrack(root, cams, results):
    data = _load_yaml(root, "bytetrack.yaml", results)
    if data is None:
        return
    if not isinstance(data, dict):
        _add(results, LEVEL_FAIL, "BYTETRACK_STRUCTURE", "bytetrack.yaml", "bytetrack.yaml 不是映射")
        return

    buffer = data.get("track_buffer")
    fps_values = [(cam["id"], float(cam["fps"])) for cam in cams if _num(cam.get("fps")) and float(cam["fps"]) > 0]
    for cid, fps in fps_values:
        expected = round(1.5 * fps)
        if not _num(buffer) or int(buffer) != expected:
            _add(results, LEVEL_WARN, "BYTETRACK_BUFFER", cid, f"fps={fps:g} 要求 track_buffer={expected}（round(1.5*fps)），当前是 {buffer!r}")
        else:
            _add(results, LEVEL_PASS, "BYTETRACK_BUFFER", cid, f"fps={fps:g} 对应 track_buffer={expected}")

    if data.get("fuse_score") is not False:
        _add(results, LEVEL_WARN, "BYTETRACK_FUSE", "bytetrack.yaml", f"fuse_score 应为 false，当前是 {data.get('fuse_score')!r}（视觉工程师维护，只提示）")
    else:
        _add(results, LEVEL_PASS, "BYTETRACK_FUSE", "bytetrack.yaml", "fuse_score 已关闭")

    for key, expected in BYTETRACK_EXPECTED.items():
        value = data.get(key)
        if not _num(value) or abs(float(value) - expected) > 1e-9:
            _add(results, LEVEL_WARN, "BYTETRACK_THRESHOLD", key, f"应为 {expected}，当前是 {value!r}（只提示）")
        else:
            _add(results, LEVEL_PASS, "BYTETRACK_THRESHOLD", key, f"取值为 {expected}")


def _check_recall(root, results):
    data = _load_yaml(root, "recall.yaml", results)
    if data is None:
        return
    if not isinstance(data, dict):
        _add(results, LEVEL_FAIL, "RECALL_STRUCTURE", "recall.yaml", "recall.yaml 不是映射")
        return

    markers = [field for field in RECALL_V2_MARKERS if field in data]
    if not markers:
        if any(field in data for field in RECALL_V1_HINTS):
            _add(results, LEVEL_WARN, "RECALL_V1", "recall.yaml", "仍是 v1 字段（dim/min_sim/min_gap），qa-engineer 迁移后转为硬检查；本轮只提示")
        else:
            _add(results, LEVEL_FAIL, "RECALL_UNKNOWN", "recall.yaml", "无法识别的 recall 字段")
        return

    missing = [field for field in RECALL_FIELDS if field not in data]
    if missing:
        _add(results, LEVEL_FAIL, "RECALL_FIELDS", "recall.yaml", f"已有 v2 字段，但缺少：{', '.join(missing)}")
    else:
        _add(results, LEVEL_PASS, "RECALL_FIELDS", "recall.yaml", "enabled/score_floor/score_gap/top_k/model_dir/embedding_dim/time_lexicon 齐全")

    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        _add(results, LEVEL_FAIL, "RECALL_ENABLED", "recall.yaml", "enabled 必须是 true 或 false")
    elif not enabled:
        _add(results, LEVEL_WARN, "RECALL_ENABLED", "recall.yaml", "enabled 为 false：问答走降级；附录 C 默认开")
    else:
        _add(results, LEVEL_PASS, "RECALL_ENABLED", "recall.yaml", "enabled 为 true")

    for field in ("score_floor", "score_gap"):
        if field not in data:
            continue
        value = data.get(field)
        if not _num(value) or not 0 <= float(value) <= 1:
            _add(results, LEVEL_FAIL, "RECALL_SCORE", field, f"{field} 必须是 0–1 的数字，当前是 {value!r}")
        else:
            _add(results, LEVEL_PASS, "RECALL_SCORE", field, f"{field}={value}")

    if "top_k" in data:
        top_k = data.get("top_k")
        if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k < 1:
            _add(results, LEVEL_FAIL, "RECALL_TOPK", "top_k", f"top_k 必须是正整数，当前是 {top_k!r}")
        else:
            _add(results, LEVEL_PASS, "RECALL_TOPK", "top_k", f"top_k={top_k}")

    if "model_dir" in data:
        model_dir = data.get("model_dir")
        if not isinstance(model_dir, str) or not model_dir.strip():
            _add(results, LEVEL_FAIL, "RECALL_MODEL_DIR", "model_dir", "model_dir 必须是非空路径")
        else:
            _add(results, LEVEL_PASS, "RECALL_MODEL_DIR", "model_dir", f"model_dir={model_dir}")

    if "embedding_dim" in data:
        dim = data.get("embedding_dim")
        if not isinstance(dim, int) or isinstance(dim, bool) or dim < 1:
            _add(results, LEVEL_FAIL, "RECALL_DIM", "embedding_dim", f"embedding_dim 必须是正整数，当前是 {dim!r}")
        else:
            _add(results, LEVEL_PASS, "RECALL_DIM", "embedding_dim", f"embedding_dim={dim}")

    if "time_lexicon" in data:
        lexicon = data.get("time_lexicon")
        if not isinstance(lexicon, dict) or not lexicon:
            _add(results, LEVEL_FAIL, "RECALL_TIME", "time_lexicon", "time_lexicon 必须是非空映射")
        else:
            _add(results, LEVEL_PASS, "RECALL_TIME", "time_lexicon", f"time_lexicon 共 {len(lexicon)} 个时间词")

    if not missing:
        _add(results, LEVEL_WARN, "RECALL_TEMP", "recall.yaml", "score_floor/score_gap 仍是临时初值（0.55/0.05），未按本户问句标定")


def _check_positions(raw, cams, vocab, results, db_path, root):
    entries = raw.get("positions") if isinstance(raw, dict) else raw
    if not isinstance(entries, list) or not entries:
        _add(results, LEVEL_FAIL, "POSITIONS_STRUCTURE", "positions.yaml", "positions.yaml 需要非空的 positions 列表")
        return

    vocab_objects, vocab_slots = _site_vocab(vocab)
    slot_names = {}
    for slot_id, item in vocab_slots.items():
        names = {str(name).strip() for name in [item.get("canonical_name")] + list(item.get("aliases") or []) if isinstance(name, str)}
        slot_names[slot_id] = names
    site_ids = [cam["id"] for cam in cams]
    cam_by_id = {cam["id"]: cam for cam in cams}

    seen = set()
    for index, item in enumerate(entries):
        label = f"positions[{index}]"
        if not isinstance(item, dict):
            _add(results, LEVEL_FAIL, "POSITIONS_ITEM", label, "这一项不是映射")
            continue
        missing = [field for field in POSITION_FIELDS if field not in item]
        if missing:
            _add(results, LEVEL_FAIL, "POSITIONS_FIELD", label, f"缺少字段：{', '.join(missing)}")

        slot_id = str(item.get("slot_id") or "").strip()
        if not slot_id:
            _add(results, LEVEL_FAIL, "POSITIONS_SLOT", label, "缺少 slot_id")
            continue
        if slot_id in seen:
            _add(results, LEVEL_FAIL, "POSITIONS_DUP", slot_id, "同一位置出现多行")
            continue
        seen.add(slot_id)
        if vocab_slots:
            if slot_id not in vocab_slots:
                _add(results, LEVEL_FAIL, "POSITIONS_SLOT_UNKNOWN", slot_id, "位置编号不在词表 slots 里")
            else:
                _add(results, LEVEL_PASS, "POSITIONS_SLOT", slot_id, "位置编号在词表中")

        cam_id = str(item.get("cam_id") or "").strip()
        if not cam_id:
            _add(results, LEVEL_FAIL, "POSITIONS_CAM", slot_id, "缺少 cam_id")
        elif site_ids and cam_id not in site_ids:
            _add(results, LEVEL_FAIL, "POSITIONS_CAM", slot_id, f"cam_id {cam_id} 不在 sites.yaml 里")
        else:
            _add(results, LEVEL_PASS, "POSITIONS_CAM", slot_id, f"cam_id={cam_id}")

        area = str(item.get("area_name") or "").strip()
        if not area:
            _add(results, LEVEL_FAIL, "POSITIONS_AREA", slot_id, "缺少 area_name")
        else:
            cam = cam_by_id.get(cam_id, {})
            cam_area = str(cam.get("area_name") or "").strip()
            if cam_area and cam_area != area:
                _add(results, LEVEL_WARN, "POSITIONS_AREA", slot_id, f"area_name={area} 与 sites.yaml 的 {cam_area} 不同")
            else:
                _add(results, LEVEL_PASS, "POSITIONS_AREA", slot_id, f"area_name={area}")

        answer = str(item.get("answer_place_name") or "").strip()
        if not answer:
            _add(results, LEVEL_FAIL, "POSITIONS_ANSWER", slot_id, "缺少 answer_place_name")
        elif slot_id in slot_names:
            if answer not in slot_names[slot_id]:
                _add(results, LEVEL_FAIL, "POSITIONS_ANSWER_NAME", slot_id, f"answer_place_name {answer} 不是词表里该位置的中文名或叫法")
            else:
                _add(results, LEVEL_PASS, "POSITIONS_ANSWER_NAME", slot_id, f"answer_place_name={answer}")

        fine = {field: str(item.get(field) or "").strip() for field in FINE_FIELDS}
        filled = [field for field in FINE_FIELDS if fine[field]]
        if not filled:
            _add(results, LEVEL_PASS, "POSITIONS_FINE", slot_id, "未确认细位置，三项留空（正确）")
        elif len(filled) != len(FINE_FIELDS):
            _add(results, LEVEL_FAIL, "POSITIONS_FINE", slot_id, f"细位置三项必须同时给；当前只填了 {', '.join(filled)}")
        else:
            try:
                datetime.fromisoformat(fine["fine_location_confirmed_at"].replace("Z", "+00:00"))
            except ValueError:
                _add(results, LEVEL_FAIL, "POSITIONS_FINE_TIME", slot_id, f"fine_location_confirmed_at 不是可解析的时间：{fine['fine_location_confirmed_at']!r}")
            else:
                _add(results, LEVEL_PASS, "POSITIONS_FINE", slot_id, "细位置三项齐全")

        for field, low, high in (("install_height_m", 0.1, 5.0), ("tilt_deg", 0.0, 90.0)):
            value = item.get(field)
            if value in (None, ""):
                continue
            if not _num(value):
                _add(results, LEVEL_FAIL, "POSITIONS_NUMBER", f"{slot_id}/{field}", f"{field} 必须是数字或留空，当前是 {value!r}")
            elif not low <= float(value) <= high:
                _add(results, LEVEL_WARN, "POSITIONS_RANGE", f"{slot_id}/{field}", f"{field}={value} 超出常见范围 [{low}, {high}]")

    if slot_names:
        missing = sorted(slot_id for slot_id in slot_names if slot_id not in seen)
        if missing:
            _add(results, LEVEL_WARN, "POSITIONS_COVERAGE", "positions.yaml", f"词表中的位置还没有位置信息行：{', '.join(missing)}")

    results.extend(positions_db_check(entries, db_path, root))


def _same_value(left, right):
    if _num(left) and _num(right):
        return abs(float(left) - float(right)) < 1e-9
    return str("" if left is None else left).strip() == str("" if right is None else right).strip()


def positions_db_check(entries, db_path=None, root=ROOT):
    """把位置文件与库内 positions 表对照；库不存在或还没有该表时只提示。"""
    out = []
    db = Path(db_path) if db_path else Path(root) / "data" / "memory.db"
    if not db.exists():
        _add(out, LEVEL_WARN, "POSITIONS_DB_SKIPPED", "positions", f"库文件 {db} 不存在，跳过位置文件↔库对照")
        return out
    conn = None
    try:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        found = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='positions'").fetchone()
        if not found:
            _add(out, LEVEL_WARN, "POSITIONS_DB_SKIPPED", "positions", "库中还没有 positions 表（迁移尚未执行），本轮跳过文件↔库对照")
            return out
        columns = [row[1] for row in conn.execute("PRAGMA table_info(positions)")]
        if "slot_id" not in columns:
            _add(out, LEVEL_FAIL, "POSITIONS_DB_SCHEMA", "positions", "库内 positions 表缺少 slot_id 列")
            return out
        db_rows = [dict(zip(columns, row)) for row in conn.execute("SELECT * FROM positions")]
    except sqlite3.Error as exc:
        _add(out, LEVEL_WARN, "POSITIONS_DB_SKIPPED", "positions", f"读库失败，跳过位置文件↔库对照：{exc}")
        return out
    finally:
        if conn is not None:
            conn.close()

    file_rows = {
        str(item.get("slot_id")).strip(): item
        for item in entries
        if isinstance(item, dict) and str(item.get("slot_id") or "").strip()
    }
    db_map = {str(row.get("slot_id") or "").strip(): row for row in db_rows}

    for slot_id in sorted(set(file_rows) - set(db_map)):
        _add(out, LEVEL_FAIL, "POSITIONS_DB_MISMATCH", slot_id, "位置文件有这一行、库中没有（需先按文件写库）")
    for slot_id in sorted(set(db_map) - set(file_rows)):
        _add(out, LEVEL_FAIL, "POSITIONS_DB_MISMATCH", slot_id, "库中有这一行、位置文件没有（不得默默覆盖）")

    for slot_id in sorted(set(file_rows) & set(db_map)):
        diffs = [
            field
            for field in POSITION_FIELDS
            if field in columns and not _same_value(file_rows[slot_id].get(field), db_map[slot_id].get(field))
        ]
        if diffs:
            _add(out, LEVEL_FAIL, "POSITIONS_DB_MISMATCH", slot_id, f"文件与库字段不一致：{', '.join(diffs)}")
        else:
            _add(out, LEVEL_PASS, "POSITIONS_DB", slot_id, "文件与库字段一致")
    return out


def count_levels(results):
    counts = {LEVEL_PASS: 0, LEVEL_WARN: 0, LEVEL_FAIL: 0}
    for item in results:
        counts[item["level"]] += 1
    return counts


def errors_in_config(root=ROOT, phase=1):
    """兼容旧调用：只返回失败项的说明。"""
    return [item["message"] for item in run_checks(root, phase) if item["level"] == LEVEL_FAIL]


def main(argv=None):
    parser = argparse.ArgumentParser(description="启动前配置检查（v2 两阶段）")
    parser.add_argument("--phase", type=int, choices=(1, 2), default=1, help="1=第 1 周；2=第 2 周实拍后（默认 1）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument("--db", default=None, help="位置库路径，默认 data/memory.db（只读对照）")
    args = parser.parse_args(argv)

    results = run_checks(ROOT, args.phase, args.db)
    counts = count_levels(results)
    ok = counts[LEVEL_FAIL] == 0

    if args.json:
        payload = {"ok": ok, "phase": args.phase, "counts": counts, "results": results}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    labels = {LEVEL_PASS: "通过", LEVEL_WARN: "提示", LEVEL_FAIL: "失败"}
    print(f"启动前检查（第 {args.phase} 阶段）")
    for item in results:
        print(f"[{labels[item['level']]}] {item['code']} {item['target']}: {item['message']}")
    print(f"通过 {counts[LEVEL_PASS]} 项，提示 {counts[LEVEL_WARN]} 项，失败 {counts[LEVEL_FAIL]} 项")
    if ok:
        print("配置检查通过。")
        if args.phase == 1:
            print("第 1 阶段：距离与像素仍是填写值复算，没有实拍；真机运行前须通过 --phase 2。")
    else:
        print("配置检查未通过：先处理失败项，再启动摄像头。")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())