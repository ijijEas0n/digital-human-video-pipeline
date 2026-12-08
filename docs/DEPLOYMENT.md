# 数字人口播工作台 V1.0 — 独立部署、素材迁移与运维手册

本文档说明如何在全新 macOS 电脑上独立部署、迁移授权素材、配置 API/音色、安全升级与回滚。

---

## 1. 系统要求

- **操作系统**：macOS（Apple Silicon M1/M2/M3/M4 推荐，Intel Mac 兼容）
- **磁盘空间**：建议预留 ≥ 5 GB（Python 环境 + Whisper 模型 ~1.2 GB + 素材包 ~600 MB + 生产成片）
- **基础工具**：`ffmpeg`（安装脚本可通过 Homebrew 自动安装）；仓库为公开仓库，直接通过 macOS 自带 `curl` / HTTPS 拉取 GitHub Releases，**无需登录 GitHub 账号或安装 `gh` CLI**。
- **运行时无需 Node.js / Vite**：正式 Release 包内置生产构建前端 `studio/web/dist/`，单端口 `http://127.0.0.1:8790` 直接提供完整页面与 API。

---

## 2. 全新 Mac 一键安装步骤

### 方式 A：直接从 GitHub Releases 一键安装（推荐，免登录）

```bash
# 1. 下载最新正式 Release 包（不直接跟随 main 开发分支，无需 GitHub 登录）
mkdir -p /tmp/dsh_install && cd /tmp/dsh_install
TAG="$(curl -fsSL https://api.github.com/repos/ijijEas0n/digital-human-video-pipeline/releases/latest | python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"])')"
curl -fL "https://github.com/ijijEas0n/digital-human-video-pipeline/releases/download/${TAG}/digital-human-studio-${TAG}.tar.gz" -o "digital-human-studio-${TAG}.tar.gz"
tar -xzf "digital-human-studio-${TAG}.tar.gz"

# 2. 执行独立安装（含自动检测 FFmpeg、独立 Python venv、Whisper 离线模型、双击入口）
bash "/tmp/dsh_install/digital-human-studio-${TAG}/deploy/install.sh" \
  --desktop-shortcuts \
  --asset-pack "/路径/to/dsh-assets-pack-v1.0.tar.gz"
```

> 如果暂时没有传递 `--asset-pack`，安装时可先传 `--with-starter-broll` 自动下载免费启动空镜和柔和 BGM，再把数字人底片放入 `~/DigitalHumanStudio/data/assets/avatar_bases/`。

### 方式 B：离线/本地发布包安装

如果交付方直接提供了 `digital-human-studio-v1.0.0.tar.gz` 和 `dsh-assets-pack.tar.gz`：

```bash
tar -xzf digital-human-studio-v1.0.0.tar.gz
bash ./digital-human-studio-v1.0.0/deploy/install.sh \
  --desktop-shortcuts \
  --asset-pack ./dsh-assets-pack.tar.gz
```

---

## 3. 授权生产素材打包与迁移方案

为了遵守「不迁移个人历史测试数据、无关缓存及未授权素材」原则，代码仓库 **不包含** 大体积视频底片和实拍空镜，统一通过 `scripts/asset_pack.py` 打包迁移：

### 交付方导出纯净素材包（在源机器执行）

```bash
python scripts/asset_pack.py export \
  --out ./out/dsh-assets-pack-v1.0.tar.gz \
  --avatar-bases-dir "$HOME/Desktop/数字人底片_去字" \
  --cta-avatar "$HOME/Desktop/头像.jpg"
```

导出包仅包含：
1. `avatar_bases/*.mp4`（已授权数字人底片）
2. `avatar_cta.jpg`（结尾关注头像）
3. `broll/`（经人工抽检通过的实拍视频与高校实景图 + 相对路径版 `index.json`）
4. `render/bgm_soft.wav`（无版权风险柔和铺底 BGM）
5. `manifest.json`（全文件 SHA256 校验清单）

**绝不包含**：个人 `runs/` 历史测试数据、`livestreams/` 直播原文、`~/.config` API 密钥或缓存文件。

### 客户机导入素材包（幂等、自动重映射路径）

```bash
DSH_HOME="$HOME/DigitalHumanStudio" \
"$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" \
"$HOME/DigitalHumanStudio/app/current/scripts/asset_pack.py" \
import --pack /路径/to/dsh-assets-pack-v1.0.tar.gz
```

导入时会自动校验每个文件的 SHA256，并将 `broll/index.json` 中的路径自动写成客户本机的 `~/DigitalHumanStudio/data/assets/broll/...`，不覆盖客户自己新增的自定义空镜。

---

## 4. API 密钥、MiniMax 音色与 RunningHub 可用性说明

打开工作台 `http://127.0.0.1:8790` → 左侧 **「设置」** 页面，填入以下 4 项 API Key（仅保存在客户本机 `~/DigitalHumanStudio/data/config/secrets/`，权限 `0600`，升级不丢失、绝不上传仓库）：

| 服务商 | 用途 | 客户自有账号可用性 |
| --- | --- | --- |
| **Atlas Cloud** | 主写稿 / 母料拆解 / 全文改稿 | 客户自行注册充值获取 Key 即可直接调用 |
| **DeepSeek** | 划词精修 / 返工编译 / 写稿回退 | 客户自行注册充值获取 Key 即可直接调用 |
| **RunningHub** | LatentSync 1.6 人物对口型 | 实测工作流 `1979966169551638530` 为平台公开 AI App，客户自有账号有余额即可直接调用（单条成片约 ¥1.2） |
| **MiniMax** | 克隆音色口播配音 | **重要：私有克隆音色按 MiniMax 账号/空间（Group ID）隔离**，见下方两种配置方式 |

### MiniMax 克隆音色的两种合规配置方式

1. **客户完全独立账号方案（长期正式主路径，推荐）**：
   - 客户注册并充值自己的 MiniMax 账号，在工作台设置页填入自己的 MiniMax API Key；
   - 使用已授权的 `base01_1028_clean.mp4` 原始近麦干声（或客户自有主播音频）一键克隆到**客户自己的 MiniMax 账号**：
     ```bash
     DSH_HOME="$HOME/DigitalHumanStudio" \
     "$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" \
     "$HOME/DigitalHumanStudio/app/current/scripts/clone_minimax_voice.py" \
       --source "$HOME/DigitalHumanStudio/data/assets/avatar_bases/base01_1028_clean.mp4" \
       --voice-id "client_anchor_v1"
     ```
   - 脚本会自动将新的 `voice_id` 写入 `~/DigitalHumanStudio/data/config/voice_preset.json`（严格保持 `voice_modify: null` 与 FredTalk 清透母带链红线）。克隆完成后建议试听 1 句确认音色达标，后续完全独立计费、与交付方账号彻底解耦。
2. **短期试用零克隆过渡方案（仅适合极短期体验）**：
   - 若试用初期希望零配置体验与演示完全相同的 `baoyan_xuejie_clean_v4` 实例，交付方可在原空间临时创建可随时吊销的独立子 Key 供体验，正式使用后再切回方案 1。

在设置页点击 MiniMax 的 **「测连通」**，系统会实时调用免费只读接口校验当前 Key 下是否真的存在该 `voice_id`。

---

## 5. 双击日常使用与维护入口

安装后在 `~/DigitalHumanStudio/`（及桌面 `数字人口播工作台` 快捷目录）提供 4 个免终端命令入口：

- **`启动数字人口播工作台.command`**：启动后台服务，健康检查通过后自动打开浏览器 `http://127.0.0.1:8790`。
- **`停止数字人口播工作台.command`**：检查有无制作中任务，空闲时安全停止服务。
- **`诊断与自检.command`**：一键检查 FFmpeg、Python、Whisper 离线模型、素材库、底片、API 连通性与服务状态。
- **`检查并更新版本.command`**：检查 GitHub Releases 最新版本与更新说明，输入 `yes` 后自动备份并升级。

---

## 6. 版本升级、自动回滚与数据保护机制

```bash
# 查看是否有新版本与更新说明
DSH_HOME="$HOME/DigitalHumanStudio" \
"$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" \
"$HOME/DigitalHumanStudio/app/current/deploy/update.py" check

# 安全升级（自动拦截制作中任务 → 备份 → 解压新版 → 同步依赖 → 迁移数据 → 切换软链 → 健康检查）
DSH_HOME="$HOME/DigitalHumanStudio" \
"$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" \
"$HOME/DigitalHumanStudio/app/current/deploy/update.py" upgrade --yes

# 手动回滚到上一可用版本（data/ 完整保留）
DSH_HOME="$HOME/DigitalHumanStudio" \
"$HOME/DigitalHumanStudio/app/runtime/venv/bin/python" \
"$HOME/DigitalHumanStudio/app/current/deploy/update.py" rollback
```

- **失败自动回滚**：如果新版本启动超时、依赖失败或健康检查不通过，`update.py` 会自动把 `app/current` 切回 `app/previous` 并重新拉起上一可用版本。
- **零数据覆盖**：所有更新与回滚操作仅操作 `app/releases/` 和 `app/current`，绝不删除或覆盖 `data/` 下的任何客户文件。
