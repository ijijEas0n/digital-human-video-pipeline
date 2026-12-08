# AGENTS.md — 数字人口播工作台（Digital Human Video Studio）运维与客户 Agent 协作规范

> 本文档面向**客户自己的 AI Agent**（如 Claude Code / Antigravity / Codex / OpenClaw / 通用 CLI Agent）及交付维护人员。  
> 当客户只把本 GitHub 仓库链接发给你，并说出「帮我部署」「启动工作台」「检查有没有新版」「帮我更新」「工作台打不开了」等自然语言指令时，请**严格按照本文档执行**，无需客户懂任何终端命令。

---

## 一、铁律与确认边界（执行前必读）

### 1. 绝不允许的操作
- **严禁覆盖、清空或重置客户数据目录 `$DSH_HOME/data/`**（默认 `~/DigitalHumanStudio/data/`）。
- **严禁使用破坏性 Git 命令**更新客户环境（禁止 `git reset --hard`、`git clean -fd`、`rm -rf data/`）。
- **严禁在视频制作进行中强行升级、重启或停止服务**——升级前必须检查 `active_production_jobs == 0`。
- **严禁将客户 API 密钥提交到 Git、写入日志或明文打印到对话中**。
- **严禁擅自修改已验证的音频/成片红线参数**（如 `voice_modify: null`、`-32dB` BGM、`pan=stereo|c0=c0|c1=c0`）。
- **严禁让客户直接跟随 `main` 开发分支**——客户环境只安装与升级经过验收的 **GitHub Releases 标签版本**（如 `v1.0.0`）。

### 2. 必须先说明影响并获得客户明确确认的操作
在执行以下任一操作前，**必须先用通俗中文向客户说明影响，等客户回复确认后再执行**：
1. **外部付费 API 调用**（如启动配音/RunningHub 对口型生产、批量写稿、重新克隆音色）；
2. **版本升级或版本回滚**（需先展示当前版本、目标版本及更新说明，确认无制作中任务后再执行）；
3. **任何数据删除、覆盖、重置或清理操作**（包括覆盖同名素材、清空缓存、删除旧备份）；
4. **若需使用额外账号登录授权**（正常公开 Release 安装与更新无需登录 GitHub）。

---

## 二、目录结构（程序、运行环境与客户数据彻底分离）

默认安装根目录为 `DSH_HOME=~/DigitalHumanStudio`（可通过环境变量自定义）：

```text
~/DigitalHumanStudio/
├── app/                                # 【程序与运行环境】升级/回滚只动这里，不含客户数据
│   ├── current -> releases/v1.0.0      # 原子软链：当前生效版本
│   ├── previous -> releases/vX.Y.Z     # 原子软链：上一可用版本（失败自动回滚/随时手动回滚）
│   ├── releases/v1.0.0/                # 只读发布版程序 + 预构建前端 studio/web/dist/
│   ├── runtime/                        # 独立运行环境（不污染客户系统 Python）
│   │   ├── venv/                       # 统一 Python 3.11+ 虚拟环境
│   │   └── models/huggingface/         # 离线 faster-whisper small 模型缓存
│   └── install_manifest.json           # 安装记录
├── data/                               # 【客户数据】升级、重装、回滚绝不覆盖！
│   ├── config/
│   │   ├── studio_settings.json        # 工作台偏好、模型、字幕/音量/声明默认设置
│   │   ├── voice_preset.json           # 可选：自定义 MiniMax voice_id 覆盖
│   │   ├── account_profile.json        # 可选：自定义数字人底片轮换配置
│   │   └── secrets/                    # 仅存本机（0700/0600），存放 4 家 API Key
│   ├── livestreams/                    # 客户导入的直播文字稿 + 母料池 _pools/
│   ├── runs/                           # 客户所有文案、制作记录、返工版本与成片
│   ├── assets/                         # 客户生产素材（底片、头像、B-roll、BGM）
│   │   ├── avatar_bases/               # 授权数字人底片 .mp4
│   │   ├── avatar_cta.jpg              # 结尾关注圆形头像
│   │   ├── broll/                      # 实拍空镜素材库与 index.json
│   │   └── render/bgm_soft.wav         # 柔和铺底 BGM
│   ├── exports/                        # 默认审后导出目录（也可在设置页改为 ~/Desktop）
│   ├── backups/                        # 每次升级前的自动元数据备份
│   └── logs/                           # 服务日志与 PID 文件
├── 启动数字人口播工作台.command         # 双击即可启动并在浏览器打开
├── 停止数字人口播工作台.command         # 双击安全停止（有制作任务会自动拦截提醒）
├── 诊断与自检.command                   # 双击运行完整自检
└── 检查并更新版本.command               # 双击检查新版并引导安全升级
```

---

## 三、客户常见自然语言指令 → 标准执行 SOP

### 场景 1：「帮我安装/部署数字人口播工作台」（首次安装）

1. **检查基础环境**
   - 本仓库为 **GitHub 公开仓库**，客户无需注册或登录 GitHub 账号，也无需安装 `gh` CLI（仅需 macOS 自带的 `curl` 与 `python3`）。
   - 检查 `brew`、`ffmpeg` 是否已安装（安装脚本会自动处理 FFmpeg 与独立 Python 虚拟环境）。
2. **下载最新正式 Release 包（不直接跑 `main` 分支）**
   ```bash
   mkdir -p /tmp/dsh_install && cd /tmp/dsh_install
   TAG="$(curl -fsSL https://api.github.com/repos/ijijEas0n/digital-human-video-pipeline/releases/latest | python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"])')"
   curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz" -o "digital-human-studio-${TAG}.tar.gz"
   tar -xzf "digital-human-studio-${TAG}.tar.gz"
   ```
3. **执行独立安装脚本**（自动检测/安装 FFmpeg、建立独立 Python venv、安装依赖、预下载离线 Whisper small 模型、生成双击 `.command` 图标）
   ```bash
   bash "/tmp/dsh_install/digital-human-studio-${TAG}/deploy/install.sh" --desktop-shortcuts
   ```
   - 如果客户手头已有授权素材包（如 `dsh-assets-pack.tar.gz`），直接加上参数：`--asset-pack /路径/to/dsh-assets-pack.tar.gz`；
   - 如果客户暂时没有素材包、先想用免费启动空镜验证，加上 `--with-starter-broll`（注意：数字人底片 `.mp4` 仍需放入 `~/DigitalHumanStudio/data/assets/avatar_bases/`）。
4. **启动工作台并自检**
   ```bash
   DSH_HOME="$HOME/DigitalHumanStudio" bash "$HOME/DigitalHumanStudio/app/current/deploy/start.sh"
   DSH_HOME="$HOME/DigitalHumanStudio" "$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" "$HOME/DigitalHumanStudio/app/current/deploy/doctor.py" --json
   ```
5. **引导客户完成首次 API 配置**
   - 告诉客户打开浏览器 `http://127.0.0.1:8790` → 左侧 **「设置」** 页面，填入自己的 API Key（Atlas Cloud / DeepSeek / MiniMax / RunningHub）并逐个点 **「测连通 / 查余额」**。
   - 特别提醒 MiniMax 音色归属：如果检测提示当前音色不在客户 MiniMax 账号下，请参考 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) 的「MiniMax 音色说明」（使用同 Group 授权子 Key，或用授权音频克隆到自己账号）。

---

### 场景 2：「启动数字人口播工作台」

```bash
export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
bash "$DSH_HOME/app/current/deploy/start.sh"
```
- 成功后汇报访问地址：`http://127.0.0.1:8790`（浏览器会自动打开）。
- 若未安装，提示先走「场景 1」。

---

### 场景 3：「停止数字人口播工作台」

```bash
export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
bash "$DSH_HOME/app/current/deploy/stop.sh"
```
- 若返回退出码 `2`（说明当前有视频正在制作中），**向客户汇报正在制作的任务，询问是否等待完成**；绝不擅自加 `--force` 强杀。

---

### 场景 4：「检查有没有新版」

```bash
export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
"$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" check --json
```
- 用通俗中文向客户汇报：**当前版本、最新版本号、发布时间和更新内容**。
- **只检查，不自动升级**，等客户明确说「升级」后再执行场景 5。

---

### 场景 5：「帮我更新工作台」

1. 先执行 `check` 并确认无正在制作的任务：
   ```bash
   export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
   "$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" check
   curl -fsS http://127.0.0.1:8790/api/video/health || true
   ```
2. 向客户说明：**从 `v旧版本` 升级到 `v新版本`，升级前会自动备份配置并保留上一版本，客户数据不会被覆盖**，获得客户确认后执行：
   ```bash
   export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
   "$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" upgrade --yes
   ```
3. 升级脚本会自动完成：活跃任务拦截 → 自动备份到 `data/backups/` → 解压到独立 `app/releases/v新版本` → 同步依赖 → 无损数据迁移 → 原子切换 `current`（保留 `previous`）→ 重启并健康检查。
4. 若升级失败，脚本会自动回滚到上一版本；也可随时在获得客户确认后手动回滚：
   ```bash
   "$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" rollback
   ```

---

### 场景 6：「工作台打不开了 / 出错了 / 制作中断了」

按以下顺序排查，不要盲目重装或删数据：

1. **运行自检（带网络检测）**：
   ```bash
   export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
   export DSH_DATA_DIR="$DSH_HOME/data"
   export DSH_RUNTIME_DIR="$DSH_HOME/app/runtime"
   export HF_HOME="$DSH_RUNTIME_DIR/models/huggingface"
   "$DSH_RUNTIME_DIR/venv/bin/python" "$DSH_HOME/app/current/deploy/doctor.py" --check-network --json
   ```
2. **查看最近日志**：
   ```bash
   tail -n 60 "$DSH_HOME/data/logs/studio_api.log"
   ```
3. **常见故障对应处理**：
   - `service_health` 为 warn（服务未启动）：执行 `deploy/start.sh`。
   - 端口 `8790` 被占用：检查 `lsof -i :8790`，可用 `DSH_PORT=8791` 启动或请客户确认关闭冲突进程。
   - `broll_library` / `avatar_bases` 为 fail：客户未导入授权素材包，引导运行 `scripts/asset_pack.py import --pack <素材包路径>`。
   - `whisper_model` 为 fail：离线模型尚未缓存，运行 `HF_HOME="$DSH_RUNTIME_DIR/models/huggingface" HF_HUB_OFFLINE=0 "$DSH_RUNTIME_DIR/venv/bin/python" -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')"`。
   - `provider_minimax` 报音色不存在：客户 MiniMax Key 未包含该 `voice_id`，提示客户联系交付方获取同 Group 试用 Key，或在设置页填入本账号下克隆好的 `voice_id`。
   - `provider_runninghub` 余额不足：提醒客户给 RunningHub 充值（单条成片约 ¥1.2），充值后在工作台点「从断点重试」即可（已完成的配音和口型分片自动对账不重复计费）。

---

## 四、更多详细文档

- 独立部署、授权素材迁移、MiniMax 音色与安全更新细则：[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
- 客户 Agent 首次接入提示词模板：[docs/CUSTOMER_AGENT_PROMPT.md](docs/CUSTOMER_AGENT_PROMPT.md)
- 客户图文使用指南：[docs/CUSTOMER_GUIDE.pdf](docs/CUSTOMER_GUIDE.pdf)（源文件 [docs/customer_guide.html](docs/customer_guide.html)）
- 音频与成片质量红线标准：[docs/audio_standard.md](docs/audio_standard.md)
