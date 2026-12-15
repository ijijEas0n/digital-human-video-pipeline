# 客户 AI Agent 接入与升级提示词（直接复制发给你的 Agent）

你不需要懂任何代码或终端命令。把下面对应场景的整段文字直接复制发给你电脑上的 AI Agent（如 Claude Code / Antigravity / Codex / OpenClaw 等），它会自动从公开 GitHub Releases 拉取正式版（**无需登录 GitHub 账号**）并安全执行。

---

## 一、老客户（V1.0.0 / V1.0.1）无损升级到 V1.1.0 提示词（直接复制）

```text
请帮我把我这台 Mac 上已安装的「数字人口播工作台」从旧版本无损升级到最新正式版 V1.1.0。

GitHub 公开仓库（直接从 GitHub Releases 拉取正式发布包与 .sha256 校验文件，无需让我登录 GitHub 账号，严禁跟随 main 开发分支）：
https://github.com/ijijEas0n/digital-human-video-pipeline

严格执行要求：
1. 先定位我本机当前的安装目录（默认 ~/DigitalHumanStudio；如我改过目录请先查找确认），检查当前版本号，并确认 http://127.0.0.1:8790/api/video/health 中没有任何正在进行的出片、返工、写稿、分析或转录任务。
2. 用免 API 限流的 Releases 重定向方式下载最新正式版压缩包（digital-human-studio-v1.1.0.tar.gz）和对应的 .sha256 文件，必须先执行 shasum -a 256 -c 校验通过后再解压。
3. 升级前先用通俗中文告诉我：当前版本、目标版本、新版本主要变化，以及我的所有数据（直播稿、文案、成片、素材、API 密钥和原有 RunningHub 对口型设置）都会完整保留，等我回复确认后再动手升级。
4. 升级时请阅读新包里的 AGENTS.md，采用 V1.1.0 桥接升级方式：直接调用新解压出来的 V1.1.0 包内的 deploy/update.py upgrade --from-bundle ... --sha256-file ... --yes，确保自动备份（0600 权限且不含明文密钥）、独立虚拟环境预检、自动保留我的 RunningHub 对口型引擎、抢救金牌范文，以及异常时自动完整回滚。
5. 绝对禁止删除、清空或覆盖我的 data/ 目录，绝对禁止擅自把我的对口型引擎改成 WaveSpeedAI，也不要触发任何付费 API 调用或向对话框打印明文密钥。
6. 升级完成后运行新版 doctor.py --full --json 验证本机离线语音识别与本地渲染实测通过，核对我原有历史项目与设置无丢失，然后把打开地址 http://127.0.0.1:8790 和验收结果用通俗中文汇报给我。
```

---

## 二、新客户首次独立安装提示词（直接复制）

```text
请帮我在我这台 Mac 上独立安装并长期维护「数字人口播工作台」（V1.1 正式版）。

GitHub 公开仓库（直接从 GitHub Releases 拉取最新正式版本与 .sha256 校验文件，无需让我登录 GitHub 账号，严禁使用 main 开发分支）：
https://github.com/ijijEas0n/digital-human-video-pipeline

执行要求：
1. 先用免 403 限流方式拉取最新正式 Release 包与 .sha256 文件并校验完整性，解压后先阅读其中的 AGENTS.md 和 docs/DEPLOYMENT.md，严格按文档完成本机独立安装（默认 ~/DigitalHumanStudio，程序与数据彻底分离）。
2. 我已经收到授权素材包（通常在 ~/Downloads 或桌面，文件名类似 dsh-assets-pack-*.tar.gz），请在本机查找并与我确认后，使用 scripts/asset_pack.py 完成 SHA256 校验与素材导入。
3. 我不懂编程，不要让我手动敲终端命令。你负责 FFmpeg 检查、Python 3.11/3.12 隔离环境安装、离线 Whisper small 模型预拉取、本机推理与渲染能力门禁（doctor.py --runtime-gate）、服务启动和桌面双击入口创建；凡涉及安装 Homebrew/FFmpeg 或付费 API 调用，先向我说明并等我同意后再执行。
4. 安装启动成功后，引导我打开 http://127.0.0.1:8790 左侧「设置」页面，按页面指引选择对口型引擎（推荐 WaveSpeedAI，或低成本 RunningHub）并逐个「验证并保存」我自己的 API 密钥（注意 MiniMax 需使用国内站 platform.minimax.cn 的标准接口密钥，勿填 sk-cp- Coding Plan 密钥；验证失败绝不会覆盖原有有效密钥）。如果 MiniMax 验证提示默认音色不在我的账号下，先向我说明并征得同意，再用授权底片帮我运行 scripts/clone_minimax_voice.py 克隆到我自己的 MiniMax 账号并复测。
5. 以后你也是这个工作台的长期维护助手，请记住仓库地址、安装位置和 AGENTS.md 规范。每次升级前必须检查无运行中任务并自动备份，永远保护我的 data/ 目录，严禁明文输出我的 API 密钥。

现在请开始检查本机环境并准备首次安装。
```

---

## 三、日常可以直接对你的 Agent 说的话

- **启动工作台**：`帮我启动数字人口播工作台`
- **停止工作台**：`帮我安全停掉数字人口播工作台`
- **检查更新**：`帮我检查一下数字人口播工作台有没有新版`
- **安全升级**：`帮我把数字人口播工作台无损更新到最新版，先确认没有正在制作的视频`
- **版本回滚**：`新版有点问题，帮我安全回滚回上一个可用版本`
- **故障排查与修复**：`数字人口播工作台打不开了 / 语音识别报错了，帮我跑一下完整自检并修复`
- **导入新素材包**：`我收到一个新素材包在 ~/Downloads/xxx.tar.gz，帮我安全导入，不要覆盖我原来的自定义素材`
