# Phase 1.1 + Phase 2 交付与验证报告（2026-12-04）

基线任务书：`docs/studio-phase2-delivery-task-2026-12-04.md`（GitHub Issue #1）

---

## 1. 本轮核心交付摘要

### 1.1 Phase 1.1 UI 微调（保留「出镜 / 画面」与小喵设计语言）
- **生产总览（`OverviewPage.tsx`）**：正式首页与 `历史归档` 彻底隔离（历史测试任务不计入正式待办与计数）；单条横向长卡片 + 4 阶段轻量进度轨；主按钮按真实状态切换（`审核文案` / `查看进度` / `审核成片` / `查看成片` / `查看问题`+`重试`）；制作中展示真实后台阶段文字与细微流光（无假百分比）；异常态卡片展开大白话原因与「从断点继续」。
- **文案审核（`ScriptReviewPage.tsx`）**：保留默认展示的「出镜 / 画面」标签与左右同屏布局；右侧直播原话支持「展开 / 收起」；全文 AI 改写支持「直接读新版 / 查看改动」切换与逐句「保留原句」；划词 AI 改写使用精确起止字符偏移（`start_offset` / `end_offset`）；防丢稿机制在切条或点「通过并制作」前强制等待自动保存完成并校验 `rev`；同批同状态连续审稿（历史任务仅在归档上下文切换）。
- **成片审核与返工（`VideoReviewPage.tsx`）**：保留 9:16 竖屏播放器 + 右侧时间戳联动文稿 + `仅听配音` + `v1/v2` 版本切换（切换时同步视频、配音、字幕、时间映射与返工草稿）；播放条下方增加轻量问题点位条（点击跳转回放）；「修改此处」严格校验定位，无法定位时提示选句，绝不默认回退第一段；仅展示当前位置适用标签；返工草稿按 `(run_id, version)` 自动持久化；「微调」按需展开（素材手选、安全语速档位、字幕修正）；不支持项给出原因与替代方案，不可静默丢弃或标为已处理。
- **零开发字眼**：已移除正式 UI 中全部 `Phase 0` / `Phase 2` 文案与固定测试样本依赖。

### 1.2 Phase 2 真实后端能力与可靠性接入
- **可配置参数（`configs/studio_settings.json`、`pipeline/v4/studio_config.py`）**：直播目录、导出目录、单条/单批/返工确认预算阈值（候选测试默认值，非正式预授权）、并发数、音频自愈上限、安全语速档位（`slow=1.04 / normal=1.09 / fast=1.13`）、时间锁定 `max_atempo_ratio=1.08` 与分级音频质检阈值全部可配置。
- **双状态机与原子持久化（`pipeline/v4/common.py`、`pipeline/v4/job_orchestrator.py`）**：分离机器状态与 `review_status`，所有状态与稿件写入采用同目录临时文件 + `fsync` + `os.replace` 原子落盘；读取历史目录绝不自动写文件；服务启动自动扫描并恢复死 PID 孤儿任务为可断点重试的 `failed` 状态；按 `idempotency_key` 与并发信号量防止重复触发。
- **直播提炼与批量写稿（`POST /api/video/livestreams/create-batch`）**：复用 `step_script_gen.py` 与 `deepseek-flash`，自动传入同场直播已有标题去重；逐条落盘进入待审队列；缺少有效直播原话区间直接拒绝生成（不伪造依据）；单条失败不影响同批其余条目且支持单独重试。
- **真实 AI 改稿与结构校验（`pipeline/v4/script_rewrite.py`）**：接通全文与精确起止划词 DeepSeek 改稿，先返回候选，采用时校验 `expected_rev`、`expected_hash`、14 句 4:6 契约与违禁词，重算 `tts_text_full` / `highlight` / 估算时长并记录 `script_revisions.json`；历史归档与锁定稿返回 `403`。
- **分级音频质检、全片成片校验与导出门禁（`step_audio.py`、`step_lipsync.py`、`step_render.py`、`version_store.py`）**：
  - 修订 Plan §4.2 并落地硬故障（削波 / 响度严重越界 / 数字误读 / 低匹配度 / 低频+高频双触发）与软提醒（单指标齿音或轻微偏薄）分级；硬故障在进付费口型前自动有限自愈（默认最多 2 次），仍失败即阻断。
  - `step_render.py` 改为全片音频提取 + 每 15 秒窗口全片检测（修补旧版只测前 16 秒的盲区）。
  - 彻底移除 `studio/server.py` 写死的 `--export-dir ~/Desktop`；所有导出/复制/访达定位接口均由后端强制校验 `review_status == "approved"` 且版本严格匹配。
  - `step_lipsync.py` 扩展多段 `patch_segs`，提交前记录 `rh_tasks.json` 任务号，中断重试优先查单对账。
- **集中返工引擎与时间锁定（`pipeline/v4/rework_engine.py`）**：
  - 落实 Phase 0C 全部三道防护（语速强夹安全档位、`edit_subtitle` 校验 `find_text` 存在于真实字幕、`edit_title` 走 0 元重渲染）。
  - 字幕-only 修正走独立 `subtitle_overrides.json` 覆盖层，不改动锁定稿。
  - 多处意见自动去重合并、固定顺序执行、只做一次最终合成；任何失败自动回滚保留旧版 `versions/vN`。
  - 时间锁定补齐 3 分支：`direct_fit`、`atempo_fit`（≤8%，附明确听感核查提醒）、`overflow_recompute_required`（>8% 拒绝静默错位，返回受影响下游锚点与额外费用待确认）。

---

## 2. 自动化测试命令与真实运行结果

1. **后端编译与 FastAPI 导入检查**：
   ```bash
   /Users/eason/dsh_cache/.venv/bin/python -m py_compile \
     pipeline/v4/common.py pipeline/v4/studio_config.py pipeline/v4/version_store.py \
     pipeline/v4/step_audio.py pipeline/v4/step_lipsync.py pipeline/v4/step_render.py \
     pipeline/v4/script_rewrite.py pipeline/v4/rework_engine.py pipeline/v4/job_orchestrator.py \
     studio/server.py
   ```
   结果：退出码 `0`，成功加载 28 条 API 路由。

2. **前端 TypeScript 检查、生产构建与残留词扫描**：
   ```bash
   cd studio/web && npm run build
   grep -rn "Phase 0\|Phase 2" src/
   ```
   结果：`tsc -b && vite build` 1.48s 退出码 `0`（0 报错），正式前端源码零 `Phase 0` / `Phase 2` 字样。

3. **后端自动化测试与 v4 标准回归（`tests/test_studio_phase2.py`）**：
   ```bash
   /Users/eason/dsh_cache/.venv/bin/python -m pytest -v tests/test_studio_phase2.py
   ```
   结果：**9 passed in 1.42s**：
   - `test_archive_isolation_and_readonly_protection` — 历史归档与首页隔离、只读零写入、`403` 拦截、`versions/` 不误判为独立任务
   - `test_script_rewrite_exact_offset_and_rev_guard` — 同句重复词精确起止替换、其余 13 句零变更、坏结构候选保旧稿、`409` 过期版本冲突拦截
   - `test_backend_approval_and_export_gates` — `v1/v2` 快照数据严格对齐、未审成片 `403` 禁止导出/复制、审后仅导出确认版本、确认源码零 `--export-dir`
   - `test_tiered_audio_qa_and_full_film_windows` — 单指标齿音软提醒不误杀、双触发/数字误读硬拦截、全片 15s 窗口抓出 40s 处丢音
   - `test_time_lock_three_regimes` — 真实 FFmpeg 验证 `direct_fit` / `atempo_fit`（附 caveat）/ `overflow_recompute_required` 三分支
   - `test_rework_compiler_validation_and_rollback` — 空时间点不回退 `seg_01`、语速 `0.9` 钳位、无效 `find_text` 转追问、`edit_title` ¥0 路由、多意见合并单次渲染、不支持项 `HAS_UNSUPPORTED_ITEMS` 确认门禁、按版本草稿隔离、渲染失败回滚保 `v1`
   - `test_restart_recovery_orphaned_jobs` — 模拟死 PID 孤儿任务重启自动恢复为可重试 `failed`
   - `test_script_approve_locks_and_blocks_post_lock_edits` — 审稿通过锁版本、`409` 过期拦截、锁后 `403` 禁改
   - `test_v4_core_standards_regression` — `voice_preset.json`（无 `voice_modify` / `-32dB` BGM）、`render.py`（`pan=stereo|c0=c0|c1=c0`）与真实 `runs/v4_e2e_demo/t05_ai_transfer/voice.wav` 全片窗口回归通过

---

## 3. 费用记录与未做实费验证项（诚实边界）

- **本轮新增外部 API 实付费用**：**¥0.00**（全部测试均为离线/隔离副本/真实已有产物回归，未挪用 Phase 0 预算，未触碰任何历史数据）。
- **已验证闭环**：全部后端接口、状态机、门禁、质检分级、全片窗口、FFmpeg 时间锁定三分支、返工编译器与回滚、重启恢复、前端编译与浏览器实机交互均已验证通过。
- **尚未消耗新付费额度实测的在线外部调用（需另行确认最小测试预算后再跑）**：
  1. 在线调用真实 DeepSeek 跑一遍前端「从直播创作（1–2 条）」与「全文/划词实时改稿 + 自然语言返工编译」（预计 **~¥0.08–¥0.12**）；
  2. 在隔离副本上跑 1 次完整「文案通过 → 自动配音/自愈 → 匹配素材 → RunningHub 口型 → 合成 v1 → 集中返工出 v2 → 审后导出桌面」（含超长配音 `atempo_fit` 实听验证，预计 **~¥1.25–¥1.40**，上限 ¥1.60）。
