"""YOLOE-26n 单帧前向耗时与显存自检脚本（计划书节点 D、附录 A）。

按计划书第 6 章（节点 D）要求：
1. 先执行 CUDA 自检：打印 torch 版本、CUDA 版本、是否可用、设备名；
   处理器版 torch 或 CUDA 不可用时，如实退出（退出码 2），绝不宣称检测前提已满足；
2. 核对 yoloe-26n-seg.pt 与文本提示编码器（mobileclip2_b.ts / CLIP）离线前提；
3. 用 nvidia-smi 记录驱动版本、总显存、空闲显存与加载后的剩余显存；
4. 仅测量网络前向耗时，每次预测前后调用 torch.cuda.synchronize()，输出 min / mean / max（秒），
   对照设计分配：imgsz=1280 均值 <= 0.10 s（10 fps 候选）、imgsz=640 均值 <= 0.20 s（5 fps 候选）；
5. 支持传入本机抽帧照片（--image），不入库、不上传。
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
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = _REPO_ROOT
DEFAULT_WEIGHTS = ROOT / "models" / "yoloe-26n-seg.pt"


def query_nvidia_smi() -> dict:
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,memory.total,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    if result.returncode != 0 or not result.stdout.strip():
        return {"ok": False, "error": (result.stderr or result.stdout or "").strip()}
    line = result.stdout.strip().splitlines()[0]
    parts = [p.strip() for p in line.split(",")]
    if len(parts) < 5:
        return {"ok": False, "raw": line}
    return {
        "ok": True,
        "gpu_name": parts[0],
        "driver_version": parts[1],
        "memory_total_mib": int(parts[2]),
        "memory_used_mib": int(parts[3]),
        "memory_free_mib": int(parts[4]),
    }


def cuda_self_check() -> dict:
    try:
        import torch
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"导入 torch 失败：{exc}"}
    version = str(torch.__version__)
    cuda_ver = torch.version.cuda
    available = bool(torch.cuda.is_available())
    device_name = torch.cuda.get_device_name(0) if available else None
    is_cu132 = "+cu132" in version
    return {
        "ok": available,
        "torch_version": version,
        "cuda_version": cuda_ver,
        "cuda_available": available,
        "device_name": device_name,
        "matches_cu132": is_cu132,
        "note": (
            "满足 GPU 前向前提"
            if available
            else "当前为处理器版 torch 或 CUDA 不可用（见 Q8，待驱动升级与 GPU torch 安装后复测）"
        ),
    }


def check_weights(weights_path: Path) -> dict:
    clip_candidates = [
        ROOT / "models" / "mobileclip2_b.ts",
        ROOT / "mobileclip2_b.ts",
    ]
    clip_found = next((str(p) for p in clip_candidates if p.is_file()), None)
    return {
        "yoloe_weights_path": str(weights_path),
        "yoloe_weights_exists": weights_path.is_file(),
        "yoloe_weights_bytes": weights_path.stat().st_size if weights_path.is_file() else 0,
        "mobileclip2_path": clip_found,
        "mobileclip2_exists": clip_found is not None,
    }


def benchmark_sizes(
    weights_path: Path,
    sizes: list[int],
    *,
    prompts: list[str],
    runs: int = 20,
    warmup: int = 5,
    image_path: Path | None = None,
) -> dict:
    import cv2
    import numpy as np
    import torch

    # 确保 Ultralytics 配置目录可写，不依赖受限用户目录
    os.environ.setdefault("YOLO_CONFIG_DIR", str(ROOT / "data" / "acceptance" / "ultralytics-cfg"))
    from ultralytics import YOLOE

    if image_path is not None:
        frame = cv2.imread(str(image_path))
        if frame is None:
            raise ValueError(f"无法读取测试图片：{image_path}")
        frame_kind = f"real_frame:{image_path.name}"
    else:
        frame = np.zeros((1440, 2560, 3), dtype=np.uint8)
        frame_kind = "synthetic_black_2560x1440"

    model = YOLOE(str(weights_path))
    model.set_classes(prompts)
    model.to("cuda")

    results = {}
    for imgsz in sizes:
        for _ in range(warmup):
            torch.cuda.synchronize()
            model.predict(frame, imgsz=imgsz, conf=0.25, device=0, verbose=False)
            torch.cuda.synchronize()

        latencies = []
        for _ in range(runs):
            torch.cuda.synchronize()
            t0 = time.perf_counter()
            model.predict(frame, imgsz=imgsz, conf=0.25, device=0, verbose=False)
            torch.cuda.synchronize()
            latencies.append(time.perf_counter() - t0)

        mean_s = statistics.mean(latencies)
        budget_s = 0.10 if imgsz >= 1280 else 0.20
        results[str(imgsz)] = {
            "imgsz": imgsz,
            "runs": runs,
            "min_s": round(min(latencies), 4),
            "mean_s": round(mean_s, 4),
            "max_s": round(max(latencies), 4),
            "design_budget_s": budget_s,
            "meets_forward_budget": mean_s <= budget_s,
            "note": (
                "仅覆盖网络前向，不含解码、跟踪与三路并发；不单独代表端到端帧率已达标。"
            ),
        }

    return {
        "frame_kind": frame_kind,
        "prompts": prompts,
        "vram_after_load": query_nvidia_smi(),
        "timings": results,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="YOLOE-26n 单帧前向耗时与 CUDA/显存自检。")
    parser.add_argument("--weights", default=str(DEFAULT_WEIGHTS), help="YOLOE 权重路径")
    parser.add_argument("--imgsz", type=int, nargs="+", default=[1280, 640], help="待测输入边长")
    parser.add_argument("--runs", type=int, default=20, help="每档测量次数")
    parser.add_argument("--warmup", type=int, default=5, help="热身次数")
    parser.add_argument("--image", default=None, help="可选：本机主码流抽帧照片路径（不入库）")
    parser.add_argument("--prompts", nargs="+", default=["keys"], help="文本提示词列表")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    weights = Path(args.weights)
    cuda_info = cuda_self_check()
    gpu_info = query_nvidia_smi()
    weight_info = check_weights(weights)

    payload = {
        "schema": "yoloe-timing/1",
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "cuda": cuda_info,
        "nvidia_smi_before": gpu_info,
        "weights": weight_info,
        "benchmark": None,
        "status": "not_run",
        "blocking_reasons": [],
    }

    if not cuda_info.get("cuda_available"):
        payload["blocking_reasons"].append(
            f"CUDA 不可用（torch={cuda_info.get('torch_version')}）；按节点 D 不得填写单帧耗时通过。"
        )
    if not weight_info["yoloe_weights_exists"]:
        payload["blocking_reasons"].append(f"缺少权重文件：{weights}")
    if not weight_info["mobileclip2_exists"]:
        payload["blocking_reasons"].append(
            "缺少离线文本编码权重 mobileclip2_b.ts（开放词汇 set_classes 离线前向无法运行）。"
        )

    if payload["blocking_reasons"]:
        payload["status"] = "blocked"
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("YOLOE 单帧耗时自检：前置条件未满足，未执行前向计时。")
            print(f"  torch={cuda_info.get('torch_version')} CUDA={cuda_info.get('cuda_available')}")
            if gpu_info.get("ok"):
                print(
                    f"  GPU={gpu_info['gpu_name']} 驱动={gpu_info['driver_version']} "
                    f"显存={gpu_info['memory_free_mib']}/{gpu_info['memory_total_mib']} MiB 空闲"
                )
            for reason in payload["blocking_reasons"]:
                print(f"  - 阻塞：{reason}")
        return 2

    try:
        payload["benchmark"] = benchmark_sizes(
            weights,
            args.imgsz,
            prompts=args.prompts,
            runs=args.runs,
            warmup=args.warmup,
            image_path=Path(args.image) if args.image else None,
        )
        payload["status"] = "ok"
    except Exception as exc:  # noqa: BLE001
        payload["status"] = "failed"
        payload["blocking_reasons"].append(f"前向执行失败：{exc}")
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"YOLOE 前向计时失败：{exc}")
        return 1

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("YOLOE 单帧前向耗时结果（含 torch.cuda.synchronize）：")
        for key, item in payload["benchmark"]["timings"].items():
            verdict = "满足前向预算" if item["meets_forward_budget"] else "超出前向预算"
            print(
                f"  imgsz={key}: min={item['min_s']}s mean={item['mean_s']}s "
                f"max={item['max_s']}s（预算 <= {item['design_budget_s']}s：{verdict}）"
            )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
