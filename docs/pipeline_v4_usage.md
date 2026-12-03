# `pipeline/v4/` 使用手册 & 工作台对接协议

> 更新时间：2026-12-03  
> 目标：既可直接在终端一键批量出片，又可直接被上层工作台（Web UI / API）按环节逐条驱动和展示。

---

## 一、核心设计：按环节解耦 + `state.json` 状态机

每条待产视频拥有独立运行目录 `runs/<batch_id>/<topic_id>/`，工作台前端只需读取目录下的 `state.json` 及各阶段产物，即可完整呈现每一条流水线的进度、预览和审核按钮：

| Step | 模块 | 输入 | 核心产物 | 人工卡点 / 工作台展示 |
| :--- | :--- | :--- | :--- | :--- |
| `script` | `import_md_batch.py`（后续接 DeepSeek 出稿） | 审定稿件 / 选题 | `script.json` | 标题、14 句 4:6 文案、合规校验结果 |
| `audio` | `step_audio.py` + `whisper_align.py` | `script.json` + `voice_preset.json` | `tts_paras/para_01~05.wav`<br>`voice.wav` / `subtitles_aligned.json`<br>`audio_qa.json` | **审音卡点**：每段在线试听、RMS/高频劈音告警、单段重抽按钮（`--reroll-para k`） |
| `broll` | `broll_manager.py` | `script.json` + `broll/index.json` + `broll_usage.json` | `broll_plan.json`<br>`broll_preview.jpg`（4×4 缩略图） | **配镜卡点**：16 镜缩略图一屏预览、可单镜换素材或一键入库新素材 |
| `lipsync` | `step_lipsync.py` | `voice.wav` + `avatar_base` 轮换池 | `avatar_base.mp4`<br>`avatar_synced.mp4`<br>`rh_summary.json` | 展示 5 锚点对口型进度与实际消费金额（支持 `--patch-seg` 单段 ¥0.22 局部返工） |
| `render` | `step_render.py` + `pipeline/render/render.py` | `timeline.json` + `avatar_synced.mp4` + `voice.wav` | `final.mp4`<br>`contact.jpg`（12 帧预览）<br>`verify_result.json` | **成片验收**：时长、体积、音画同步差、RMS/Peak/0削波、12 帧预览、一键导出 |

---

## 二、常用命令行（全链路实操）

> 统一使用主环境 Python：`PY=/Users/eason/dsh_cache/.venv/bin/python`

### 1. 整合/扩充可复用素材库（含 `deepseek-flash` 自动看图体检入库）
```bash
# 合并已质检的 Mixkit 新实拍进 broll/index.json（幂等）
$PY -m pipeline.v4.broll_manager merge-fresh

# ★ 推荐：调用 deepseek-flash 看图自动质检（过滤欧美正脸/国外地标/水印）并打中文标签入库
$PY -m pipeline.v4.broll_manager vision-ingest /path/to/raw_clip.mp4

# 或手工指定标签标准化裁切为 1080×1366 沉淀入库
$PY -m pipeline.v4.broll_manager ingest /path/to/clip.mp4 \
  --tags "实验室,科研,论文" --desc "高校实验台科研操作特写"
```

### 2. 自动挖选题 & 单步平实 Few-Shot 出稿（纯 `deepseek-flash` API，不依赖 Agent）
```bash
# Step 1：从直播转写自动分块挖观点并汇总选题表（产出 topics.json + topics_review.md）
$PY -m pipeline.v4.step_script_gen mine-topics \
  --transcript "/path/to/normalized.txt" \
  --out-dir runs/zb7_auto_topics

# Step 2：针对单个选题跑单步平实 Few-Shot 出稿（~19s / ¥0.04；禁伪口语碎句，仅在不合规时触发自动修补）
$PY -m pipeline.v4.step_script_gen write-script \
  --model deepseek-flash \
  --out-run-dir runs/zb7_batch01/topic_04 \
  --topic-brief "选题要点..." \
  --transcript "/path/to/normalized.txt" \
  --line-ranges "[[1230,1340],[2080,2110],[2425,2465]]"

# 或导入人工审核通过的 Markdown 稿件
$PY -m pipeline.v4.import_md_batch \
  --md batches/zb7_batch01/前三条口播稿审核.md \
  --out-batch runs/zb7_batch01
```

### 3. 两段式批量生产（推荐，杜绝带雷进对口型）
```bash
# 先零花费预演检查文案/字数/预估费用
$PY -m pipeline.v4.run_batch --batch-dir runs/zb7_batch01 --phase phase-a --dry-run

# Phase A：全批配音 + FredTalk 清透母带 + 离线对齐 + 音频体检 + 防重配 16 镜 + 生成审片页
$PY -m pipeline.v4.run_batch --batch-dir runs/zb7_batch01 --phase phase-a
open runs/zb7_batch01/batch_review.html

# 若某条仅第 1 段语气不满意，单段重抽（约 ¥0.03）
$PY -m pipeline.v4.step_audio --run-dir runs/zb7_batch01/topic_01 --reroll-para 1

# Phase B：声音确认无误后，全批无人值守跑底片轮换 + 稀疏对口型 + 0dB 渲染 + 更新审片页
$PY -m pipeline.v4.run_batch \
  --batch-dir runs/zb7_batch01 \
  --phase phase-b \
  --max-budget-cny 20 \
  --export-dir ~/Desktop/批量成片_zb7_batch01
```

### 4. 成片已出但想微调某一段（¥0.22 局部补丁模式）
```bash
# 只重抽第 1 段配音 + 锁定后 4 段起始帧 + 只重跑 seg_01 这 1 个对口型锚点 + 重渲染
$PY -m pipeline.v4.run_one \
  --run-dir runs/zb7_batch01/topic_01 \
  --patch-para 1
```

---

## 三、`state.json` 数据契约（供工作台读取）

```json
{
  "schema_version": "v4.1",
  "topic_id": "topic_01",
  "profile_id": "baoyan_xuejie",
  "overall_status": "waiting_review",
  "cost_cny": {
    "minimax_est": 0.12,
    "runninghub_actual": 0.88,
    "deepseek_est": 0.0,
    "total": 1.0
  },
  "steps": {
    "script":  {"status": "done", "summary": {"title": {"line1": "...", "line2": "..."}}},
    "audio":   {"status": "done", "summary": {"duration_sec": 77.6, "rms_db": -16.1, "qa_overall": "pass"}},
    "broll":   {"status": "done", "summary": {"total_shots": 16, "video_shots": 10, "photo_shots": 6}},
    "lipsync": {"status": "done", "summary": {"total_consumeMoney": 0.88}},
    "render":  {"status": "done", "summary": {"final_dur": 77.64, "final_size_mb": 41.94, "pass": true}}
  }
}
```
