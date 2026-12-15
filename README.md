# 数字人口播工作台（Digital Human Video Studio V1.1）

面向保研 / 教育咨询垂类的**竖屏数字人口播成片独立工作台**：支持从直播文字稿或直播录屏音视频离线自动转写出发，经 AI 母料拆解、多角度衍生创作、人工审稿与成片审核双闸门、清透播客母带配音、离线词级字幕对齐、防重实拍空镜与结构化信息卡编排、稀疏锚点对口型与本地 0 dB 无损混音渲染，稳定产出可直接发布的 `1080×1920` **短（~75s）/ 中（2–3分）/ 长（4–6分）** 数字人口播成片。

> **免命令行客户交付**：内置 [AGENTS.md](AGENTS.md) 运维规范与 [docs/CUSTOMER_AGENT_PROMPT.md](docs/CUSTOMER_AGENT_PROMPT.md) 提示词模板，非技术客户只需把仓库链接和提示词交给自己的 AI Agent，即可自动完成全新独立部署、无损升级、回滚与故障自检。

---

## V1.1.0 核心能力与实测基线

| 维度 | V1.1.0 实现与验收标准 |
| --- | --- |
| **三档时长成片** | **短片（~75s）**、**中视频（2–3 分钟，含信息卡与章节条）**、**长口播（4–6 分钟，分段并行渲染 + 多章导航）**，单条均输出 `1080×1920` / `25fps` / H.264 + AAC |
| **双对口型引擎** | 支持在网页「设置」一键切换 **WaveSpeedAI**（默认推荐·几乎免排队，短片总费约 ¥2.5–2.7、中片约 ¥3.6–4.4、长片约 ¥7.5）与 **RunningHub**（低成本/V1.0 老客户兼容，短片约 ¥1.1–1.3；老客户升级自动保留） |
| **音频与成片红线** | 近麦干声克隆 + FredTalk 清透母带（严禁 `voice_modify`）、`pan=stereo\|c0=c0\|c1=c0` 零衰减展开、`-32 dB` 侧链避让 BGM、实测 RMS `-15.5 ~ -15.2 dB` / 零削波 / 音画同步差 `0.000s` |
| **新手 API 引导与安全** | 五家服务商（Atlas Cloud / DeepSeek / MiniMax 国内站 / WaveSpeedAI / RunningHub）均提供官方直达链接、3 步操作指引、防填错提示与 **「内存中免费验证通过后再保存」**（原子 `0600` 写入，失败绝不覆盖有效旧密钥） |
| **本机能力实测门禁** | 安装与升级前自动执行真实 `faster-whisper small` 离线中文推理与 FFmpeg/简体中文字体/信息卡渲染实测；支持一键修复损坏模型缓存与生产前免费预检（未就绪提前拦截，绝不先锁稿或误扣费） |
| **直播自动转录与多轮返工** | 支持上传 `.txt/.srt/.md/.vtt` 或 `.mp4/.mov/.m4a/.mp3` 自动离线转录去重；成片审核支持 `@` 精准改词、3 级改动范围选择、局部低成本返工、字幕/底部 AI 声明/双轨实时混音 ¥0 重渲与失败自动回滚 |
| **程序与数据分离 + 无损升级** | 独立安装于 `~/DigitalHumanStudio/`（`app/` 程序与 `data/` 客户数据彻底分离），强制 `.sha256` 校验、全任务活跃拦截、`0600` 无密钥元数据备份、候选 venv 隔离与事务级失败回滚 |

> **平台实测边界说明**：V1.1.0 已在 **Apple Silicon (arm64) macOS** 上完成独立安装、离线 Whisper 推理、本地渲染与 `v1.0.1 → v1.1.0` 升级回滚实机验收；Intel Mac 与较旧 macOS 遵循标准 Python 3.11–3.12 预编译轮子与 Homebrew FFmpeg 路径，但本版本尚未在物理 Intel Mac 上做实机验证。

---

## 快速入口

- **客户 / AI Agent 首次安装与日常运维**：见 [AGENTS.md](AGENTS.md) 与 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
- **复制给客户 AI Agent 的安装 / 升级提示词**：见 [docs/CUSTOMER_AGENT_PROMPT.md](docs/CUSTOMER_AGENT_PROMPT.md)
- **客户图文使用指南**：见 [docs/CUSTOMER_GUIDE.pdf](docs/CUSTOMER_GUIDE.pdf)（源文件 [docs/customer_guide.html](docs/customer_guide.html)）
- **音频与成片质量红线标准**：见 [docs/audio_standard.md](docs/audio_standard.md)
- **开发模式本地启动**（仅面向仓库开发者）：
  ```bash
  bash studio/start.sh
  # 后端 API :8790 + 前端开发服 :5174（独立 Release 包内置预构建前端，单端口 :8790 运行）
  ```

---

## 仓库核心目录

```text
.
├── VERSION                              # 当前版本号（1.1.0）
├── AGENTS.md                            # 客户 AI Agent 运维与升级标准 SOP
├── deploy/                              # 独立安装、启动/停止、能力自检、无损升级与白名单打包
│   ├── _env.sh                          # 统一 PATH 与无 python3 路径 bootstrap
│   ├── install.sh                       # 独立安装（Python 3.11–3.12 隔离 venv + 离线模型 + 能力门禁）
│   ├── start.sh / stop.sh               # 安全启停与全任务拦截
│   ├── doctor.py                        # 分层诊断（--fast / --full / --runtime-gate / --repair）
│   ├── update.py                        # 免 403 拉取、SHA256 校验、事务升级与完整回滚
│   ├── migrate_data.py                  # 无损数据迁移（保留 RunningHub、抢救金牌范文、收紧备份权限）
│   ├── build_release_bundle.sh          # 严格白名单 Release 打包与零泄露审计门禁
│   └── fixtures/selftest_zh.wav         # 离线 Whisper 中文推理自检样本
├── studio/                              # 工作台后端（FastAPI :8790）与极简前端（React 19 + Tailwind v4）
├── pipeline/
│   ├── render/                          # 1080×1920 竖屏包装、简体中文字体动态发现与结构化信息卡渲染
│   └── v4/                              # 核心生产、返工、离线对齐、环境就绪与服务商核验模块
├── configs/                             # 账号结构模板、金牌范文基准、红线音频规范与工作台默认配置
├── scripts/                             # 授权素材包导出/导入（asset_pack.py）、MiniMax 音色克隆等工具
├── docs/                                # 部署手册、客户指南 PDF、Agent 提示词与音频/渲染规范
└── tests/                               # 自动化回归测试套件（V1.0 部署 / V5 多时长 / 返工 / V1.1 加固）
```
