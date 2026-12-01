# 参考视频同款包装渲染器 (`render.py`)

读取统一时间线 JSON 与数字人/配音/空镜素材，输出对标参考视频版式的 **1080×1920 25fps H.264** 成片。文字全部使用 Python PIL 渲染后叠加，音频通过 `ffmpeg` 混音（支持 BGM 按 `bgm_gain_db` 压低并在人声处自动 sidechain ducking）。

---

## 用法

```bash
~/dsh_cache/.venv/bin/python ~/dsh_cache/pipeline/render/render.py <timeline.json> <out.mp4>
```

示例（生成 20 秒测试成片）：

```bash
~/dsh_cache/.venv/bin/python ~/dsh_cache/pipeline/render/render.py \
  ~/dsh_cache/pipeline/render/test_timeline.json \
  ~/dsh_cache/pipeline/render/test_out.mp4
```

时间线 JSON 格式见 `~/dsh_cache/specs/common.md` 的"统一时间线格式"：
- 支持相对路径（相对 `timeline.json` 所在目录）与 `~/` 路径展开。
- 若 `audio.voice` 为 `null` 或省略，自动从 `avatar.video` 抽取音轨。
- 若 `audio.bgm` 非空，按 `audio.bgm_gain_db`（默认 `-22` dB）衰减后用 `ffmpeg sidechaincompress`（`threshold=0.02:ratio=6:attack=50:release=400`）在人声出现时自动避让。
- 空镜 `visuals` 仅使用真实校园照片/空镜（如 `~/dsh_cache/pipeline/broll/images/photos/` 或 `~/dsh_cache/rh/scene/bgA_0.png`），不使用 AI 生成的主播形象。
- 结尾 `cta` 为抖音同款「片尾头像关注」全屏画面：支持 `cta.avatar_image`（占位使用从 `base06_1466_clean.mp4` 抽取的 [`cta_avatar.jpg`](./cta_avatar.jpg)）与 `cta.cta_text`（默认 `"记得关注点赞哦"`，可按平台替换）。

---

## 字体判断依据与授权

字体文件位于 [`fonts/`](./fonts/)：

| 用途 | 选用字体 | 字重 | 授权 | 判断依据 |
|---|---|---|---|---|
| 顶部主标题（第 1 行） | `NotoSansCJKsc-Bold.otf`（思源黑体 / Noto Sans CJK SC） | Bold | SIL Open Font License 1.1（免费可商用） | 从 `ref/frame_230.jpg` 放大特写比对，"这轮财富轨道的切换"中「轨」字平底直角钩、「的」字方折「勺」钩、「这/道」的斜点与平底走之底、`辶` 起笔折角与 Noto Sans CJK SC Bold 完全一致。 |
| 顶部副标题（第 2 行） | `NotoSansCJKsc-Light.otf` | Light | SIL OFL 1.1（免费可商用） | "已经悄悄进行了"中「了」字直竖锐钩、「进」字双横笔末端平切、笔画粗细比例与 Light 字重 + 1.5px 半透明暗边与柔和阴影一致。 |
| 英文小字标语 | 系统 `PingFang SC Medium`（回退 `HelveticaNeue` / `NotoSansCJKsc-Medium`） | Medium | macOS 系统内置字体 | 放大观察 `Cognition` 中的单层 `g`、双层 `a` 与斜杠 `/` 比例，与苹果 PingFang SC Medium（非 Noto Sans 自带双层 `g`）吻合。 |
| 逐句字幕 / 引导字 / 结尾 `cta_text` | `NotoSansCJKsc-Bold.otf` | Bold | SIL OFL 1.1（免费可商用） | "这不是给你灌鸡汤"、「改变命运的底牌」等放大特写显示字形骨架与笔画饱满度接近 Bold 级别（字幕 `67px` + `3px` 实黑描边；结尾 `cta_text` `87px` ≈ `1.3×` + `4px` 实黑描边）。 |
| 底部三行声明 | `NotoSansCJKsc-DemiLight.otf` | DemiLight | SIL OFL 1.1（免费可商用） | 字形、宽度及紧凑行距（`34px`）与参考底栏 `#868A96` 灰度特写一致。 |

---

## 版式常量（基于 `720×1280` 参考视频量测并按 `1.5×` 换算至 `1080×1920`）

所有常量定义在 `render.py` 顶部，可按比例自动适配其它画布尺寸：

| 元素 | 常量名 | 1080×1920 数值 | 占比 / 说明 |
|---|---|---|---|
| 画布与帧率 | `REF_W`, `REF_H`, `DEFAULT_FPS` | `1080 × 1920`, `25 fps` | 竖屏 9:16 |
| 深藏青背景渐变 | `BG_COLOR_OUTER` → `BG_COLOR_INNER` | `#0E1218` → `#1D2431` | 四角与上下边缘深色，中部微弱工作室光晕 |
| 中间画面窗口 | `WIN_X`, `WIN_Y`, `WIN_W`, `WIN_H` | `(0, 225, 1080, 1365)` | `Y = 11.7% H`, `H = 71.1% H`（底边 `1590`） |
| 窗口四边柔和暗角 | `WIN_FADE_TOP / BOTTOM / SIDE` | `235 / 155 / 44` px | `smoothstep` 渐隐到底色；上沿渐暗区承托副标题与英文标语 |
| 数字人中景构图 | `AVATAR_FACE_Y_RATIO`, `AVATAR_CLOSEUP_FACE_W` | `0.44`, `0.45` | MediaPipe 检测人脸；对特写底片自动微缩确保完整头部、上方留白与双肩入框，窄边距做镜面模糊过渡 |
| 顶部主标题（第 1 行） | `TITLE_L1_Y`, `TITLE_L1_SIZE` | `y=165`, `86px` | 超宽（`>960px`）自动等比缩小字号，柔和投影 |
| 顶部副标题（第 2 行） | `TITLE_L2_Y`, `TITLE_L2_SIZE` | `y=276`, `86px` | Light 字重 + `1.5px` 半透明暗边 + 柔和投影 |
| 英文小字标语 | `TAGLINE_Y`, `TAGLINE_SIZE` | `y=381`, `30px` | 叠于窗口上沿暗部 |
| 逐句字幕 | `SUB_CENTER_Y`, `SUB_FONT_SIZE`, `SUB_STROKE_W`, `SUB_MAX_CHARS` | `y=1178` (`61.4% H`), `67px`, `3px`, `≤14字` | Bold 字重 + `3px` 实黑描边 + 柔和投影；超 14 字自动折行并上移避让画中画；支持 `highlight` 亮黄 `#FFE438` |
| 引导字 `guides` | `GUIDE_FONT_SIZE` | `y=1178`, `72px` | 与字幕同样式（略大一号），与同时间段普通字幕互斥避免重复 |
| 空镜 `broll_full` | `VISUAL_FADE_SEC` | `0.15s` | 覆盖整个画面窗口并共享四边暗角；图片支持 `kenburns_in/out`、`pan_left/right`、`none`；视频静音循环播放 |
| 画中画 `broll_pip` | `PIP_W_RATIO`, `PIP_H`, `PIP_Y`, `PIP_RADIUS`, `PIP_BORDER_W` | `0.80` (`864px`), `340px`, `y=1240`, `R=24`, 边框 `4px` | 白色圆角细框，合成在窗口层内（底边随窗口暗角自然渐隐），`0.15s` 淡入淡出 |
| 结尾片尾头像关注 CTA | `CTA_AVATAR_DIAM`, `CTA_AVATAR_CY`, `CTA_RING_W`, `CTA_FOLLOW_BTN_DIAM`, `CTA_TEXT_Y`, `CTA_TEXT_SIZE` | 直径 `360px` (`1/3 W`), `y=810`, 粗白环 `11px` (`~3%`), 正下方圆钮 `88px`, 大字 `y=1150` (`87px`, `~1.3×` 字幕) | 全屏深藏青底（保留顶部标题与底部声明，不显示账号名/卡片）；`0.3s` 头像缩放出现，正下方压环关注标先红底 (`#FE2C55`) 白加号、`0.8s` 后水平翻转变为白底红 (`#FE2C55`) 对勾；下方粗黑体白字黑描边 `cta_text` |
| 底部声明 | `DISCLAIMER_TOP_Y`, `DISCLAIMER_FONT_SIZE`, `DISCLAIMER_LINE_STEP`, `DISCLAIMER_COLOR` | `y=1624` (`84.6% H`), `27px`, 行距 `34px`, `#868A96` | 紧凑三行居中灰色小字 |

---

## 实测性能与验收记录

- **测试输入**：[`test_timeline.json`](./test_timeline.json)（数字人 `~/dsh_cache/rh/final/final_calm_nofix.mp4` + 抽取音轨 [`test_voice.wav`](./test_voice.wav) + 真实校园空镜 `broll/images/photos/photo_01.jpg`、`photo_05.jpg`、`rh/scene/bgA_0.png` + 结尾头像占位 [`cta_avatar.jpg`](./cta_avatar.jpg)）。
- **渲染耗时**：507 帧（20.27s，1080×1920 @ 25fps）耗时 **51.85s**（**9.8 fps**）；按此速度渲染 2 分钟（3000 帧）成片约需 **5.1 分钟**（远低于 ≤10 分钟要求）。
- **输出校验**：[`test_out.mp4`](./test_out.mp4) 为 H.264 (`yuv420p`) `1080×1920` 25fps + AAC 44.1kHz 立体声，音画同步；并排与放大特写对比见 [`compare.jpg`](./compare.jpg)，结尾 CTA 三帧预览见 [`cta_preview.jpg`](./cta_preview.jpg)。

---

## 已知限制

1. **英文标语字体**：`PingFang SC Medium` 为 macOS 系统字体，跨平台迁移到 Linux 时会回退至 `NotoSansCJKsc-Medium.otf`（英文小写 `g` 会变为双层字形）。
2. **中文字幕折行**：按字符数（`≤14`）均衡折行，若单句夹杂大量窄英文单词/数字，视觉宽度会略窄于纯汉字 14 字。
3. **极近自拍底片边距**：对特写自拍底片缩小适配中景窗口时，左右约 10% 边距采用边缘反射高斯模糊自然延伸进暗角过渡区。
4. **单次同时段元素**：同一时刻同类型轨道（`broll_full`、`broll_pip`、`subtitles`、`guides`）默认取最先匹配的一条渲染。
