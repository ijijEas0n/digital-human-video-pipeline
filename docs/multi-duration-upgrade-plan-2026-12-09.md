# 数字人口播工作台：多档时长（短 / 中 / 长）架构升级与分期实施计划

> **文档状态**：方案待评审（尚未修改业务代码）  
> **创建日期**：2026-12-09  
> **适用代码基线**：`v1.0.1`（`v4.2` 流水线与 Studio 工作台）  
> **主发平台**：微信视频号（9:16 竖屏 `1080×1920 @ 25fps`）

---

## 一、核心共识与设计边界

经过逐分支需求对齐，本次升级的核心产品与工程共识锁定如下：

| 决策维度 | 最终锁定方案 |
| :--- | :--- |
| **1. 时长档位定位** | **短 / 中 / 长三档并存**（`short` ~75 秒 / `medium` 2–3 分钟 / `long` 4–6 分钟），由同一套数据驱动引擎按档位自适应，100% 保留并兼容现有 75 秒短片。 |
| **2. 内容供给与事实底线** | 支持**单母料深挖** + **勾选多条相关母料合写长专题**；严守「100% 忠于直播原话、绝不编造」，写稿前自动评估原话厚度，不足所选档位时主动提示降档或加选母料。 |
| **3. 画面升级路线** | **混合升级**：扩容实拍空镜库 + 启用已有画中画（`broll_pip`）+ 新增**程序化信息卡**（要点清单 / 双栏对比 / 数据冲击 / 时间轴）+ 中长片增加**顶部章节导航条**。 |
| **4. 露脸占比与控本策略** | **阶梯控比**：`short` ~38%、`medium` ~30%、`long` ~25%；全屏信息卡与全屏空镜扛非露脸大头（¥0），画中画（需计对口型）仅用于少量核心佐证段；6 分钟总直接成本压在 **~¥3.0–3.5**。 |
| **5. 竖屏版式与动态标题** | 前 **8–10 秒** 完整展示顶部两行大标题（保住首帧封面与刷流停留），随后顺滑收起为**顶部单行章节进度条**，释放更大中间视窗给人物和信息卡；严格避让微信视频号顶部/右侧/底部安全区。 |
| **6. 渲染性能与返工体验** | **按段落/章节分段并行渲染 + 片段指纹缓存**：长片首渲多核提速 3–4 倍，局部改字幕/换空镜/改卡片仅重渲命中的 15–25 秒块；取消全长 `avatar_synced.mp4` 重编码，按露脸锚点小片直读；前端支持长稿分章折叠。 |
| **7. 素材补给与兜底** | **双管齐下**：代码侧先做好「BGM 交叉淡化无缝循环」+「空镜不足时自动用信息卡/低频降级兜底不报错」；提供免费免版权素材（Pexels/Mixkit）批量抓取 + `vision-ingest` 自动筛选入库脚本，同时支持导入自有实拍。 |
| **8. 生产流程与预算闸门** | 保持极简「审稿 → 审片」两审制，默认一键跑完；点「通过并制作」前展示精确费用与耗时预估；仅当**超单条预算上限**或用户**手动勾选「先配音试听」**时，在 Phase A 配音后暂停审音。 |
| **9. 兼容性与红线保护** | 严格遵循 `AGENTS.md`：历史 75 秒 `v4.2` 任务与 `~/DigitalHumanStudio/data/` 零破坏；音频红线（`voice_modify: null`、FredTalk `-14 LUFS` 母带、`pan=stereo|c0=c0|c1=c0`、`-32dB` 侧链 BGM）严禁改动。 |

---

## 二、三档时长规格矩阵

基于当前项目实测口径（语速 `1.08–1.10x` 约 `5.5–5.8 字/秒`；MiniMax 约 `¥0.20/千字`；RunningHub LatentSync 1.6 约 `¥0.032/露脸秒`；现有母料池单条原话实测 `800–3270 字`）：

| 规格项 | `short`（现有短版） | `medium`（中视频） | `long`（深度长口播） |
| :--- | :---: | :---: | :---: |
| **目标时长** | 70–85 秒（~75s） | 120–180 秒（~150s） | 240–360 秒（~300s） |
| **有效口播字数** | 375–435 字（校验 `[340, 475]`） | 680–1020 字（校验 `[600, 1100]`） | 1350–1950 字（校验 `[1200, 2100]`） |
| **原话母料推荐厚度** | ≥ 600 字（单母料直出） | ≥ 1400 字（单厚母料或 2 母料） | ≥ 2800 字（建议 2–3 相关母料合写） |
| **章节数（`chapters`）** | 0（不启用章节条） | 3–4 章 | 4–6 章 |
| **自然段数（`paragraphs`）** | 5 段（~15s/段） | 8–11 段（~15–18s/段） | 14–20 段（~16–20s/段） |
| **句子数（`segments`）** | 14 句（兼容旧模式） | 24–32 句（~5–6s/句） | 42–58 句（~5.5–6.5s/句） |
| **数字人露脸占比** | ~38%（~28s，5 锚点） | ~30%（~45s，8–9 锚点） | ~25%（~75–90s，13–16 锚点） |
| **单次连续露脸上限** | ≤ 8 秒 | ≤ 10 秒 | ≤ 10 秒（防止 LatentSync 漂移/OOM） |
| **画中画（`avatar_pip`）** | 0（可选） | 1–2 句（含在露脸秒数内） | 2–4 句（含在露脸秒数内） |
| **程序化信息卡（`info_card`）** | 0（可选） | 3–5 句（占比 ~20%） | 8–14 句（占比 ~25%–30%） |
| **全屏实拍空镜（`broll_full`）** | 8 句 / 16 镜 | 11–16 句 / 16–24 镜 | 18–26 句 / 24–36 镜 |
| **预估直接 API 成本** | **~¥1.03** | **~¥1.65–1.95** | **~¥2.80–3.50** |
| **预估生产总耗时**（2 并发 + 并行渲染） | ~6–7 分钟 | ~10–13 分钟 | ~17–22 分钟 |
| **局部返工重渲染耗时**（命中缓存） | ~10–15 秒 | ~12–18 秒 | ~15–20 秒 |

> **关键设计原则**：所有档位均保持单句 **5–7 秒**、单段 **15–20 秒**、单次对口型切片 **≤ 10 秒** 的微观节奏，**通过动态增加章节/段落/句数来扩展时长**，绝不靠把 14 句拉长来凑时间。

---

## 三、数据契约重构：解除全链路「14 句 / 5 段」硬编码

### 3.1 现有硬编码盘点（必须全部改为数据驱动）

| 文件 | 现有写死约束 | 改造方向 |
| :--- | :--- | :--- |
| [configs/account_baoyan.json](file:///Users/eason/Documents/数字人口播探索/configs/account_baoyan.json) | 静态 `avatar_segs` / `broll_segs` / `paragraphs(1..5)` / `avatar_rotation_pairs(81–90s)` | 新增 `duration_tiers` 参数表与统一 `avatar_base_pool`（列出所有干净底片及可用区间），旧 `structure` 仅作 `v4.2` 回退默认 |
| [pipeline/v4/common.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/common.py) | `validate_script_dict` 写死 `range(1, 15)` 与 `[260, 620]` | 按 `script.duration_tier` 与 `script.paragraphs` 动态校验连续 `seg_01..seg_NN`、段落覆盖完整性与分档字数窗口 |
| [pipeline/v4/step_script_gen.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/step_script_gen.py) | 写死 14 句 / 5 段 / `[340, 475]` 字 | 按档位分流：`short` 单步直出，`medium/long` 走两阶段（大纲→分章写稿）并生成 `chapters / paragraphs / card_spec` |
| [pipeline/v4/script_rewrite.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/script_rewrite.py) | 全文改写 Prompt 写死 14 句与 `seg_01,04,07,10,13,14` | 从待改写稿件自身的 `duration_tier / paragraphs / chapters` 推导结构约束；支持**局部单章改写** |
| [pipeline/v4/step_audio.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/step_audio.py) | `profile["structure"]["paragraphs"]` 与 `force` 写死 `{1,2,3,4,5}` | 改为从 `resolve_script_structure(script, profile)` 动态读取 N 段，`force` 覆盖 `set(range(1, len(paras)+1))` |
| [pipeline/v4/broll_manager.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/broll_manager.py) | 写死 `seg_order=1..14`、`len(pool)<16`、4×4 预览网格、`video_count<11` | 动态遍历 `broll_full` 与 `avatar_pip` 段；自适应网格行列数；加入多级素材不足安全兜底 |
| [pipeline/v4/step_lipsync.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/step_lipsync.py) | 拼 81–90s 全长 `avatar_base.mp4` 并逐帧重编码全长 `avatar_synced.mp4` | 改为**按露脸锚点动态切片抽取** + 产出独立 `synced_chunks` + `avatar_chunks_manifest.json` |
| [pipeline/v4/rework_engine.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/rework_engine.py) | 写死 `1 <= para_idx <= 5`、`anchor_segs[para_idx-1]` 与 `subs[:50]` 截断 | 动态读取段落数、按段落内实际露脸句集合映射（一段可能有 0/1/2 个锚点）、按播放时间窗口截取字幕上下文 |
| [pipeline/v4/run_one.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/run_one.py) | `--patch-para` 默认 1..5 与 `anchor_segs[para_idx-1]` 一对一 | 按 `para_idx` 查找该段内全部露脸锚点并批量 patch |
| [studio/web/src/components/ScriptReviewPage.tsx](file:///Users/eason/Documents/数字人口播探索/studio/web/src/components/ScriptReviewPage.tsx) | 写死 `PARA_GROUPS = [[0,1,2],...,[12,13]]` | 从 `script.chapters` / `script.paragraphs` 动态渲染章节折叠卡片与段落分组 |

### 3.2 `script.json` v5.0 统一结构契约（向后兼容 v4.2）

新增轻量模块 `pipeline/v4/script_structure.py`，提供统一读取入口 `resolve_script_structure(script, profile)`：
- 若读到旧版无 `schema_version` / 无 `paragraphs` 的 `v4.2` 稿件，自动回退套用 `profile["structure"]` 的 14 句 / 5 段结构，**历史任务 0 迁移、0 报错**；
- 新生成稿件（含 `short / medium / long`）一律按 `v5.0` 自描述格式落盘：

```json
{
  "schema_version": "v5.0",
  "duration_tier": "medium",
  "target_duration_sec": 150,
  "structure_type": "chaptered_deep_dive",
  "title_recommended": {
    "id": "opt_1",
    "line1": "双非保研北航的路径",
    "line2": "早就和你想的不一样"
  },
  "tagline": "Baoyan / Beihang / Strategy / Cases",
  "title_hold_sec": 9.0,
  "chapters": [
    {
      "chapter_id": "ch_01",
      "label": "规则拆解",
      "title": "北航机试与材料初筛真实门槛",
      "para_ids": ["para_01", "para_02", "para_03"]
    },
    {
      "chapter_id": "ch_02",
      "label": "案例对比",
      "title": "两条准备路径的时间账",
      "para_ids": ["para_04", "para_05", "para_06"]
    }
  ],
  "paragraphs": [
    {"para_id": "para_01", "chapter_id": "ch_01", "seg_ids": ["seg_01", "seg_02", "seg_03"], "speed": 1.09},
    {"para_id": "para_02", "chapter_id": "ch_01", "seg_ids": ["seg_04", "seg_05", "seg_06"], "speed": 1.10}
  ],
  "segments": [
    {
      "id": "seg_01",
      "text": "...",
      "visual_type": "avatar",
      "broll_tags": [],
      "card_spec": null,
      "guide_text": null,
      "highlight": ["北航", "机试"],
      "est_duration_sec": 5.6
    },
    {
      "id": "seg_05",
      "text": "...",
      "visual_type": "info_card",
      "broll_tags": [],
      "card_spec": {
        "template": "compare_table",
        "kicker": "路径对比",
        "heading": "刷题派 vs 科研派",
        "columns": ["维度", "只刷题", "论文+工程"],
        "rows": [
          ["初筛通过率", "偏低", "高"],
          ["复试拷打点", "无抓手", "可围绕论文聊"]
        ]
      },
      "guide_text": null,
      "highlight": ["论文", "初筛"],
      "est_duration_sec": 6.4
    },
    {
      "id": "seg_08",
      "text": "...",
      "visual_type": "avatar_pip",
      "broll_tags": ["机房", "代码", "算法"],
      "card_spec": null,
      "guide_text": null,
      "highlight": ["上机考试"],
      "est_duration_sec": 5.8
    }
  ]
}
```

**`visual_type` 五类语义与计费属性**：
- `avatar`：数字人中景露脸（**计对口型**）
- `avatar_pip`：数字人露脸 + 底部圆角实拍画中画小窗（**计对口型** + 消耗 1 条空镜）
- `broll_full`：全屏实拍空镜（¥0 对口型，消耗 1–2 条空镜）
- `info_card`：全屏程序化信息卡（¥0 对口型，0 空镜消耗）
- `cta`：片尾抖音/视频号风格头像关注全屏页（¥0 对口型，最后 1 句固定为 `cta`）

---

## 四、各子系统技术方案

### 4.1 内容引擎：母料合并、厚度预检与两阶段防注水写稿

1. **多母料合并支持**：
   - 扩展 `job_orchestrator.py` 的 `submit_livestream_batch` 及 `POST /api/video/livestreams/create-batch`：新增 `mode: "single" | "merge_topic"` 与 `duration_tier: "short" | "medium" | "long"`。
   - 当用户勾选 2–4 个相关母料选择「合并写长专题」时，按行号合并去重所有 `line_ranges`，拼接成统一带行号的 `evidence_quotes`，并将全部源母料元数据写入 `state.json.source.mother_topics`（方便右侧「直播原话依据」分母料展示）。
2. **原话厚度预检器（`estimate_material_capacity`）**：
   - 新增 API `POST /api/video/livestreams/check-capacity`（纯本地计算，0 LLM 费用、毫秒级返回）：
     - 统计所选母料去重后的真实原话字数与独立事实要点数量；
     - 给出三级状态：`sufficient`（绿色，可直接写）、`tight`（黄色，原话偏薄，建议降一档或再勾选 1 个相关母料）、`insufficient`（红色，强提示不建议强凑长稿，仍允许用户确认覆盖或一键降档）。
3. **两阶段长稿生成管线（`medium` / `long` 专用）**：
   - **Stage 1（大纲与事实分仓）**：让 Gemini 3.7 Flash（回退 DeepSeek）先从原话抽出全部硬事实，划分 3–6 个互不重叠的 `chapters`，给每章分配专属事实锚点、设计一个 45–60 秒的「章节钩子 / 视角转折」，并决定哪些段落放 `info_card`（明确结构化数据来源，杜绝编造数字）与 `avatar_pip`。
   - **Stage 2（分章成稿与全局去重）**：按大纲逐章生成句子（每章 6–10 句，携带前章末句与已用事实清单防车轱辘），最后由 Python 规则器统一编号 `seg_01..seg_NN`、按阶梯目标比例校核露脸占比与连续露脸上限（任意连续 `avatar / avatar_pip` 不超过 2 句 / 10 秒），仅对未达标章节触发局部自动修复。

---

### 4.2 音频、BGM 无缝循环与增量 Whisper 对齐

1. **保持短段 TTS + 跨段一致性检查**：
   - 继续按 `paragraphs` 逐段调 MiniMax `speech-2.8-hd`（每段 ~15–20s / 80–120 字）+ FredTalk 清透母带（严禁 `voice_modify`）。
   - 在 `audio_qa.json` 中新增 `cross_para_consistency` 软提醒：检测相邻段 RMS 差 > `1.8 dB` 或估算字速波动 > `15%` 的段落，供审片留意。
2. **BGM 无缝交叉淡化循环（修复 96 秒断层）**：
   - 现有 `assets/render/bgm_soft.wav` 实测 `96.0s`。若直接 `-stream_loop -1`，长视频在 `96s / 192s / 288s` 会出现生硬跳拍。
   - 新增辅助函数 `prepare_seamless_bgm(bgm_path, target_dur, out_wav)`：当 `target_dur > bgm_dur - 2.0` 时，自动用 FFmpeg `acrossfade=d=2.5:c1=tri:c2=tri` 将原曲无缝拼延至 `target_dur + 3.0s`，尾部加 `1.5s` 淡出；并支持在 `bgm_pool` 中添加 3–5 分钟长曲目。
3. **Whisper 长片词级对齐优化**：
   - 保留现有按段落窗口 `SequenceMatcher` 对齐（天然零漂移）；
   - 将 `initial_prompt` 改为**分章/分段注入高亮词**（突破当前全局只取前 20 个词的截断）；
   - 局部返工重配第 `k` 段时，支持 `--only-paras k` 仅对 `tts_paras/para_0k.wav` 增量跑 Whisper 并替换该段字幕时间轴，避免 6 分钟长音频整片重转（节省 ~30 秒）。

---

### 4.3 动态底片切片与稀疏对口型重构（`step_lipsync.py`）

彻底解决「现有轮换底片总长 81–90 秒超长即崩」和「全长逐帧重编码慢且占盘」两大瓶颈：

1. **按需锚点底片调度器**：
   - `account_baoyan.json` 中增加 `avatar_base_pool`，列出 `base01~06`（总计 **329 秒** 干净段）各自的安全起止区间。
   - 对当前稿件中所有需要露脸的锚点（`visual_type in ("avatar", "avatar_pip")`），按 `run_dir.name` 确定性打乱起始底片池顺序，依次为每个锚点分配一段**长度 = `anchor_dur + 2*pad_frames` 的独立底片切片**（相邻锚点优先错开不同底片或不同时间段，单条 6 分钟仅消耗 ~90s 底片，实现 **0 重复**）。
   - 为部分中段露脸锚点标注轻量景别参数 `zoom: 1.00 | 1.07`（渲染时做微推近，打破 5 分钟同一固定景别的僵硬感）。
2. **废弃全长 `avatar_synced.mp4`，改为独立锚点清单**：
   - RunningHub 下载回来的每个 `synced_seg_XX.mp4` 直接保存在 `run_dir/avatar_chunks/` 目录，写入 `avatar_chunks_manifest.json`（含每个锚点的 `seg_id / start_sec / end_sec / f0 / f1 / zoom / src_mp4 / input_fp / consumeMoney`）。
   - **好处**：
     - 彻底消除 5 分钟 7500 帧 OpenCV 解码 + FFmpeg 重编码（省 1–2 分钟和 150MB 临时文件）；
     - 局部返工修 1 个锚点，只覆盖这 1 个 6 秒小文件，零额外拼接成本；
     - 保持向后兼容：`render.py` 同时支持旧 `timeline.avatar.video` 单文件模式与新 `timeline.avatar.chunks` 锚点清单模式。
3. **云端提交韧性与细粒度进度**：
   - 单块失败改为独立重试（最多 2 次）且**不中断其他已提交在跑的并发块**，全部收口后再汇总成功/失败项，已成功块通过 `rh_tasks.json` 持久化防重复扣费；
   - 增加 `progress_cb(done_anchors, total_anchors, seg_id)`，让工作台实时显示「正在生成人物口型（7 / 13 段）」。

---

### 4.4 微信视频号安全区版式、动态章节条与程序化信息卡

#### 4.4.1 视频号 `1080×1920` 安全区坐标规范

```text
y=0    ┌──────────────────────────────────────────┐
       │  视频号系统状态栏 / 返回 / 搜索（禁放区）  │ y=0..115
y=115  ├──────────────────────────────────────────┤
       │  [0~9s] 两行大标题 + 英文标语 (y=165~410) │
       │  [>9s]  收起为单行章节导航条   (y=138~198) │ ◄── 动态切换，释放视窗
y=215  ├────────────────────────────────────┬─────┤
       │                                    │视   │
       │  主画面 / 人物中景 /               │频   │
       │  程序化信息卡核心安全区            │号   │
       │  x: 60 ~ 948 (宽 888px)           │右   │
       │  y: 230 ~ 1345 (高 1115px)        │侧   │
       │                                    │互   │
       │  [可选] 画中画 broll_pip           │动   │ x=950..1080
       │  x: 72 ~ 936, y: 1020 ~ 1340      │区   │ (避让)
y=1360 ├────────────────────────────────────┴─────┤
       │  逐句字幕（居中 y=1440~1560，或按配置）   │
y=1600 ├──────────────────────────────────────────┤
       │  3行合规免责声明 (y=1624~1726)            │
       │  视频号底部账号/文案/进度条避让区         │ y=1660..1920
y=1920 └──────────────────────────────────────────┘
```

- **开场过渡动画（仅 `medium` / `long` 启用；`short` 保持两行标题常驻）**：
  - `0 ~ title_hold_sec`（默认取第 1 段结束或 `9.0s`，保证首帧封面极有辨识度）：显示完整两行大标题 + Tagline；
  - `title_hold_sec ~ title_hold_sec + 0.40s`：大标题轻微上移并淡出，同时顶部单行章节条淡入到位；
  - 顶部单行章节条结构：横向均分展示 3–6 个极简章节点（2–4 字，如 `01 机试门槛` · `02 路径算账` · `03 准备顺序`），当前章亮白高对比 + 亮黄 `#FFE438` 底部细进度条随时间实时推进，其余章节低饱和半透明。

#### 4.4.2 程序化信息卡引擎（`pipeline/render/info_card_renderer.py`）

严格延续深藏青 `#0E1218 / #1D2431` + 纯白 `#FFFFFF` + 亮黄 `#FFE438` + `Noto Sans CJK SC` 视觉体系（2x 超采样抗锯齿，可选叠加低透明度模糊暗化空镜做氛围底纹），首期内置 **4 套高频知识模板**：
1. **`bullet_points`（要点/步骤清单卡）**：顶部小标签 + 大标题 + 3–4 条圆角卡片，支持随句子内时间进度**逐条点亮**（当前要点亮黄左侧竖条，其余略暗）。
2. **`compare_table`（双栏对比/算账卡）**：专为保研路径对比、院校门槛对比、收益/风险算账设计，2–3 列 × 3–4 行高对比表格，关键结论格亮黄高亮。
3. **`metric_callout`（核心数字/硬规则冲击卡）**：居中超大号数字或核心结论短句（如 `机试刷掉 40%`）+ 2 行精炼事实出处说明。
4. **`timeline_steps`（时间轴/行动顺序卡）**：纵向 3–4 个时间节点胶囊 + 箭头串联，适合大二/大三规划、夏令营→预推免→九推流程。

> 信息卡采用严格字数防溢出排版（自动缩字号 + 自动折行），且 `card_spec` 在审稿页与成片返工页均支持直接编辑文字或切换模板（¥0 重渲）。

#### 4.4.3 空镜调度升级与在线补库（`broll_manager.py` + `scripts/fetch_stock_broll.py`）

- **取消固定 16 镜与 `len(pool) < 16` 报错**：改为仅对 `broll_full`（每句 1–2 镜，中长片按 `~3.5–4.5s/镜` 计算）和 `avatar_pip`（每句 1 镜）分配素材。
- **四级缺料安全兜底机制（永不崩）**：
  1. 优先从未使用且不在跨视频冷却期内的优选素材中按标签语义匹配；
  2. 若候选不足，放宽跨视频冷却惩罚（优先选冷却最早的素材）；
  3. 若单条超长视频仍不足，允许间隔 `≥ 90 秒` 后复用（视频改起始裁切偏移 `start_offset`，图片切换不同运镜方向 `kenburns_in/out / pan_left/right`）；
  4. 若某 `broll_full` 句完全无匹配且库存告急，可在 `broll` 计划阶段标记建议转 `bullet_points` 信息卡。
- **批量拉库工具 `scripts/fetch_stock_broll.py`**：
  - 支持传入 Pexels API Key（免费）及主题词清单（如 `university campus / library study / laboratory / coding / graduation / city skyline`），自动下载竖屏/高清候选并直接调用现有 `broll_manager.vision_ingest_asset`（视觉模型自动剔除西方人脸/外国地标 + 自动打中文标签 + 标准化为 `1080×1366`），把实拍库轻松扩到 **120–150+ 条**。

---

### 4.5 分段并行渲染与片段缓存架构（`pipeline/render/render.py` + `step_render.py`）

这是让 4–6 分钟视频既能**快速首渲**、又能**十几秒完成局部返工**的核心工程升级：

1. **按段落切块 + 片段指纹缓存**：
   - 将整条 `timeline.json` 按自然段落边界（精确对齐帧索引 `[start_frame, end_frame)`）划分为 `N` 个独立视频块（每块约 15–25 秒，共 375–625 帧；片尾 `cta` 单独成块）。
   - 为每一块计算确定性指纹 `chunk_fp = sha256(块内帧区间, 标题/章节条配置, 块内字幕与样式, 块内信息卡, 块内空镜路径与mtime, 块内露脸锚点路径与mtime, 免责声明)`。
   - 缓存路径：`run_dir/render_cache/chunk_{idx:02d}_{chunk_fp[:12]}.mp4`（仅保留最近 2 个版本的缓存，自动清理过期块防占盘）。
2. **多进程并行渲染 + 窗口懒加载**：
   - 未命中缓存的块提交给 `ProcessPoolExecutor(max_workers=min(4, os.cpu_count()//2))` 并行渲染（输出纯视频流 H.264 `yuv420p -crf 18 -preset medium -g 25`）。
   - 每个 Worker 进程**只打开本块 20 秒内实际用到的 2–4 个空镜和 1 个露脸锚点文件**，块结束立即 `release()`，彻底消除内存暴涨与文件句柄泄露。
   - 按现有 M5 单核 `35–42 fps` 推算，4 核并行等效速度可达 **110–140 fps**：**6 分钟（9000 帧）首渲耗时从 ~4 分钟降至 ~65–80 秒**；局部改 1 处字幕或换 1 个空镜仅重渲 1 块，**~10–15 秒即可出新版**！
3. **全片统一音频混音 + 无损封装**：
   - 所有视频块通过 `ffmpeg -f concat -safe 0 -i chunks.txt -c:v copy` 无损拼接（因为每块都在严格整数帧和关键帧对齐）；
   - 同时由 FFmpeg 对整条 `voice.wav` + 无缝 `bgm_loop.wav` 执行**单次全局混音**（保持 `pan=stereo|c0=c0|c1=c0`、`-32dB` 侧链避让、`alimiter` 等红线参数 100% 不变），与视频流一次封装输出 `final.mp4`，确保跨块边界零音频爆音、零声画漂移。
4. **验证与接触表适配**：
   - `build_contact_sheet` 按总时长自适应抽帧密度（`short` 12 帧、`medium` 16 帧、`long` 20 帧）；
   - `verify_result.json` 保留全片 15 秒滑窗响度/削波检测，并新增 `render_cache_hit_chunks / rendered_chunks` 统计与各视觉类型占比（`avatar / pip / broll / info_card`）。

---

### 4.6 返工引擎、预算预估闸门与工作台 UI

1. **返工引擎长片适配（[rework_engine.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/rework_engine.py)）**：
   - 全面改用 `resolve_script_structure()` 定位段落与锚点（支持 1..N 段、每段 0..K 个露脸锚点）；
   - 修复 `compile_natural_language_rework` 的 `subs[:50]` 截断 Bug：改为传入「全片章节目录 + 当前播放时间点前后各 25 条字幕」；
   - 新增 0 元白名单动作 `edit_info_card`（修改信息卡标题/条目文字或切换 4 套模板）。
2. **费用预估与可选审音闸门（[studio/server.py](file:///Users/eason/Documents/数字人口播探索/studio/server.py) & [job_orchestrator.py](file:///Users/eason/Documents/数字人口播探索/pipeline/v4/job_orchestrator.py)）**：
   - 新增 `GET /api/video/runs/{run_id}/estimate`：按稿件字数、露脸句预估秒数给出精准的 `est_duration_sec / est_tts_cny / est_lipsync_cny / est_total_cny / est_wall_time_min / exceeds_single_cap`。
   - `POST /api/video/runs/{run_id}/script/approve` 扩展参数 `pause_after_audio: bool = False`、`budget_confirmed: bool = False`：
     - 默认一键自动跑完；若超 `single_video_cap_cny`（默认上限调整为 `¥5.0`，可在设置页改）或用户勾选「先配音试听」，则在 `audio` 完成后停在新增状态 `audio_review_pending`；
     - 新增 `POST /api/video/runs/{run_id}/audio/confirm-continue` 放行后继续执行 `broll → lipsync → render`。
3. **工作台前端改造（`studio/web/src/`）**：
   - **`OverviewPage.tsx`（母料选题页）**：
     - 顶部/底部操作栏增加时长档位选择器（`短片 ~75s` / `中视频 2–3分` / `长口播 4–6分`）；
     - 勾选 ≥2 个母料时，出现「分别生成 N 篇」与「合并成 1 篇长专题」切换开关，并实时展示原话厚度匹配徽标（绿/黄/红）。
   - **`ScriptReviewPage.tsx`（审稿页）**：
     - 动态按 `chapters` 分组渲染可折叠章节卡片（短片无章节时保持现有 5 段扁平视图）；
     - 每句展示清晰视觉标签（`露脸` / `露脸+画中画` / `实拍空镜` / `信息卡` / `片尾CTA`），信息卡句支持原地展开编辑卡片标题与条目；
     - 「通过并制作」按钮旁展示预估时长/费用，浮层内提供轻量化勾选框「长片先配音试听」。
   - **`VideoReviewPage.tsx`（审片与返工页）**：
     - 播放器下方增加可点击跳转的章节条；
     - 制作中状态展示细粒度进度（如「口型生成 8/14 段」「分段并行渲染 6/12 块」）；
     - 若处于 `audio_review_pending`，提供分段试听音频条、单段一键重配和「确认音质，继续做口型与成片」按钮。

---

## 五、分期实施路线图

按“底座解耦 → 内容跑通 → 视觉与并行渲染 → 工作台与发布”的依赖顺序拆为 **4 个可独立测试、可随时回滚的 Phase**：

### Phase 1：数据契约解耦 + 动态底片切片 + BGM 无缝循环（核心底座，0 视觉破坏）
- **核心任务**：
  1. 新建 `pipeline/v4/script_structure.py`，兼容 `v4.2` 旧稿与 `v5.0` 动态结构；
  2. 改造 `common.py / step_audio.py / broll_manager.py / run_one.py / rework_engine.py` 解除 14 句 / 5 段 / `subs[:50]` 硬编码；
  3. 重构 `step_lipsync.py`：实现 `avatar_base_pool` 按需动态锚点切片、独立 `avatar_chunks_manifest.json` 输出与单块重试容错；`render.py` 兼容 `avatar.chunks` 读取；
  4. 实现 `prepare_seamless_bgm`（2.5s `acrossfade` 无缝延展 96s BGM）与 `whisper_align.py` 分段高亮提示词/增量段落对齐。
- **阶段验收**：
  - 既有单元测试（`tests/test_studio_phase2.py`、`tests/test_deploy_v1.py`）100% 通过；
  - 用一条现有 75s 旧任务和一条手工构造的 160s 测试 `script.json` 跑通 `--preview`（不花钱验证音频+对齐+动态底片+BGM 无缝循环+成片质检全绿）。

### Phase 2：多档写稿引擎 + 母料合并 + 厚度预检
- **核心任务**：
  1. 在 `configs/account_baoyan.json` 落地 `duration_tiers` 配置；
  2. 实现 `estimate_material_capacity` 厚度评估与多母料行号合并；
  3. 在 `step_script_gen.py` 实现 `medium / long` 两阶段写稿管线（大纲分章 + 45–60s 小钩子 + 阶梯露脸比 + 信息卡结构化数据生成 + 全局去重校验）；
  4. 升级 `script_rewrite.py` 支持动态结构全文改写与单章改写。
- **阶段验收**：
  - 用真实直播池（`主播版7`、`主播版_4`）分别跑出 1 条 `short`（~75s）、1 条 `medium`（~150s 单厚母料）、1 条 `long`（~300s 双母料合并）；
  - 人工核查零编造事实、零车轱辘重复、信息卡数据 100% 源自原话、露脸占比精确落入阶梯区间。

### Phase 3：视觉升级（动态章节条 + 4 类信息卡 + 画中画）+ 分段并行缓存渲染 + 空镜补库工具
- **核心任务**：
  1. 新建 `pipeline/render/info_card_renderer.py`，实现 4 类视频号安全区信息卡模板（2x 超采样、字数防溢出、要点逐条点亮）；
  2. 升级 `pipeline/render/render.py`：实现前 8–10 秒大标题平滑收起为顶部单行章节进度条、启用 `avatar_pip`、支持 `info_card` 轨道；
  3. 重构 `render.py` + `step_render.py` 为**段落分块 + 指纹缓存 + 多进程并行渲染 + 窗口懒加载 + 全片统一混音封装**；
  4. 完善 `broll_manager.py` 四级缺料兜底，并交付 `scripts/fetch_stock_broll.py` 批量拉取免版权素材 + `vision-ingest` 自动入库脚本。
- **阶段验收**：
  - 实测 1 条 ~3 分钟与 1 条 ~5 分钟完整成片（含实测 RunningHub 对口型），核验视频号安全区、标题收起动画、章节条推进、信息卡清晰度、音画同步（`av_diff < 0.05s`）、音频红线（`-16dB` RMS / `0 clips`）；
  - 实测首渲提速（目标 5 分钟成片首渲 ≤ 90s）与局部改 1 句字幕缓存命中重渲（目标 ≤ 20s）。

### Phase 4：工作台 UI 全量适配 + 预算/试听闸门 + 回归验收与发版
- **核心任务**：
  1. `studio/server.py` 与 `job_orchestrator.py` 接入多母料合并、`check-capacity`、`estimate`、`audio_review_pending` 可选暂停审音与锚点级进度推送；
  2. 更新 `studio/web/src/`（`OverviewPage` / `ScriptReviewPage` / `VideoReviewPage` / `SettingsView`）并构建前端 `dist/`；
  3. 补充自动化回归测试套件（覆盖 `v4.2` 兼容、三档校验、动态底片零重复、缓存命中与失效、预算暂停与续跑）；
  4. 核对 `deploy/migrate_data.py` 无损升级与 `deploy/doctor.py` 自检项，准备发版（如 `v1.1.0`）。

---

## 六、关键风险与防护清单

| 风险点 | 触发场景 | 防护与应对措施 |
| :--- | :--- | :--- |
| **长稿后半段水话/编造** | 母料薄却强选 4–6 分钟，或单次 LLM 输出过长 | 前置 `check-capacity` 强预警 + 两阶段分章写稿 + 每章显式绑定原话事实锚点 + 严禁补充原话外数字/校名 |
| **信息卡文字溢出或被视频号遮挡** | 条目过长或靠近右侧点赞栏/底部文案栏 | 严格锁定安全区 `x∈[60,948], y∈[230,1345]` + 渲染器字数硬上限与自适应缩字 + 抽帧视觉验收 |
| **分段拼接出现画面卡顿或音频爆音** | 块间时间戳舍入误差或分块混音破坏侧链 | 严格按整数帧索引切块、统一编码参数与 GOP；**音频绝不分块**，全片单次混音后再与无损拼接视频流封装 |
| **RunningHub 长任务中断重复扣费** | 5 分钟视频有 14 个锚点，中途网络波动 | 延续 `rh_tasks.json` 按 `input_fp` 幂等对账；单块失败不打断其他在跑块，断点重试 0 重复计费 |
| **分段缓存占用过多磁盘** | 多次返工留下旧渲染缓存块 | 按任务自动淘汰旧指纹块（仅保留最近 2 版），并在任务审批导出或清理时提供缓存回收 |
| **旧版 75 秒任务与客户数据兼容** | 升级后打开 `v1.0.x` 历史任务或继续返工 | `script_structure.py` 透明兼容无 `schema_version` 的旧 `script.json`；`render.py` 同时支持旧 `avatar.video` 与新 `avatar.chunks` |
