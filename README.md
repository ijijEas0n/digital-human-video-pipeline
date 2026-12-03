# 数字人口播成片流水线（Digital Human Video Pipeline）

面向保研 / 教育咨询垂类矩阵号的**竖屏数字人口播混剪批量生产体系**：基于真实主播直播转写提炼口播文案，结合近麦干声克隆 + FredTalk 清透播客母带、**4:6 固定结构稀疏对口型**、防重实拍空镜调度、竖屏品牌包装与 0 dB 无损混音避让 BGM，端到端产出可直接发布的 `1080×1920` 成片。

---

## 当前里程碑：v4 单条成片与清透播客声音标准已验收定版（2026-12-03）

经过 `v1 → v4` 迭代与实测排雷，画面结构、清透播客声音标准与混音渲染链路均已锁定：

| 指标 | v4 实测验收结果 | 说明 |
|---|---|---|
| 成片规格 | `1080×1920` / `25fps` / H.264 + AAC | `77.64s`，`41.94 MB`，音画同步差 `0.016s` |
| 音色与母带 | `baoyan_xuejie_clean_v4` + FredTalk 清透母带 | 短视频贴麦干声重克、**严禁开 `voice_modify`**、语速 `1.08–1.10x`、`-14 LUFS` |
| 混音验收 | RMS `-16.07 dB` / Peak `-0.94 dB` / `clips=0` | 修复 `render.py` 单声道转立体声 `-3dB` 衰减 bug（0dB 等增益展开）+ `-32dB` 侧链避让 BGM |
| 画面比例 | 正文 **人像 35% : 空镜 65%（≈ 4:6）** | 固定 5 锚点短露脸（开场 + 3 论点 + 收尾），16 镜全屏直切零重复，底片轮换 |
| 字幕对齐 | `faster-whisper small`（本地离线） | **~8.5s** 完成词级对齐，45 条字幕全部 ≤14 字、零重叠 |
| 对口型策略 | RunningHub LatentSync 1.6（**稀疏 5 锚点**） | 仅处理 5 个露脸窗，单条花费 **~¥0.88**；支持单段局部补丁返工（仅 **¥0.22**） |
| 本地渲染 | [pipeline/render/render.py](pipeline/render/render.py) | M5 实测 **33.9 fps**，77s 成片渲染仅需 **57s** |
| 单条直接成本 | **≈ ¥1.03 / 条** | MiniMax 配音（~¥0.15）+ RunningHub 稀疏对口型（~¥0.88）+ 本地零成本渲染 |

---

## 批量化生产怎么跑（两段式防翻车架构）

为了防止批量生产中偶发的 TTS 抽风（假音劈叉/错读数字）导致对口型返工，批量化采用**两段式门控**：

1. **Phase A（全批配音 + 自动音频体检｜10 条约 2 分钟 / ¥1.5）**：
   - 批量生成 `script.json` → 过发音词典（`985→九八五` 等）→ MiniMax + FredTalk 母带 → 离线 Whisper 回译校字 + 高频尖峰/响度自动扫描 → 人工 2 分钟快速过审声音（不满意单段秒重抽）。
2. **Phase B（无人值守防重调度 + 对口型 + 渲染｜10 条约 65 分钟 / ¥8.8）**：
   - 底片轮换（`base01~06`）+ 空镜冷却防重（`broll_usage.json`，连续 3 条不撞主镜）→ RunningHub 2 并发稀疏对口型（断点续跑 + 预算熔断）→ `render.py` 批量渲染 → 自动质检并生成一屏审片页 `batch_review.html`。

> 详细方法论、每个阶段实际运行的脚本/API/输入输出清单见：
> - **`pipeline/v4/` 使用手册与工作台对接协议**：[docs/pipeline_v4_usage.md](docs/pipeline_v4_usage.md)
> - 批量化架构与执行清单：[成片流水线规划.md](成片流水线规划.md)
> - 声音克隆、母带与混音定版标准：[docs/audio_standard.md](docs/audio_standard.md)

---

## 2D 可视化流水线工作台（`studio/`）

复用极简黑白灰 Craft 悬浮框架，将 6 步生产流水线以 **2D 点阵节点矩阵** 呈现，每个节点可点击进入右侧抽屉直接编辑、试听、换镜、单段重算和验收（所有接口统一走 `/api/video/*`，可直接并入上层主工作台）：

```bash
# 一键启动后端 (:8790) + 前端 (:5174)
bash studio/start.sh
# 打开 http://127.0.0.1:5174
```

- **2D 流水线画布**：每条视频一行，横向箭头串联 `01 选题 → 02 稿件 → 03 配音 → 04 空镜 → 05 对口型 → 06 成片`，实时展示状态、关键指标与累计费用；
- **复用素材库**：缩略图浏览与搜索，支持上传新视频/图片自动走 `deepseek-flash` 看图体检打标入库；
- **直播选题矿**：选择直播转写 `normalized.txt` 一键挖选题，勾选推入流水线。

---

## 仓库目录结构

```text
.
├── README.md                            # 项目总览与 v4 定版指标
├── 成片流水线规划.md                      # v1→v4 复盘、两段式批量化架构与实际运行清单
├── configs/
│   ├── account_baoyan.json              # 账号模板配置（底片轮换池/空镜库/BGM/4:6结构/禁词）
│   ├── script_examples.json             # 金牌口播范文库（4 篇 Few-Shot 标杆稿，可持续沉淀）
│   └── voice_preset.json                # 定版 v4 清透播客声音、母带滤镜、混音与发音规范
├── docs/
│   ├── pipeline_v4_usage.md             # v4 批量流水线使用手册与工作台 state.json 协议
│   ├── audio_standard.md                # v4 声音克隆/清透母带/0dB混音标准与排雷记录
│   ├── avatar_base_clips.md             # 数字人底片筛选与声音采集记录
│   ├── broll_library.md                 # 高校实拍 + AI 补位空镜库建设报告
│   ├── format_notes.md                  # 参考样片结构与节奏拆解
│   └── render_spec.md                   # render.py 渲染器与 timeline.json 协议说明
├── batches/
│   └── zb7_batch01/                     # 首批待产选题库与已写好的前 3 条 4:6 标准口播稿
│       ├── 选题审核表.md
│       └── 前三条口播稿审核.md
├── studio/                              # ★ 2D 节点流水线可视化工作台（FastAPI :8790 + React :5174）
│   ├── server.py                        # /api/video/* 后端服务、异步任务队列、媒体流与缩略图缓存
│   ├── start.sh                         # 一键后台启动脚本
│   └── web/                             # React 19 + Tailwind v4 Monochrome Craft 前端
├── pipeline/
│   ├── render/
│   │   └── render.py                    # 竖屏包装渲染器（已修复连续空镜透脸与单声道 -3dB bug）
│   ├── v4/                              # ★ 正式 v4 批量化 & 工作台友好状态机流水线
│   │   ├── common.py                    # 配置加载、state.json 状态机、TTS 规范化、声学体检
│   │   ├── deepseek_client.py           # DeepSeek API 客户端（全链路默认 deepseek-flash 文本+看图）
│   │   ├── step_script_gen.py           # Step 1-2：直播挖选题 + 三段式防 AI 味 4:6 出稿器
│   │   ├── step_audio.py                # Phase A：MiniMax + FredTalk 母带 + Whisper + 音频体检
│   │   ├── whisper_align.py             # 离线 faster-whisper small 词级字幕对齐 worker
│   │   ├── broll_manager.py             # 素材库整合 + deepseek-flash 看图体检入库 + 跨视频防重调度
│   │   ├── step_lipsync.py              # Phase B-1：底片轮换 + 稀疏 5 锚点对口型 + 单段补丁
│   │   ├── step_render.py               # Phase B-2：0dB 混音渲染 + 自动验收 + 12 帧接触表
│   │   ├── review_builder.py            # 生成一屏静态批量审片页 batch_review.html
│   │   ├── import_md_batch.py           # Markdown 审定稿件批量转 script.json
│   │   ├── run_one.py                   # 单条按步骤/Phase/单段补丁统一 CLI
│   │   └── run_batch.py                 # 批量两段式调度（断点续跑 + 预算熔断 + 审片页）
│   └── v3/                              # 早期单条原型脚本（留档参考）
├── scripts/
│   ├── scan_clean_segments.py           # 直播原片正脸干净片段扫描
│   └── remove_title.py                  # 底片顶部原字幕去除
└── examples/
    └── v3_sample/                       # 首条成片完整数据样本（script/timeline/verify）
```

> 注：视频底片、空镜素材库、BGM、字体、模型权重及成片 MP4 体积较大且含业务素材，均通过 `.gitignore` 排除在仓库外，存放于本地 `~/dsh_cache/` 与 `~/Desktop/数字人底片_去字/`。

---

## 本地运行依赖与密钥

- **Python 环境**：
  - 主渲染/调度环境：`~/dsh_cache/.venv`（OpenCV、Pillow、NumPy、MediaPipe 等）
  - 语音对齐环境：`~/dsh_cache/.venv_audio`（`faster-whisper`，离线加载本地 `small` 权重）
- **外部工具**：`ffmpeg` / `ffprobe`、`curl`
- **密钥配置（不入库）**：
  - `~/.config/minimax/.env` → `MINIMAX_API_KEY`
  - `~/.config/runninghub/.env` → `RUNNINGHUB_API_KEY`
  - 自动出稿将接入 DeepSeek API Key
