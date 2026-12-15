# 数字人口播工作台 V1.1 — 独立部署、素材迁移与运维手册

本文档说明如何在全新 macOS 电脑上独立部署 V1.1.0、导入授权素材、配置 API/音色、从 V1.0.x 无损升级以及故障排查与回滚。

---

## 1. 系统要求与实测平台边界

- **实测支持平台**：已在 **Apple Silicon (M1/M2/M3/M4/M5, arm64) macOS** 上完成独立安装、离线 Whisper 语音识别推理、FFmpeg 编码混流、简体中文字体/信息卡渲染、短/中/长成片生产及 v1.0.1 → v1.1.0 升级回滚实机验证。
  - *说明*：Intel Mac（x86_64）与较旧版本 macOS 遵循标准 Python 3.11–3.12 预编译包与 Homebrew FFmpeg 路径，但本版本尚未在物理 Intel Mac 上做实机验证。
- **Python 运行环境**：安装脚本**强制使用独立的 Python 3.11 或 3.12**（自动通过 `uv` 或系统已有 3.11/3.12 建立隔离虚拟环境，严禁落到无 `numpy<2.0` / `onnxruntime` 预编译 wheel 的 Python 3.13/3.14），不污染系统环境。
- **磁盘与内存**：建议预留 ≥ 5 GB 磁盘空间（独立 venv + Whisper small 模型 ~1.2 GB + 素材包 ~600 MB + 成片缓存）；8 GB 内存 Mac 会自动将本地渲染并发降为 2 路以防 OOM。
- **基础工具**：`ffmpeg` / `ffprobe`（安装脚本可通过 Homebrew 自动安装）；仓库为公开仓库，直接通过 macOS 自带 `curl` 拉取 GitHub Releases 并以 `shasum -a 256` 校验完整性，**无需登录 GitHub 账号或安装 `gh` CLI**。
- **运行时无需 Node.js / Vite**：正式 Release 包内置预构建前端 `studio/web/dist/`，单端口 `http://127.0.0.1:8790` 提供全部页面与 API。

---

## 2. 全新 Mac 一键安装步骤

### 方式 A：从公开 GitHub Releases 安装（免登录、免 API 403 限流、强制 SHA256 校验）

```bash
mkdir -p /tmp/dsh_install && cd /tmp/dsh_install

# 1. 通过 302 重定向解析最新正式版标签（不走易触发 403 限流的 GitHub JSON API，也无需提前安装 python3）
TAG="$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/ijijEas0n/digital-human-video-pipeline/releases/latest | awk -F'/tag/' '{print $2}' | tr -d '\r\n ')"

# 2. 下载正式包与 SHA256 校验文件并强制校验
curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz" -o "digital-human-studio-${TAG}.tar.gz"
curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz.sha256" -o "digital-human-studio-${TAG}.tar.gz.sha256"
shasum -a 256 -c "digital-human-studio-${TAG}.tar.gz.sha256"

# 3. 解压并执行独立安装（自动装依赖、预拉完整 Whisper 模型、跑真实离线推理与渲染门禁、建桌面双击入口）
tar -xzf "digital-human-studio-${TAG}.tar.gz"
bash "/tmp/dsh_install/digital-human-studio-${TAG}/deploy/install.sh" \
  --desktop-shortcuts \
  --asset-pack "/路径/to/dsh-assets-pack.tar.gz"
```

> 若暂时未传 `--asset-pack`，可先传 `--with-starter-broll` 获取免费启动空镜和柔和 BGM，再把授权数字人底片放入 `~/DigitalHumanStudio/data/assets/avatar_bases/`。

### 方式 B：离线/本地发布包安装

```bash
shasum -a 256 -c digital-human-studio-v1.1.0.tar.gz.sha256
tar -xzf digital-human-studio-v1.1.0.tar.gz
bash ./digital-human-studio-v1.1.0/deploy/install.sh \
  --desktop-shortcuts \
  --asset-pack ./dsh-assets-pack.tar.gz
```

---

## 3. 授权生产素材打包与迁移方案

代码仓库与 Release 安装包**严格白名单打包（< 15 MB）**，绝不含大体积视频底片、个人历史测试数据或密钥，授权生产素材统一通过 `scripts/asset_pack.py` 打包迁移：

### 交付方导出纯净素材包

```bash
python scripts/asset_pack.py export \
  --out ./out/dsh-assets-pack-v1.1.tar.gz \
  --avatar-bases-dir "$HOME/Desktop/数字人底片_去字" \
  --cta-avatar "$HOME/Desktop/头像.jpg"
```

### 客户机安全导入素材包（幂等、防软链穿越、自动重映射路径）

```bash
DSH_HOME="$HOME/DigitalHumanStudio" \
"$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" \
"$HOME/DigitalHumanStudio/app/current/scripts/asset_pack.py" \
import --pack "/路径/to/dsh-assets-pack-v1.1.tar.gz"
```

导入时自动逐文件核验 SHA256，并将 `broll/index.json` 映射为客户本机路径，不覆盖客户自己新增的自定义空镜。

---

## 4. API 密钥配置、对口型引擎选择与 MiniMax 音色

打开工作台 `http://127.0.0.1:8790` → 左侧 **「设置」** 页面，全部密钥仅保存于本机 `~/DigitalHumanStudio/data/config/secrets/`（`0700/0600` 权限，升级不丢失、不入备份、不上传云端）。

V1.1.0 采用 **「先在内存免费验证，通过后再原子写入」** 流程：如果粘贴了无效 Key、网页地址、JSON、`AIza` Key、`voice_id` 或工作流 ID，系统会立刻拦截提示并**完整保留你原有有效密钥不被覆盖**。

| 服务商 | 角色与必配关系 | 官方控制台直达 | 说明与参考费用 |
| --- | --- | --- | --- |
| **Atlas Cloud** | 主写稿 / 母料分析（默认主写稿，选 DeepSeek 写稿时可选） | `https://www.atlascloud.ai/console/api-keys` | 默认 Gemini 3.7 Flash（~¥0.085/篇）；不要填成 Google Gemini 的 `AIza...` Key 或 Atlas 的 `mgmt-` / `ak_` 管理密钥 |
| **DeepSeek 官方** | 划词精修 / 返工指令 / 可作主写稿（推荐配置） | `https://platform.deepseek.com/api_keys` | 国内直连，单次改稿不到 ¥0.05；支持余额实时查询 |
| **MiniMax 语音合成** | AI 配音（**必配**） | `https://platform.minimax.cn/console/keys` | **仅支持中国国内站 `platform.minimax.cn`（原 `minimaxi.com` 自动跳转）**；不要填 `sk-cp-` Coding Plan 套餐 Key 或国际站 `minimax.io`；私有克隆音色按账号隔离，验证页会直接拉取你本账号可用音色下拉列表 |
| **WaveSpeedAI** | 人物对口型（**新客默认推荐 · 速度快**，与 RunningHub 二选一） | `https://wavespeed.ai/accesskey` | 官方 Serverless LatentSync，几乎免排队，支持支付宝充值；短片口型约 ¥2.1–2.4（含配音写稿全流程总费约 ¥2.5–2.7）、中片总费约 ¥3.6–4.4、长片约 ¥7.5 |
| **RunningHub** | 人物对口型（**低成本 / V1.0 老客户兼容**，与 WaveSpeedAI 二选一） | `https://www.runninghub.cn/call-api` | 经典公开工作流 `1979966169551638530`（无需手动填工作流 ID）；个人 RH 币与企业现金余额均可自动识别；短片口型约 ¥0.8–1.1（全流程总费约 ¥1.1–1.3）；**V1.0 老客户升级后自动保留此引擎** |

### MiniMax 克隆音色一键绑定客户自有账号

若你希望完全独立计费、不依赖原空间子 Key，征得确认后可让 Agent 用已导入的授权底片把音色克隆到你自己的 MiniMax 账号：

```bash
DSH_HOME="$HOME/DigitalHumanStudio" \
"$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" \
"$HOME/DigitalHumanStudio/app/current/scripts/clone_minimax_voice.py" \
  --source "$HOME/DigitalHumanStudio/data/assets/avatar_bases/base01_1028_clean.mp4" \
  --voice-id "client_anchor_v1"
```

---

## 5. 本机运行能力自检与一键修复（无需懂终端）

V1.1.0 内置真实离线能力门禁（不再只看目录是否存在）：
- **在网页内**：打开 **「设置」→「本机能力实测」** 或 **「一键修复语音模型」**，即可跑真实的 `faster-whisper small` 离线中文样本推理与 FFmpeg/中文字体/信息卡本地渲染测试；
- **在命令行 / Agent 中**：
  ```bash
  # 快速检查
  DSH_HOME="$HOME/DigitalHumanStudio" "$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" "$HOME/DigitalHumanStudio/app/current/deploy/doctor.py" --fast --json

  # 完整能力实测（含离线 Whisper 推理 + 本地渲染 + 资产深度校验）
  DSH_HOME="$HOME/DigitalHumanStudio" "$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" "$HOME/DigitalHumanStudio/app/current/deploy/doctor.py" --full --json

  # 损坏缓存安全一键修复（仅清理工作台自有损坏缓存，绝不动 data/）
  DSH_HOME="$HOME/DigitalHumanStudio" "$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" "$HOME/DigitalHumanStudio/app/current/deploy/doctor.py" --repair whisper
  ```

---

## 6. 从 V1.0.x 无损升级到 V1.1.0 与事务级回滚

### 老客户（V1.0.0 / V1.0.1）推荐桥接升级流程

1. 检查无运行中任务（`curl -fsS http://127.0.0.1:8790/api/video/health`）；
2. 下载 `v1.1.0` 发布包及 `.sha256`，校验通过后解压到临时目录；
3. 调用 **V1.1.0 包内自带的 `deploy/update.py`** 执行升级：
   ```bash
   export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"
   "$DSH_HOME/app/runtime/venv/bin/python" \
     "/tmp/dsh_upgrade/extracted/digital-human-studio-v1.1.0/deploy/update.py" upgrade \
     --from-bundle "/tmp/dsh_upgrade/digital-human-studio-v1.1.0.tar.gz" \
     --sha256-file "/tmp/dsh_upgrade/digital-human-studio-v1.1.0.tar.gz.sha256" \
     --yes
   ```
4. 升级全过程自动完成：
   - 全部 5 类后台任务活跃拦截；
   - 仅备份元数据（不含明文密钥、强制 `0600` 权限，并顺手把历史旧备份收紧为 `0600`）；
   - 建立新版独立 `runtime/venvs/v1.1.0` 并通过 `--runtime-gate` 实测门禁后才切软链；
   - 自动保留老客户的 `RunningHub` 对口型配置与自定义导出目录/成本上限；
   - 自动从旧 Release 目录抢救客户沉淀的金牌范文至 `data/config/script_examples.json`；
   - 启动健康检查失败时**自动事务回滚**（同时还原 `app/current`、原 `app/previous`、`runtime/venv` 及迁移前配置文件）。

### 已在 V1.1.0+ 后的日常检查、升级与手动回滚

```bash
export DSH_HOME="${DSH_HOME:-$HOME/DigitalHumanStudio}"

# 自动发现本机所有安装实例（支持自定义路径）
"$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" discover

# 检查是否有新版本
"$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" check

# 一键无损升级
"$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" upgrade --yes

# 手动回滚到上一可用版本（data/ 100% 保留；先向客户确认后再带 --yes 执行）
"$DSH_HOME/app/runtime/venv/bin/python" "$DSH_HOME/app/current/deploy/update.py" rollback --yes
```
