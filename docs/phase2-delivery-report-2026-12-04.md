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

## 3. 真机端到端闭环实测记录（2026-12-05 补测完成）

按用户授权的最小实测方案，在真实本地工作台服务（`http://127.0.0.1:5174` / `:8790`）上完整跑通了从直播提炼到 `v2` 审后导出桌面的真实全链路：

1. **去水写稿引擎升级（`atlascloud:google/gemini-3.7-flash`）**：
   - 同题盲测对比了 DeepSeek Flash、DeepSeek v4-pro 与 Atlas Cloud 多款旗舰模型（`gpt-6.2-sol`、`gemini-3.7-flash`、`gemini-3.8-flash`、`gemini-3.1-pro-preview`、`claude-sonnet-5.5-aws`），按用户最终选定接入 `google/gemini-3.7-flash`（5 折约 ¥0.085/篇，28 秒，无 Atlas key 自动回退 DeepSeek）；
   - 落地「先抽直播硬事实 + 自适应骨架（不硬套三件事）+ 零车轱辘 + 严禁补充原话外阶段/院校层级」Prompt，并清理 `script_examples.json` 误带的「保研辅导」；
   - 顺带抓出并修复了真实线上问题：`mine_topics_from_transcript` 分块扫描直播时 `max_tokens=3000` 被 `deepseek-flash` 推理 token 耗尽及裸数组与 `json_object` 冲突的问题（已升级为 JSON 对象 + `max_tokens=8192/12288`）。
2. **直播提炼与真实 AI 改稿实测**：
   - `POST /api/video/livestreams/create-batch`（`主播版7`，1 条）105.3s 完成，产出新选题《保研不按排名挑名校 / 双非冲985的核心信息差》（4 处真实直播原话摘录，`anti_water_fact_adaptive_v4_2`）；
   - 划词精确偏移 AI 改稿 `0.5s / ¥0.0026`（其余 13 句零改动，`rev 1→2`）；全文 AI 改稿 `30.1s / 0 校验错误`；人工微调保存为 `rev=3`。
3. **审稿门禁 #1 与自动出片 `v1`**：
   - 过期 `rev=1` 审批被后端 `409` 拦截；锁定 `rev=3` 后编辑立即被 `403` 拦截；
   - 后台自动串行完成配音与分级质检（`audio_qa=soft_warn, hard=0, soft=2, RMS=-15.24dB` —— 真实印证软提醒不误杀）→ 实拍配镜 → RunningHub 5 锚点对口型（实扣 **¥0.878**）→ 全片 6 窗口合成校验（`pass=True, RMS=-15.26dB, clips=0, av_diff=0.026s, 51.83MB`）；
   - 核查桌面 **零自动导出**，未审复制成品被后端 `403` 拦截。
4. **自然语言编译、不支持项门禁与单次合成返工 `v2`**：
   - 真实调用 `POST /rework/compile`（`2.1s / ¥0.0074`）解析出可执行项 `换画面 → 高校现代校园建筑与绿荫环境实拍` 与不支持项 `给主播换蓝色衣服`（附清晰原因与替代方案）；
   - 合并「换 1 处实拍画面 + 修正 `seg_11` 显示字幕错字（`军生→具身`）+ 重配第 1 段语速偏慢」为单次合成（`render_count=1`）；
   - 未确认不支持项提交被后端 `409 (HAS_UNSUPPORTED_ITEMS)` 拦截；确认仅执行可执行项后启动返工，单段补做 `seg_01` 口型（实扣 **¥0.166**）并单次合成 `v2`；
   - **时间锁定实测**：新第 1 段原长 `19.0288s`（大于原槽 `18.8172s`），经安全静音裁剪锁至 `18.7372s`（`direct_fit`），**后 4 段 `para_02..05` 偏移全部为 `0.0000s`**；
   - **版本隔离实测**：`v1` 字幕保持原字 `军生智能研究院`，`v2` 显示字幕覆盖层为 `具身智能研究院`（锁定稿未改），`v2` 全片校验 `pass=True, RMS=-15.19dB, clips=0, av_diff=0.026s`，桌面仍零自动导出。
5. **审后导出门禁 #2 与历史数据零污染验证**：
   - 调用 `POST /video/approve-export`（`version=v2`）成功导出至桌面 `/Users/eason/Desktop/topic_01_保研不按排名挑名校_双非冲985的核心信息差_v2.mp4`（与 `versions/v2/final.mp4` MD5 100% 一致）；
   - 导出后调用 `copy_clipboard`：`v2` 返回 `200`，未审批的 `v1` 仍返回 `403`；
   - 4 个历史核心文件（`v4_e2e_demo/t05_ai_transfer/final.mp4`、`state.json`、`_phase0_exp/t05_copy/final_v1.mp4`、`final_v2.mp4`）MD5 100% 未变。

---

## 4. 完整费用实测记录

- **单条全链路真机闭环（`v1` 自动出片 + 四合一集中返工 `v2`）**：
  - RunningHub 实扣（余额 `¥10.8210 → ¥9.7770`）：**¥1.0440**（`v1` 5 段 ¥0.878 + `v2` 单段 ¥0.166）
  - MiniMax 配音估算：`v1` + `v2` 合计约 **¥0.23**
  - DeepSeek + Atlas Cloud 文本调用（本条提炼 + 写稿 + 划词 + 全文 + 返工编译）：约 **¥0.34**
  - **单条完整生产+返工闭环合计**：约 **¥1.61**（含额外全文改稿实测；常规单条出片约 **¥1.15**，常规单段返工约 **¥0.21**）
- **附加模型横向盲测费用**（用户要求的多模型写稿对比测试）：DeepSeek 实测约 ¥0.39 + Atlas Cloud 实测约 ¥2.1（走独立 Atlas key）。
- **暂未在真实在线语音上触发的极端边界**：`atempo_fit` 与 `overflow_recompute_required` 两个超长分支已通过真实 FFmpeg 单元测试验证，本条实测新第 1 段恰好靠安全裁静音即完成 `direct_fit`（`0.0000s` 漂移），极端超长真人口播主观听感可在 Phase 3 批量生产中顺带观察。
