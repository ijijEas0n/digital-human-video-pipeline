# 数字人口播成片流水线（Digital Human Video Pipeline）

面向保研/教育咨询垂类矩阵号的**竖屏数字人口播混剪成片生产体系**：基于真实主播直播转写提炼口播文案，结合克隆人声、**4:6 固定结构稀疏对口型**、高校实拍与 AI 点缀空镜、竖屏品牌包装与自动避让 BGM，端到端产出可直接发布的 1080×1920 成片。

---

## 当前里程碑：v3 单条样片已定版验证

经过 `v1 → v2 → v3` 三轮迭代与客户实测反馈，单条成片规格与质量已跑通定版：

| 指标 | v3 实测结果 | 说明 |
|---|---|---|
| 成片规格 | `1080×1920` / `25fps` / H.264 + AAC | 77.04s，51.45 MB，音画同步差 `0.020s` |
| 配音效果 | MiniMax `speech-2.8-hd`（自然抑扬顿挫） | 移除 `calm` 锁定，按 5 段落整段生成，动态语速 `1.12–1.17`，口语数字规范化（`985→九八五`） |
| 画面比例 | 正文 **人像 35.2% : 素材 64.8%（≈ 4:6）** | 固定 5 锚点短露脸（开场 + 3 个论点 + 收尾），16 个不重复空镜（平均 `2.88s/镜`），含 2 处无正脸 AI 画面点缀 |
| 字幕对齐 | `faster-whisper small`（本地离线） | **25.95s** 完成词级对齐，45 条字幕全部 ≤14 字、零重叠 |
| 对口型策略 | RunningHub LatentSync 1.6（**稀疏 5 锚点**） | 仅处理 5 个 4.8–6.2s 露脸窗，单条花费 **¥0.884**（较全段方案省 ~50%） |
| 包装与音频 | 本地 `render.py`（11.8 fps） | 顶部两行标题、关键词高亮字幕、引导字、底部声明、连续空镜干净直切、`-29dB` 侧链自动避让 BGM、结尾圆形头像翻牌 CTA |
| 单条总成本 | **约 ¥1.0–1.2 / 条** | MiniMax 配音（~900 字符）+ RunningHub 对口型（¥0.884）+ 本地零成本渲染 |

---

## 仓库目录结构

```text
.
├── README.md                      # 项目总览
├── 成片流水线规划.md                # v1→v3 复盘 + v4 流水线化与批量化生产架构设计
├── configs/
│   └── voice_preset.json          # 定版 v3 配音参数与数字读音规范
├── docs/
│   ├── avatar_base_clips.md       # 数字人底片筛选与声音采集记录
│   ├── broll_library.md           # 高校实拍 + AI 补位空镜库建设报告
│   ├── format_notes.md            # 参考样片结构与节奏拆解
│   └── render_spec.md             # render.py 渲染器与 timeline.json 协议说明
├── pipeline/
│   ├── render/
│   │   └── render.py              # 竖屏包装渲染器（已修复连续空镜透脸问题）
│   └── v3/                        # 已验证的 v3 端到端原型脚本
│       ├── step1_tts.py           # 段落级自然配音生成
│       ├── step2_subtitles.py     # 本地 Whisper 词级字幕与分段对齐
│       ├── step4_lipsync_v3.py    # 5 锚点稀疏 LatentSync 1.6 对口型与无缝拼接
│       ├── step5_build_timeline.py# 4:6 时间线编排
│       └── step7_verify.py        # 音画/字幕/素材自动质检与 12 帧抽检图
├── scripts/
│   ├── scan_clean_segments.py     # 直播原片正脸干净片段扫描
│   └── remove_title.py            # 底片顶部原字幕去除
└── examples/
    └── v3_sample/                 # 首条成片完整数据样本（script/timeline/verify）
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
  - 后续 v4 自动文案将接入 DeepSeek API Key

---

## 下一步演进

详见 [成片流水线规划.md](成片流水线规划.md) 第二部分：**v4 流水线化与批量化产出架构设计**（配置驱动多账号、选题队列自动出稿、跨视频空镜防重调度、断点续跑批处理与审片闭环）。
