# AGENTS.md — 数字人口播工作台（Digital Human Video Studio V1.1）运维与客户 Agent 协作规范

> 本文档面向**客户自己的 AI Agent**（如 Claude Code / Antigravity / Codex / OpenClaw / 通用 CLI Agent）及交付维护人员。  
> 当客户只把本 GitHub 仓库链接发给你，并说出「帮我部署」「启动工作台」「检查有没有新版」「帮我升级到 V1.1」「工作台打不开了」等自然语言指令时，请**严格按照本文档执行**，无需客户懂任何终端命令。

---

## 一、铁律与确认边界（执行前必读）

### 1. 绝不允许的操作
- **严禁覆盖、清空或重置客户数据目录 `$DSH_HOME/data/`**（默认 `~/DigitalHumanStudio/data/`）。
- **严禁使用破坏性 Git 命令**更新客户环境（禁止 `git reset --hard`、`git clean -fd`、`rm -rf data/`）。
- **严禁在任何后台任务进行中强行升级、重启或停止服务**——升级前必须检查 `/api/video/health` 的 `active_total_jobs == 0`（覆盖出片、返工、批量写稿、母料分析、离线直播转录全部 5 类任务）。
- **严禁将客户 API 密钥提交到 Git、写入日志、写入备份归档或明文打印到对话中**。
- **严禁擅自修改已验证的音频/成片红线参数**（`voice_modify: null`、`-32dB` 侧链避让 BGM、`pan=stereo|c0=c0|c1=c0`、`speed: 1.07–1.09`）。
- **严禁让客户直接跟随 `main` 开发分支**——客户环境只安装与升级经过 SHA256 校验的 **GitHub Releases 正式版**（如 `v1.1.0`）。
- **严禁跳过校验或静默切换老客户对口型服务商**——升级过程中必须强制核验 `.sha256`，且老客户原有的 `RunningHub` 配置必须原样保留，不能在未经同意时自动切走。

### 2. 必须先说明影响并获得客户明确确认的操作
在执行以下任一操作前，**必须先用通俗中文向客户说明影响，等客户回复确认后再执行**：
1. **外部付费 API 调用**（如启动配音 / WaveSpeedAI / RunningHub 对口型生产、批量写稿、重新克隆音色）；
2. **版本升级或版本回滚**（需先展示当前版本、目标版本及更新说明，确认无运行中任务后再执行）；
3. **任何数据删除、覆盖、重置或清理操作**（包括覆盖同名素材、清空缓存、删除旧备份）；
4. **系统级软件安装**（如首次安装 Homebrew / FFmpeg）或需要客户登录自身账号授权的操作（正常拉取公开 GitHub Release 无需登录 GitHub）。

---

## 二、目录结构（程序、隔离运行环境与客户数据彻底分离）

默认安装根目录为 `DSH_HOME=~/DigitalHumanStudio`（也支持客户自定义路径，可用 `update.py discover` 自动发现）：

```text
~/DigitalHumanStudio/
├── app/                                # 【程序与运行环境】升级/回滚只动这里，不含客户数据
│   ├── current -> releases/v1.1.0      # 原子软链：当前生效版本
│   ├── previous -> releases/v1.0.1     # 原子软链：上一可用版本（失败自动回滚/随时手动回滚）
│   ├── releases/v1.1.0/                # 只读发布版程序 + 预构建前端 studio/web/dist/
│   ├── runtime/                        # 独立运行环境（强制 Python 3.11–3.12，不污染系统 Python）
│   │   ├── venv -> venvs/v1.1.0        # 按版本隔离的统一 Python 虚拟环境（支持原子回滚）
│   │   ├── venvs/v1.1.0/               # 候选版本独立 venv
│   │   ├── env_readiness_stamp.json    # 本机能力实测指纹缓存
│   │   └── models/huggingface/         # 离线 faster-whisper small 模型缓存（完整 4 文件）
│   └── install_manifest.json           # 安装与版本记录
├── data/                               # 【客户数据】升级、重装、回滚绝不覆盖！
│   ├── config/
│   │   ├── studio_settings.json        # 工作台偏好、写稿模型、字幕/音量/声明默认设置
│   │   ├── voice_preset.json           # 可选：自定义 MiniMax voice_id 覆盖
│   │   ├── account_profile.json        # 可选：对口型引擎（wavespeed/runninghub）与底片配置
│   │   ├── script_examples.json        # 客户沉淀的金牌范文库（跨升级永久保留）
│   │   ├── provider_status.json        # 脱敏后的服务商连通/余额状态缓存（不含明文 Key）
│   │   └── secrets/                    # 仅存本机（目录 0700 / 文件 0600），存放各家 API Key
│   ├── livestreams/                    # 客户导入的直播文字稿、音视频与母料池 _pools/
│   ├── runs/                           # 客户所有文案、制作记录、返工版本与成片
│   ├── assets/                         # 客户生产素材（底片、头像、B-roll、BGM）
│   │   ├── avatar_bases/               # 授权数字人底片 .mp4
│   │   ├── avatar_cta.jpg              # 结尾关注圆形头像
│   │   ├── broll/                      # 实拍空镜素材库与 index.json
│   │   └── render/bgm_soft.wav         # 柔和铺底 BGM
│   ├── exports/                        # 默认审后导出目录（可在设置页修改）
│   ├── backups/                        # 每次升级前的自动元数据备份（0600，绝不含明文 secrets）
│   └── logs/                           # 服务日志与 PID 文件
├── 启动数字人口播工作台.command         # 双击即可启动并在浏览器打开（自带标准 PATH 与环境变量）
├── 停止数字人口播工作台.command         # 双击安全停止（有运行中任务自动拦截，失败默认拦住）
├── 诊断与自检.command                   # 双击运行本机能力与 API 自检
└── 检查并更新版本.command               # 双击检查新版并引导安全升级
```

---

## 三、客户常见自然语言指令 → 标准执行 SOP

### 场景 1：「帮我安装/部署数字人口播工作台」（全新安装）

> **实测平台说明**：V1.1.0 已在 **Apple Silicon (arm64) macOS** 上完成独立安装、离线语音识别与本地渲染实测验证；Intel Mac 与较旧 macOS 遵循标准 Python 3.11–3.12 预编译 wheel 与 Homebrew FFmpeg 路径，但本版本尚未在物理 Intel Mac 上做实机验证。

1. **零登录、免 403 拉取最新正式 Release 包并强制校验 SHA256**（无需 GitHub 账号、无需 `gh` CLI、无需提前装 `python3`）：
   ```bash
   mkdir -p /tmp/dsh_install && cd /tmp/dsh_install
   TAG="$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/ijijEas0n/digital-human-video-pipeline/releases/latest | awk -F'/tag/' '{print $2}' | tr -d '\r\n ')"
   curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz" -o "digital-human-studio-${TAG}.tar.gz"
   curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz.sha256" -o "digital-human-studio-${TAG}.tar.gz.sha256"
   shasum -a 256 -c "digital-human-studio-${TAG}.tar.gz.sha256"
   tar -xzf "digital-human-studio-${TAG}.tar.gz"
   ```
2. **执行独立安装脚本**（自动检测/安装 FFmpeg、强制创建 Python 3.11/3.12 隔离虚拟环境、装齐预编译依赖、预下载完整离线 Whisper small 模型、**执行 `doctor.py --runtime-gate` 真机推理与渲染门禁**、生成双击 `.command` 入口）：
   ```bash
   bash "/tmp/dsh_install/digital-human-studio-${TAG}/deploy/install.sh" --desktop-shortcuts
   ```
   - 如客户手头已有授权素材包（如 `dsh-assets-pack.tar.gz`），附带：`--asset-pack "/路径/to/dsh-assets-pack.tar.gz"`；
   - 如暂时没有素材包、先做体验，可附带 `--with-starter-broll`（数字人出镜底片 `.mp4` 仍需放入 `~/DigitalHumanStudio/data/assets/avatar_bases/`）。
3. **启动工作台并跑完整诊断**：
   ```bash
   DSH_HOME="$HOME/DigitalHumanStudio" bash "$HOME/DigitalHumanStudio/app/current/deploy/start.sh"
   DSH_HOME="$HOME/DigitalHumanStudio" "$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" "$HOME/DigitalHumanStudio/app/current/deploy/doctor.py" --full --json
   ```
4. **引导客户完成网页「设置」新手配置**：
   - 打开浏览器 `http://127.0.0.1:8790` → 左侧 **「设置」** 页面，按页面顶部「3 步准备」引导操作：
     1. 确认本机语音识别与渲染状态为「已实测就绪」；
     2. 选择人物对口型引擎（**WaveSpeedAI** 推荐·速度快，或 **RunningHub** 低成本/老客户兼容）；
     3. 按每家服务商卡片的「前往获取密钥」与「获取指引」粘贴密钥并点击 **「验证并保存」**（系统会在内存中免费核验密钥/模型/余额/音色，验证通过后才写入本机 `0600` 文件，失败绝不覆盖旧密钥）。
   - **MiniMax 音色归属提醒**：MiniMax 仅支持中国国内站（`https://platform.minimax.cn/console/keys`，原 `platform.minimaxi.com` 同属国内站会自动跳转；**不可用** `sk-cp-` Coding Plan 套餐 Key 或国际站 `minimax.io`），且克隆音色按账号隔离。若验证提示音色不在客户账号下，可在卡片下拉框直接选用客户已有音色，或征得客户同意后运行 `scripts/clone_minimax_voice.py` 用授权底片克隆到客户账号。

---

### 场景 2：「启动 / 停止数字人口播工作台」

```bash
# 启动（若使用非默认端口，请一并 export DSH_PORT=8791）
export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
bash "$DSH_HOME/app/current/deploy/start.sh"

# 安全停止（返回退出码 2 说明仍有进行中任务或状态不可确认，绝不擅自加 --force）
bash "$DSH_HOME/app/current/deploy/stop.sh"
```

---

### 场景 3：「检查有没有新版」

```bash
export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
"$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" check --json
```
- 若当前还是 V1.0.x 且遇到 GitHub API 限流（403），可直接用上方免 403 的 `curl -fsSLI` 命令查询最新 tag。
- 用通俗中文向客户汇报：**当前版本、最新版本号、发布时间与主要更新内容**；**只检查不自动升级**，等客户回复确认后再执行升级。

---

### 场景 4：「帮我无损升级到 V1.1.0」（特别是从 V1.0.0 / V1.0.1 升级的老客户）

> **为什么从 V1.0.x 升级到 V1.1.0 推荐走「桥接升级」？**  
> 老版本 `v1.0.1` 自带的旧 `update.py` 缺少 `.sha256` 强制校验、无独立候选 venv 预检且回滚不还原配置。使用**新版 `v1.1.0` 包内自带的 `deploy/update.py`** 作为升级执行器，可在不碰任何客户数据的前提下，一次性获得：SHA256 强制校验、全任务拦截、`0600` 不含明文密钥备份、独立候选 venv + 离线 Whisper/渲染门禁、自动保留 RunningHub、自动抢救金牌范文，以及失败自动事务回滚。

1. **先确认安装目录与运行状态**（如客户自定义过安装目录，可用刚下载的新包运行 `deploy/update.py discover` 查找；非默认端口请同步设置 `DSH_PORT`）：
   ```bash
   export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
   ls -la "$DSH_HOME/app/current" "$DSH_HOME/data"
   curl -fsS "http://127.0.0.1:${DSH_PORT:-8790}/api/video/health" || true
   ```
   确认 `active_total_jobs == 0`（旧版看 `active_production_jobs == 0` 且确认无转录/分析进行中）。
2. **向客户说明升级影响并征得同意**：
   - 说明当前版本 → 目标版本（如 `v1.0.1 → v1.1.0`）；
   - 说明升级前会自动备份元数据、保留上一版本可 10 秒回滚、所有 `data/` 客户数据（直播稿、文案、成片、素材、已有 API 密钥、RunningHub 对口型设置）100% 保留。
3. **下载正式包 + `.sha256` 校验并执行桥接升级**：
   ```bash
   mkdir -p /tmp/dsh_upgrade && cd /tmp/dsh_upgrade
   TAG="$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/ijijEas0n/digital-human-video-pipeline/releases/latest | awk -F'/tag/' '{print $2}' | tr -d '\r\n ')"
   curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz" -o "digital-human-studio-${TAG}.tar.gz"
   curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz.sha256" -o "digital-human-studio-${TAG}.tar.gz.sha256"
   shasum -a 256 -c "digital-human-studio-${TAG}.tar.gz.sha256"
   rm -rf "/tmp/dsh_upgrade/extracted" && mkdir -p "/tmp/dsh_upgrade/extracted"
   tar -xzf "digital-human-studio-${TAG}.tar.gz" -C "/tmp/dsh_upgrade/extracted"

   # 使用新版自带的 update.py 执行事务级无损桥接升级
   DSH_HOME="$DSH_HOME" "$DSH_HOME/app/runtime/venv/bin/python" \
     "/tmp/dsh_upgrade/extracted/digital-human-studio-${TAG}/deploy/update.py" upgrade \
     --from-bundle "/tmp/dsh_upgrade/digital-human-studio-${TAG}.tar.gz" \
     --sha256-file "/tmp/dsh_upgrade/digital-human-studio-${TAG}.tar.gz.sha256" \
     --yes
   ```
   （已在 V1.1.0 及以上版本的客户，后续升级只需直接运行 `"$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" upgrade --yes`。）
4. **升级后验收**：
   ```bash
   DSH_HOME="$DSH_HOME" "$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/doctor.py" --full --json
   ```
   确认版本号已更新、`whisper_offline` 与 `local_render` 均通过、客户历史项目数与密钥无变化。
5. **需要回滚时**（需先向客户说明影响并征得同意后再加 `--yes` 执行）：
   ```bash
   DSH_HOME="$DSH_HOME" "$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" rollback --yes
   ```
   （若期间已产出 V1.1 新增的中/长视频，回滚脚本会自动输出只读兼容提示；非交互终端必须先征得客户同意后再带 `--yes` 执行。）

---

### 场景 5：「工作台打不开了 / 出错了 / 语音识别或渲染失败」

按以下顺序排查，不要盲目重装或删数据：

1. **运行完整能力自检（支持可选网络检测）**：
   ```bash
   export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
   "$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/doctor.py" --full --check-network --json
   ```
2. **查看最近日志**：
   ```bash
   tail -n 60 "$DSH_HOME/data/logs/studio_api.log"
   ```
3. **常见故障与安全修复命令**：
   - `service_health` 为 warn（服务未启动）：执行 `bash "$DSH_HOME/app/current/deploy/start.sh"`。
   - 端口 `8790` 被占用：检查 `lsof -i :8790`，可用 `DSH_PORT=8791` 启动或经客户确认关闭冲突进程。
   - `whisper_offline` 报缺失或模型文件损坏：执行安全一键修复（仅清理工作台自有损坏缓存并重下复验，不动客户数据）：
     ```bash
     DSH_HOME="$DSH_HOME" "$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/doctor.py" --repair whisper
     ```
   - `broll_library` 路径失效：执行 `doctor.py --repair broll_paths`；若尚未导入素材包，引导运行 `scripts/asset_pack.py import --pack <素材包路径>`。
   - `provider_minimax` 报音色不在账号下：检查是否填了国际站 Key 或错误 voice_id；征得同意后克隆到客户账号或在设置页下拉选本账号音色。
   - `provider_wavespeed` / `provider_runninghub` 余额不足：提醒客户前往对应官网充值（短片口型费 WaveSpeedAI 约 ¥2.1–2.4、含配音写稿全流程总费约 ¥2.5–2.7；RunningHub 口型费约 ¥0.8–1.1、全流程总费约 ¥1.1–1.3），充值后点 **「从断点重试」**（已完成的配音与已提交口型任务自动对账，绝不重复扣费）。

---

## 四、更多详细文档

- 独立部署、授权素材迁移、五家服务商配置与桥接升级细则：[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
- 客户 Agent 首次安装 & 老客户升级提示词模板：[docs/CUSTOMER_AGENT_PROMPT.md](docs/CUSTOMER_AGENT_PROMPT.md)
- 客户图文使用指南：[docs/CUSTOMER_GUIDE.pdf](docs/CUSTOMER_GUIDE.pdf)（源文件 [docs/customer_guide.html](docs/customer_guide.html)）
- 音频与成片质量红线标准：[docs/audio_standard.md](docs/audio_standard.md)
