# 模型权重放哪里与离线缺件清单（对应计划书附录 A）

- 核对日期：2026-12-02（Asia/Shanghai）
- 说明：所有权重与离线模型**不提交进 Git 仓库**，请放在仓库根目录的 `models/` 下并保持约定文件名，程序只认这些路径。

## 1. 日常检测要用的（节点 D，采用方案）

| 文件 | 作用 | 当前现状（2026-12-02） |
| --- | --- | --- |
| `models/yoloe-26n-seg.pt` | YOLOE-26n 文本提示权重（~11.7 MB）。`demo/run_camera.py` 读这一只 | 已有，但**缺文本编码器** |
| `models/mobileclip2_b.ts` | MobileCLIP2 文本编码器（~254 MB），第一次 `set_classes` 时用来把英文提示转成向量 | **缺件（阻塞 A3 离线前向）** |

说明与模型卡：<https://docs.ultralytics.com/models/yoloe>

在已经安装 `requirements.txt` 的虚拟环境里，于仓库根目录执行（需先有网络一次拉取并缓存）：

```bash
mkdir -p models
cd models
python -c "from ultralytics import YOLOE; YOLOE('yoloe-26n-seg.pt')"
cd ..
```

若提示文件下到了别的目录，把它移动或复制为 `models/yoloe-26n-seg.pt`；若 `set_classes` 下载的 `mobileclip2_b.ts` 落在 Ultralytics 缓存里，复制到 `models/mobileclip2_b.ts`，并在**离线条件**下实测 `YOLOE('models/yoloe-26n-seg.pt').set_classes(['keys'])` 成功。不要改名，也不要提交。

## 2. 只做闭集对照时才要的（节点 D 的备用实验）

| 文件 | 作用 |
| --- | --- |
| `models/yolo26n.pt` | 闭集微调起点（~5.5 MB）。仅 `experiments/train_closed.py` 与 `experiments/train_real.py` 使用 |

这不是每户交付时的检测器。开放词汇和闭集数字要分开记，不能合成一个准确率。

```bash
cd models
python -c "from ultralytics import YOLO; YOLO('yolo26n.pt')"
cd ..
```

## 3. 语音（节点 I，接麦克风之前准备）

- 库版本固定为 `sherpa-onnx==2.0.1`：<https://github.com/k2-fsa/sherpa-onnx/releases/tag/v2.0.1>
- 预训练模型列表：<https://k2-fsa.github.io/sherpa/onnx/pretrained_models/index.html>

按 `config/voice.yaml` 解压成下面三个目录（目录名不要改）：

| 目录 | 里面至少要有 | 当前现状（2026-12-02） |
| --- | --- | --- |
| `models/asr-paraformer-zh-en/` | `encoder.int8.onnx`、`decoder.int8.onnx`、`tokens.txt`（默认识别器，~237 MB） | 已离线加载；不支持热词偏置，合成回环仅 13/20 |
| `models/asr-zipformer-zh-14m/` | `encoder-epoch*int8.onnx`、对应 decoder 与 joiner、`tokens.txt`（~25 MB，`engine: transducer` 时才用，支持热词） | 已离线加载；声学过弱，未采用 |
| `models/tts-melo-zh_en/` | 大于 1 KB 的 `*.onnx`、`lexicon.txt`、`tokens.txt`（~177 MB；注意 133 B 占位文件不是模型） | 已离线加载并跑通 |

`config/hotwords.txt` 由 `config/vocab.yaml` 别名同步生成，不要手写第二份名单。

## 4. 向量召回（节点 H2，备用）

| 目录 | 作用 | 当前现状（2026-12-02） |
| --- | --- | --- |
| `models/bge-small-zh-v1.5/` | 中文嵌入模型 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5)（~95.8 MB），`config/recall.yaml` 的 `model_dir` 指向这里 | 已离线跑通（节点 H2） |

## 5. 当前缺失或阻塞 A3 的关键依赖汇总

| 缺失项 | 影响节点 | 现状与补齐办法 |
| --- | --- | --- |
| `models/mobileclip2_b.ts` + CLIP 文本编码依赖 | 节点 D（YOLOE `set_classes`） | 有网环境拉取并落盘到 `models/mobileclip2_b.ts`，再验证离线加载成功 |
| GPU 版 PyTorch（`+cu132` 或 `+cu128`） | 节点 D / E（10 fps 前向预算） | 开发机 GPU 为 RTX 5070 Laptop（8 GB VRAM）、驱动 573.24（CUDA 12.8），但当前虚拟环境为 Python 3.13.10 + `torch 2.15.0+cpu`（`CUDA=False`）。按 Q8 裁定，升级驱动至 ≥580 并改建 Python 3.12 + GPU torch 等待用户发话“开始” |
| 支持热词的更强离线中文 ASR Transducer | 节点 I（目标 ≥19/20） | `paraformer` 不吃热词仅 13/20，`zipformer-zh-14m` 过小；建议 Q-I-03 对照阶段补入更大规模支持热词的离线中文 transducer |
| Qwen3-VL-2B（可选核对 / 细位置提出） | 节点 B / 13.3（Q-V-02 未定） | 默认关闭，未下载；待 Q-V-02 裁定且显存实测通过后再决定是否引入 |

## 6. 自检命令（在仓库根目录执行）

```bash
python experiments/time_yoloe_imgsz.py --json
python -m voice.acceptance preflight
```

## 7. 以前提交过、现已从当前版本拿掉的文件

这些文件还留在最早那次提交的历史里（`Q4` 未定前不改写历史），克隆时仍会下载一次，但工作区里不应再出现，也不要重新 `git add`：

- `参考实现/yolo26n.pt`
- `参考实现/yoloe-26n-seg.pt`
- `参考实现/data/` 下的数据库、证据 jpg、试听 wav
- `downloads/go2rtc_win64.zip` 和 `工具/downloads/go2rtc_win64.zip`
- 全部 `__pycache__/*.pyc`
