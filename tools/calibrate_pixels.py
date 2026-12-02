"""第 2 周实拍用的像素标定小工具。

做法：在**原图**上量出物品框（人眼按实拍画面框住物品），换算到与检测同一段等比缩放
（letterbox：等比缩到 imgsz，不拉扁）之后的短边像素，再决定是否写入 sites.yaml 的
measured_px_far。公式估算（pixel_budget）只是规划值，不能代替这里的实拍值。

用法：
  # 已有实拍图：框的四个坐标是原图像素
  python tools/calibrate_pixels.py --image 检查目录/frame.jpg --box 1200 700 1320 790 \
      --camera cam_entry --object keys

  # 从主码流抓一帧（真机现场用；先替换 sites.yaml 里的占位账号）
  python tools/calibrate_pixels.py --stream rtsp://USER:PASS@192.168.1.21:554/stream1 \
      --box 1200 700 1320 790 --camera cam_entry --object keys

  # 只有加 --write 才会写回 sites.yaml；测得 <32 时打印不通过、不写入
  ... --write

退出码：0 测量完成（--write 时已写入）；1 参数/图片/框不合法；2 测得 <32 且 --write
被拒绝写入（测量本身有效，但没有达到通过线）。
"""


import sys as _sys
from pathlib import Path as _Path
_repo = next(p for p in _Path(__file__).resolve().parents if (p / "common" / "paths.py").is_file())
if str(_repo / "common") not in _sys.path:
    _sys.path.insert(0, str(_repo / "common"))
import nodepath  # noqa: E402, F401
from paths import REPO_ROOT as _REPO_ROOT  # noqa: E402

import argparse
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = _REPO_ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pixel_budget import PASS_PX  # noqa: E402

DEFAULT_SAVE_DIR = ROOT / "data" / "acceptance" / "calibration"


def write_jpeg(path, image) -> bool:
    """用 imencode 编码后再写盘，编码失败不算保存成功。不写到 data/evidence。"""
    import cv2

    try:
        ok, buffer = cv2.imencode(".jpg", image)
    except Exception as exc:  # noqa: BLE001 - 编码失败按没保存处理
        print(f"提示：JPEG 编码失败：{path}（{exc}）")
        return False
    if not ok:
        print(f"提示：JPEG 编码失败：{path}")
        return False
    try:
        Path(path).write_bytes(buffer.tobytes())
    except OSError as exc:
        print(f"提示：写图失败：{path}（{exc}）")
        return False
    return True

BLOCK_ID = re.compile(r"^\s*-\s*id:\s*['\"]?([^'\"\s#]+)['\"]?\s*(?:#.*)?$")


def load_sites(path):
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    cams = data.get("cameras") or []
    return data, cams


def find_camera(cams, camera_id):
    for cam in cams:
        if isinstance(cam, dict) and cam.get("id") == camera_id:
            return cam
    raise SystemExit(f"错误：sites.yaml 里没有摄像头 {camera_id}")


def read_image(image_path):
    import cv2
    import numpy as np

    path = Path(image_path)
    if not path.is_file():
        raise SystemExit(f"错误：找不到图片 {path}")
    data = np.fromfile(str(path), dtype=np.uint8)  # 兼容中文路径
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise SystemExit(f"错误：无法解码图片 {path}")
    return image


def capture_frame(url):
    import cv2

    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
    capture = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    if not capture.isOpened():
        raise SystemExit(f"错误：打不开视频流 {url}（检查地址、账号与网络）")
    frame = None
    try:
        for _ in range(30):  # 摄像头首帧可能还没就绪，多抓几帧
            ok, candidate = capture.read()
            if ok and candidate is not None:
                frame = candidate
                break
    finally:
        capture.release()
    if frame is None:
        raise SystemExit(f"错误：视频流 {url} 读不到画面")
    return frame


def measure(image, box, imgsz):
    """返回 (缩放比, 原图短边, 缩放后短边, 宽高)。box 为原图坐标 x1,y1,x2,y2。"""
    height, width = image.shape[:2]
    if imgsz <= 0:
        raise SystemExit("错误：--imgsz 必须是正整数")
    x1, y1, x2, y2 = box
    if x2 <= x1 or y2 <= y1:
        raise SystemExit("错误：框的右下角必须大于左上角（坐标顺序 x1 y1 x2 y2）")
    if x1 < 0 or y1 < 0 or x2 > width or y2 > height:
        raise SystemExit(f"错误：框 {list(box)} 超出原图范围 {width}x{height}")
    box_w, box_h = x2 - x1, y2 - y1
    scale = min(imgsz / width, imgsz / height)  # 与检测 letterbox 同一段等比缩放
    native_short = min(box_w, box_h)
    return scale, native_short, native_short * scale, (width, height), (box_w, box_h)


def _camera_block(lines, camera_id):
    start = None
    for index, line in enumerate(lines):
        match = BLOCK_ID.match(line)
        if match and match.group(1) == camera_id:
            start = index
            break
    if start is None:
        raise SystemExit(f"错误：sites.yaml 文本里找不到 - id: {camera_id}")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if BLOCK_ID.match(lines[index]):
            end = index
            break
    return start, end


def _format_number(value):
    value = round(float(value), 2)
    if value.is_integer():
        return str(int(value))
    return f"{value:g}"


def write_measured_px_far(sites_path, camera_id, object_id, px, old_value):
    """只改 measured_px_far 这一小段，保留文件里的注释与其他行。"""
    path = Path(sites_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    start, end = _camera_block(lines, camera_id)

    objects_line = None
    for index in range(start, end):
        if re.match(r"^\s+objects:\s*", lines[index]):
            objects_line = index
            break
    if objects_line is None:
        raise SystemExit(f"错误：{camera_id} 这一段没有 objects 行，无法定位插入位置")
    field_indent = re.match(r"^(\s+)", lines[objects_line]).group(1)
    child_indent = field_indent + "  "

    measured_index = None
    for index in range(objects_line + 1, end):
        match = re.match(r"^(\s+)measured_px_far:\s*(?:#.*)?$", lines[index])
        if match and len(match.group(1)) == len(field_indent):
            measured_index = index
            break

    new_line = f"{child_indent}{object_id}: {_format_number(px)}"
    if measured_index is None:
        insert_at = objects_line + 1
        lines[insert_at:insert_at] = [f"{field_indent}measured_px_far:", new_line]
    else:
        replaced = False
        scan = measured_index + 1
        while scan < end:
            line = lines[scan]
            if line.strip() and not line.startswith(child_indent):
                break
            match = re.match(r"^" + re.escape(child_indent) + r"([^:\s]+):", line)
            if match and match.group(1) == object_id:
                lines[scan] = new_line
                replaced = True
                break
            scan += 1
        if not replaced:
            lines.insert(measured_index + 1, new_line)

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    _, cams = load_sites(path)
    cam = find_camera(cams, camera_id)
    measured = cam.get("measured_px_far") or {}
    stored = measured.get(object_id)
    if stored is None or abs(float(stored) - float(px)) > 1e-6:
        raise SystemExit("错误：写回后复查失败，sites.yaml 的 measured_px_far 与测得值不一致")
    return stored


def main(argv=None):
    parser = argparse.ArgumentParser(description="实拍量物品短边，换算到检测缩放后的短边像素")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", help="实拍图片路径（原图）")
    source.add_argument("--stream", help="主码流地址（rtsp://...，现场抓一帧）")
    parser.add_argument("--box", nargs=4, type=float, required=True, metavar=("X1", "Y1", "X2", "Y2"), help="原图上物品框的四个像素坐标")
    parser.add_argument("--camera", help="写入时的摄像头编号，例如 cam_entry")
    parser.add_argument("--object", dest="object_id", help="写入时的物品编号，例如 keys")
    parser.add_argument("--imgsz", type=int, default=None, help="检测输入边长；给了 --camera 时默认取该路配置")
    parser.add_argument("--sites", default=str(ROOT / "config" / "sites.yaml"), help="sites.yaml 路径")
    parser.add_argument("--write", action="store_true", help="把测得值写进 sites.yaml（默认只打印）")
    parser.add_argument("--save-dir", default=str(DEFAULT_SAVE_DIR), help="原图与缩放图的保存目录（本机检查用，不提交）")
    args = parser.parse_args(argv)

    sites_path = Path(args.sites)
    cam = None
    if args.camera:
        _, cams = load_sites(sites_path)
        cam = find_camera(cams, args.camera)

    imgsz = args.imgsz if args.imgsz is not None else (cam or {}).get("imgsz")
    if not imgsz:
        raise SystemExit("错误：没有可用的 imgsz，请给 --imgsz 或 --camera")
    imgsz = int(imgsz)

    if args.stream:
        image = capture_frame(args.stream)
        source_name = args.stream
    else:
        image = read_image(args.image)
        source_name = args.image

    scale, native_short, scaled_short, (width, height), (box_w, box_h) = measure(image, args.box, imgsz)

    save_dir = Path(args.save_dir)
    try:
        save_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"提示：保存目录不可用（{exc}），继续但不存图")
        save_dir = None
    if save_dir is not None:
        import cv2

        stem = f"{args.camera or 'calib'}_{args.object_id or 'object'}"
        original_path = save_dir / f"{stem}_original.jpg"
        if not write_jpeg(original_path, image):
            print(f"提示：原图编码或写盘失败，继续但不把这张当成已保存：{original_path}")
        else:
            print(f"原图：{original_path}")
        resized = cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))))
        x1, y1, x2, y2 = [round(value * scale) for value in args.box]
        cv2.rectangle(resized, (x1, y1), (max(x1 + 1, x2), max(y1 + 1, y2)), (0, 255, 0), 2)
        scaled_path = save_dir / f"{stem}_scaled.jpg"
        if not write_jpeg(scaled_path, resized):
            print(f"提示：缩放图编码或写盘失败，继续但不把这张当成已保存：{scaled_path}")
        else:
            print(f"缩放图（框已画）：{scaled_path}")

    print(f"来源：{source_name}")
    print(f"原图尺寸：{width}x{height}")
    print(f"物品框：{box_w:.1f}x{box_h:.1f} px（原图），短边 {native_short:.1f} px")
    print(f"缩放比：imgsz {imgsz} 与长边 {max(width, height)} 的等比缩放 = {scale:.4f}（与检测 letterbox 一致）")
    print(f"缩放后短边：{scaled_short:.1f} px（通过线 {PASS_PX} px）")

    if scaled_short >= PASS_PX:
        print(f"结论：通过（>= {PASS_PX}）")
    else:
        print(f"结论：不通过（< {PASS_PX}），这一件在最远处不够大")

    if not args.write:
        return 0
    if not (args.camera and args.object_id):
        raise SystemExit("错误：--write 需要同时给 --camera 与 --object")
    if args.object_id not in (cam.get("objects") or []):
        raise SystemExit(f"错误：{args.camera} 的 objects 名单里没有 {args.object_id}")
    if scaled_short < PASS_PX:
        print("测得值低于通过线，不写入 sites.yaml（不写通过值，也不拿公式值代替）。")
        return 2

    old = (cam.get("measured_px_far") or {}).get(args.object_id)
    print(f"写入前 measured_px_far[{args.object_id}] = {old if old is not None else '无'}")
    stored = write_measured_px_far(sites_path, args.camera, args.object_id, scaled_short, old)
    print(f"写入后 measured_px_far[{args.object_id}] = {stored}")
    print(f"已写回 {sites_path}（第 2 阶段检查会要求 >= {PASS_PX}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())