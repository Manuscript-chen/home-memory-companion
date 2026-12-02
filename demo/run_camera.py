"""单路摄像头（v2 双码流骨架）。

默认是采用方案（计划书第 8 章）：子码流一直解码，只做运动门控；触发后打开
主码流，主码流再读 3.0 秒尾巴，一次窗口至少从首帧起 4.0 秒，关窗后冷却
2.0 秒。`--single-stream` 是备用方案：只开一路（主码流）一直解码，运动不再
门控，只适合临时排查；本仓库没有在真机上验证过它。

事件时间取节点 B 的循环开始时刻 `started`，换成 Asia/Shanghai 墙上时钟、
精确到秒；同一帧里的事件共用一个时间戳。只有 placed/removed 存图，
occluded/unseparated 不存图；写图失败时事件仍然入库、证据路径留空并打日志。

开摄像头之前先过两道配置闸门：占位账号直接退出；`check_config --phase 2`
不通过（例如缺实拍有效像素）也直接退出，不打开摄像头、不加载模型。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"

import cv2
import numpy as np
import yaml

from background import create_background
from check_config import PLACEHOLDER, errors_in_config
from evidence import PHOTO_ACTIONS, save_frame
from instances import InstanceMap
from memory import apply_event, connect
from state_machine import update_tracks
from streams import MainWindow, next_delay
from trigger import Trigger

ROOT = _REPO_ROOT

try:
    from zoneinfo import ZoneInfo

    TIMEZONE = ZoneInfo("Asia/Shanghai")
except Exception:  # noqa: BLE001 - 没有 tzdata 时退回本机时区
    TIMEZONE = None


def load(name):
    with (ROOT / "config" / name).open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def wall_clock(now):
    """本机 Asia/Shanghai 墙上时钟；zoneinfo 不可用时退回本机时区。"""
    if TIMEZONE is not None:
        return datetime.fromtimestamp(float(now), TIMEZONE)
    return datetime.fromtimestamp(float(now))


def event_ts(now) -> str:
    """事件时间戳：本地 Asia/Shanghai 秒，形如 2026-11-29T02:56:00。"""
    return wall_clock(now).strftime("%Y-%m-%dT%H:%M:%S")


def letterbox_sub(frame, out_w=640, out_h=360):
    """把子码流帧等比缩到 640 宽 x 360 高的画布，不够的左右或上下补黑边。

    已经是 16:9 时缩到 640x360，不拉扁。若是 4:3，先按高度 360 缩放，
    再左右补边到宽度 640。返回 (画布, 内容左, 内容上, 内容宽, 内容高)。
    运动面积只数内容区的白点，分母用整张画布的像素数，补边不计入分子。
    """
    if frame is None or getattr(frame, "size", 0) == 0:
        return None
    height, width = frame.shape[:2]
    if width <= 0 or height <= 0:
        return None
    scale = min(out_w / width, out_h / height)
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))
    new_w = min(new_w, out_w)
    new_h = min(new_h, out_h)
    resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    if frame.ndim == 2:
        canvas = np.zeros((out_h, out_w), dtype=frame.dtype)
    else:
        canvas = np.zeros((out_h, out_w, frame.shape[2]), dtype=frame.dtype)
    x0 = (out_w - new_w) // 2
    y0 = (out_h - new_h) // 2
    canvas[y0 : y0 + new_h, x0 : x0 + new_w] = resized
    return canvas, x0, y0, new_w, new_h


class LatestFrame:
    """只保留最新帧，避免 RTSP 缓冲把动作推迟几秒。"""

    def __init__(self, url):
        self.url = url
        self.cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        self.lock = threading.Lock()
        self.frame = None
        self.alive = False
        self.stop = False
        self.reconnects = 0
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        delay = 1.0
        while not self.stop:
            ok, frame = self.cap.read()
            if not ok or frame is None:
                self.alive = False
                if self.stop:
                    break
                time.sleep(delay)
                delay = next_delay(delay)
                self.reconnects += 1
                self.cap.release()
                if self.stop:
                    break
                self.cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
                continue
            delay = 1.0
            with self.lock:
                self.frame = frame
                self.alive = True

    def read(self):
        with self.lock:
            if self.frame is None:
                return False, None
            return True, self.frame.copy()

    def close(self):
        self.stop = True
        try:
            self.cap.release()
        except Exception:
            pass


def camera_by_id(sites, camera_id):
    for cam in sites["cameras"]:
        if cam["id"] == camera_id:
            return cam
    raise SystemExit(f"sites.yaml 里没有 {camera_id}")


def prompts_for(cam, vocab):
    wanted = set(cam["objects"])
    return [item["prompt"] for item in vocab["objects"] if item["id"] in wanted]


def class_names(cam, vocab):
    wanted = set(cam["objects"])
    return [item["id"] for item in vocab["objects"] if item["id"] in wanted]


def reset_ultralytics_tracker(model):
    if getattr(model, "predictor", None) is not None:
        model.predictor = None


def boxes_to_detections(result, names):
    found = []
    boxes = result.boxes
    if boxes is None:
        return found
    ids = boxes.id
    for index, box in enumerate(boxes):
        cls_index = int(box.cls)
        if cls_index >= len(names):
            continue
        x1, y1, x2, y2 = box.xyxy[0].tolist()
        score = float(box.conf)
        center = ((x1 + x2) / 2, (y1 + y2) / 2, score)
        if ids is None:
            found.append((names[cls_index], center[0], center[1], center[2]))
        else:
            found.append((names[cls_index], center[0], center[1], center[2], int(ids[index])))
    return found


def remember(conn, evidence_dir, camera_id, slot_id, frame, events, now, instances):
    """把状态机事件写成证据文件和数据库行；instance_id 由 InstanceMap 分配。"""
    stamp = wall_clock(now)
    ts = event_ts(now)
    for object_id, action, score, track_id in events:
        instance_id = instances.get(object_id, track_id if track_id is not None else 0)
        path = ""
        if action in PHOTO_ACTIONS:
            path = save_frame(frame, evidence_dir, camera_id, object_id, instance_id, action, stamp)
            if not path:
                print(
                    f"[证据] {camera_id}/{object_id} 第 {instance_id} 件 {action} 写图失败，"
                    "事件仍入库，证据路径留空。"
                )
        event_id = apply_event(
            conn,
            ts,
            object_id,
            slot_id,
            action,
            float(score),
            camera_id,
            path,
            source="visual",
            instance_id=instance_id,
        )
        print(
            f"{ts} {object_id} 第 {instance_id} 件 {action} "
            f"分数 {score:.2f} 事件 {event_id} 照片 {path or '（无）'}"
        )


def placeholder_problems(cam):
    """占位账号不是“运行配置”，实机必须换成真实账号，所以直接退出。"""
    problems = []
    for field in ("rtsp_sub", "rtsp_main"):
        value = cam.get(field)
        if isinstance(value, str) and PLACEHOLDER in value:
            problems.append(
                f"占位账号 {PLACEHOLDER}：{cam.get('id')}/{field} 还是占位地址，"
                "实机运行前请在 config/sites.yaml 填真实账号（不要提交真实账号）"
            )
    return problems


def config_gate(cam):
    """开摄像头之前的闸门：占位账号 → phase 2 配置检查。"""
    problems = placeholder_problems(cam)
    if problems:
        print("\n".join(problems))
        raise SystemExit("占位账号，配置没有通过，不打开摄像头")
    problems = errors_in_config(ROOT, phase=2)
    if problems:
        print("\n".join(problems))
        raise SystemExit("check_config --phase 2 没有通过，不打开摄像头")


def main():
    flags = {item for item in sys.argv[1:] if item.startswith("-")}
    args = [item for item in sys.argv[1:] if not item.startswith("-")]
    camera_id = args[0] if args else "cam_entry"
    single_stream = ("--single-stream" in flags) or ("--main-always" in flags)
    kind = "knn" if "--knn" in flags else "mog2"
    if kind == "knn":
        print("备用背景：KNN。四条触发规则不变。只有空台面和手部面积分布重叠、并且反光处理之后仍然重叠，才应使用这一项。")

    sites = load("sites.yaml")
    vocab = load("vocab.yaml")
    track_cfg = load("bytetrack.yaml")
    cam = camera_by_id(sites, camera_id)
    config_gate(cam)
    names = class_names(cam, vocab)
    prompts = prompts_for(cam, vocab)
    expected_buffer = round(1.5 * cam["fps"])
    if int(track_cfg["track_buffer"]) != expected_buffer:
        print(
            f"bytetrack.yaml 的 track_buffer 是 {track_cfg['track_buffer']}，"
            f"按这一路 {cam['fps']} fps、丢失 1.5 秒应为 {expected_buffer}。"
        )
    # ByteTrack 第一阶段阈值 0.25、第二阶段下限 0.1；model.track 须传低阈值，
    # 否则 NMS 会把 0.1~0.25 的框提前滤掉，导致第二阶段低分续轨失效。
    track_low_conf = min(
        float(track_cfg.get("track_low_thresh", 0.1)),
        float(track_cfg.get("track_high_thresh", 0.25)),
    )
    # 节点 E：达不到 10 fps 时启用类别级速度兜底，并在日志写明实际帧率。
    use_category_fallback = float(cam["fps"]) < 10.0

    from ultralytics import YOLOE

    weights_file = ROOT / "models" / "yoloe-26n-seg.pt"
    if not weights_file.is_file():
        weights_file = ROOT / "yoloe-26n-seg.pt"
    if not weights_file.is_file():
        raise SystemExit("缺少 YOLOE 权重 models/yoloe-26n-seg.pt，请见 docs/weights.md")
    model = YOLOE(str(weights_file))
    try:
        model.set_classes(prompts)
    except Exception as exc:
        raise SystemExit(
            f"YOLOE 文本提示初始化失败（通常缺少离线 mobileclip2_b.ts 或 CLIP 文本编码器）：{exc}"
        ) from exc
    shown = list(model.names.values())
    if shown[: len(prompts)] != prompts:
        raise SystemExit(f"类别顺序和词表不一致：{shown[:len(prompts)]}")

    # 节点 H2：按 config/recall.yaml 总开关决定是否加载嵌入模型（开关为关时不加载）。
    try:
        import vec_memory

        if vec_memory.recall_enabled():
            vec_memory.embedder().load()
            print("向量索引已就绪（节点 H2）。")
        else:
            print("向量索引已关闭（config/recall.yaml enabled=false），不加载嵌入模型。")
    except Exception as exc:
        print(f"向量索引不可用（{exc}）。事件照常入库，召回降级为精确匹配。")

    if single_stream:
        print("备用采集：--single-stream/--main-always 只开主码流，运动不再门控；本仓库没有在真机验证过。")
        sub_reader = LatestFrame(cam["rtsp_main"])
    else:
        print("采用采集：空闲只解码子码流，触发后才连接主码流；主窗口至少 4.0 秒，尾巴 3.0 秒，冷却 2.0 秒。")
        sub_reader = LatestFrame(cam["rtsp_sub"])
    print(
        f"采用跟踪：ByteTrack（track conf={track_low_conf:.2f}，实际帧率 {cam['fps']} fps，"
        f"类别级兜底={'启用' if use_category_fallback else '关闭'}）。若本轮退回最近邻，下面会另起一行写明备用跟踪。"
    )

    background = create_background(kind)
    trigger = Trigger()
    window = MainWindow()
    tracks = []
    instances = InstanceMap()
    main_reader = None
    byte_failed = False
    conn = connect(ROOT / "data" / "memory.db")
    evidence_dir = ROOT / "data" / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    slot_id = cam["slot_id"]
    period = 1.0 / cam["fps"]
    tracker_file = str(ROOT / "config" / "bytetrack.yaml")
    announced = False
    print(f"正在读取 {camera_id}。检测输入 {cam['imgsz']}，每 {period:.1f} 秒处理一帧。")

    try:
        while True:
            started = time.time()
            ok, sub_frame = sub_reader.read()
            if not ok:
                time.sleep(0.2)
                continue
            detect_frame = None
            if single_stream:
                detect_frame = sub_frame
            else:
                boxed = letterbox_sub(sub_frame)
                if boxed is None:
                    time.sleep(0.2)
                    continue
                small, content_x, content_y, content_w, content_h = boxed
                if trigger.observe_brightness(started, float(small.mean())):
                    background = create_background(kind)
                frozen = started < trigger.freeze_until
                mask = background.apply(small, learningRate=0 if frozen else -1)
                roi = mask[content_y : content_y + content_h, content_x : content_x + content_w]
                area = float(cv2.countNonZero(roi)) / float(mask.size)
                active = False if frozen else trigger.update(started, area)
                if frozen and main_reader is not None:
                    main_reader.close()
                    main_reader = None
                    window.shut()
                    tracks.clear()
                    reset_ultralytics_tracker(model)
                read_main, started_window = window.step(started, active)
                if read_main:
                    if main_reader is None:
                        main_reader = LatestFrame(cam["rtsp_main"])
                        reset_ultralytics_tracker(model)
                        tracks.clear()
                        print(
                            f"主码流窗口开始 面积比例 {area:.4f} "
                            f"连续命中 {trigger.hits} 冻结 {frozen}"
                        )
                    ok_main, main_frame = main_reader.read()
                    if ok_main:
                        window.note_first_main(started)
                        detect_frame = main_frame
                elif main_reader is not None:
                    main_reader.close()
                    main_reader = None
                    reset_ultralytics_tracker(model)
                    tracks.clear()
                    print("主码流窗口结束")
            if detect_frame is not None:
                detections = []
                if not byte_failed:
                    try:
                        result = model.track(
                            detect_frame,
                            imgsz=cam["imgsz"],
                            conf=track_low_conf,
                            persist=True,
                            tracker=tracker_file,
                            verbose=False,
                        )[0]
                        detections = boxes_to_detections(result, names)
                    except Exception as exc:
                        byte_failed = True
                        print(f"备用跟踪：ByteTrack 不可用（{exc}）。这一路改用最近邻。")
                if byte_failed:
                    result = model.predict(
                        detect_frame, imgsz=cam["imgsz"], conf=0.25, verbose=False
                    )[0]
                    detections = boxes_to_detections(result, names)
                events = update_tracks(
                    tracks,
                    detections,
                    started,
                    detect_frame.shape[1],
                    detect_frame.shape[0],
                    category_fallback=use_category_fallback,
                )
                remember(
                    conn,
                    evidence_dir,
                    camera_id,
                    slot_id,
                    detect_frame,
                    events,
                    started,
                    instances,
                )
            time.sleep(max(0.0, period - (time.time() - started)))
    except KeyboardInterrupt:
        print("已停止")
    finally:
        sub_reader.close()
        if main_reader is not None:
            main_reader.close()
        conn.close()


if __name__ == "__main__":
    main()