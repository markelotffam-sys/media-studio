# Media Studio

> **Local-first, source-preserving video editing & RAW photo curation CLI + Agent Skills**  
> 本机优先、忠于原片的音视频整理剪辑与相机 RAW 联选显影工作台（含可移植给 AI Agent 的双技能包）。

<details>
<summary>English Overview (for international users & coding agents)</summary>

**Media Studio** is a deterministic local media workflow toolkit designed for both humans and AI agents (Codex, Claude Code, Antigravity, Cursor).

- **Multi-source Video Editing (`video-ingest-edit`)**: Import or read-only reference clips from phones, AI glasses, and cameras; normalize clocks & device tags; generate low-res proxies, 5×4 timestamp contact sheets, and local Whisper subtitles; review cut proposals, transitions, blur masks, and mutes in a browser HTML timeline; export lossless cuts or normalized H.264/H.265/ProRes renders via FFmpeg.
- **RAW + JPG Photo Curation (`raw-photo-curator`)**: Pair RAW and JPEG files (`01_inbox/` or read-only `--source DIR`), browse local filterable contact sheets (supports 1,000+ photos with relative lazy previews), co-review crops (CCW-positive angles) and RawTherapee `.pp3` trial renders in merged HTML review pages, and incrementally export verified full-res JPG/TIFFs + PP3 recipes, CSV manifests, SHA-256 verified ZIPs, and optional lazy-loaded galleries.
- **Strict Non-Generative Policy**: Original files remain read-only; no AI frame interpolation, upscaling, beautification, inpainting, or generative pixel edits.
- **For AI Contributors**: See [AGENTS.md](AGENTS.md) and [SPEC.md](SPEC.md).

</details>

## 项目定位与工作流

在本地整理手机、AI 眼镜、相机拍出来的视频与 `JPG + RAW` 成对照片。所有原片只读保护，剪辑与构图决定由人工在本地网页中审核，RAW 显影只交给开源引擎 `rawtherapee-cli`。**不做生成式重绘、扩图、美颜、AI 超分或 AI 补帧。**

```text
[01_inbox/ 或外部 --source 只读目录]
        │
        ├─▶ 1. 索引与线索分析 (photo index / video ingest + analyze)
        │      生成缩略预览、EXIF/时间线、5×4 时间戳拼图、草稿提案
        │
        ├─▶ 2. 本地交互网页审片 (review.html / crop_review.html / tune_review.html)
        │      人机逐项勾选、对比原片与效果、导出确认 JSON (import-decisions)
        │
        └─▶ 3. 高保真确定性输出 (03_output/)
               ├─ 视频：FFmpeg 无损直切或跨设备规范化拼接 (+ 局部模糊/消音/字幕)
               └─ 照片：RawTherapee 从原始 RAW 全分辨率显影 (+ .pp3 / CSV / ZIP / 画廊)
```

## 给 AI Agent 安装 Skill（可选，强烈推荐）

仓库内自带两套标准 Agent Skills，可直接复制进你的 AI 工具技能目录（支持 Claude Code / Codex / Antigravity / Cursor 等）：

- 视频工作流：[skills/video-ingest-edit](skills/video-ingest-edit/SKILL.md)
- 照片工作流：[skills/raw-photo-curator](skills/raw-photo-curator/SKILL.md)

确保当前环境已安装 `media-studio` CLI 后，把 `skills/` 下的两个目录整体复制到你的 Agent 技能目录（例如 `~/.agents/skills/` 或 `~/.claude/skills/`）：

```powershell
# Windows PowerShell 示例（按你使用的 Agent 技能根目录调整目标路径）
Copy-Item .\skills\video-ingest-edit  "$HOME\.agents\skills\video-ingest-edit"  -Recurse -Force
Copy-Item .\skills\raw-photo-curator  "$HOME\.agents\skills\raw-photo-curator"  -Recurse -Force
```

装好后无需背命令，直接用自然语言配合技能名即可驱动完整流程，例如：
- **整理剪辑视频**：`用 video-ingest-edit 帮我整理并剪辑这批素材，按第一视角 POV 连贯节奏保留过程，遇车牌或手机屏幕优先打码，先出审片页给我确认。`
- **选片与 RAW 调色**：`用 raw-photo-curator 对 "你的外部相册路径" 做只读索引并生成选片页，我挑完之后再逐组确认构图和 RawTherapee 试调效果。`

> 给 AI 开发者/协作者看：仓库根目录的 [AGENTS.md](AGENTS.md) 说明了架构红线、模块分工与测试命令；[SPEC.md](SPEC.md) 记录了完整规格。

## 安装与路径

需要 Python 3.10+。从项目目录运行以下命令。

```sh
python -m pip install -e ".[photo,test]"
media-studio doctor
media-studio workspace init
```

- 视频需要 PATH 上的 ffmpeg 和 ffprobe。使用支持 `-/filter_complex` 和 `scale=...:reset_sar=1` 的完整构建（本轮验证 FFmpeg 9.0.2）。拼图、审片和剪辑使用 libx264、drawtext、subtitles、xfade、acrossfade、sendcmd、drawbox、lut、boxblur、maskedmerge、aeval、zscale 和 tonemap。转码 HEVC 需 libx265，ProRes 需 prores_ks。
- ExifTool 用于读取拍摄信息与 RAW 内嵌 JPG。缺失时，视频使用 ffprobe 和修改时间，JPG 用 Pillow 尝试读取 EXIF。
- RAW 试调和导出需要 rawtherapee-cli。Windows 下 `doctor` 和实际处理都优先使用 PATH，并在 Program Files 和当前用户的 LocalAppData/Programs 内查找 ExifTool 与 RawTherapee。程序使用 [RawTherapee 命令行参数](https://rawpedia.pixls.us/command-line_options/) 和 [PP3 键名](https://github.com/RawTherapee/RawTherapee/blob/dev/rtengine/procparams.cc)。请在目标版本用样片核对裁切、镜头数据库匹配和 EXIF。
- `pip install -e .` 可只装核心。可选组 `photo` 提供 Pillow 构图预览，`vision` 提供 OpenCV 评分，`speech` 提供 faster-whisper。没有 Pillow 和 OpenCV 时仍可索引，页面会提示缺图。doctor 输出安装建议。
- 工作区优先级依次为 `--workspace PATH`、环境变量 `MEDIA_STUDIO_WORKSPACE`、当前目录 `config.toml` 顶层的 `workspace = "./my-media"`、默认 `./media-workspace`。相对路径以执行命令时的当前目录为基准。可将参数放在命令末尾。

把素材放进工作区的 `01_inbox/`（或在 `video ingest` / `photo index` 中通过只读 `--source DIR` 直接指向外部相册/素材目录）。所有中间文件在 `02_work/`，成品在 `03_output/`。操作前备份原片。相同批次再次渲染会替换同名成品，需保留版本时先另存。不要在工作区中设置链接或并发写同一批素材。

## 视频

```sh
media-studio video ingest --dry-run
media-studio video ingest
media-studio video analyze --no-transcribe
# 查看拼图与原始代理，编辑 02_work/video/edl.json
media-studio video review-page
# 在本地打开 02_work/video/review.html，逐项核对并导出 JSON
media-studio video review-page --selection video-confirmation.json
# 处理完所有待确认项后渲染
media-studio video render
```

导入按 SHA-256 去重，只复制新内容。带时区的时间先转本地时间再命名。`manifest.json` 记录 `creation_time_raw`、`filename_time`、`taken_local`、`time_source`，方便核对跨设备时钟。自动识别失败用 Camera，手动覆盖时在预演和导入命令都加 `--device Cam_2`，标签限 1–32 个英文字母、数字或下划线。VFR 为平均与标称帧率比较得到的提示。

`02_work/video/analysis/` 内有代理和按时长调整步长的 5×4 拼图。`sheets.json` 列出每页范围和各格源片时间，含首末帧。Windows 找不到字体时跳过时间水印并报告警告。静音和场景变化只用于提示。转写默认尝试本地缓存的 base 模型，可指定 `--model PATH` 或 `--no-transcribe`。重复分析写入 edl.proposed.json，保留已有 edl.json。字幕初稿按原始顺序拼接计时，剪辑后请重排。

第一视角连续记录应优先保留完整动作，紧凑剪辑也要避免碎切。短暂隐私可在单条 clip 添加 `blur_regions` 和 `mute_ranges`，关键帧用原片秒数和目标画布上归一化的左上、右下角。`transitions` 逐接点设置，仅大跨度变化使用叠化。`edges` 独立控制片头淡入与片尾淡出。参见 [剪辑节奏](skills/video-ingest-edit/SKILL.md)、[EDL 契约](skills/video-ingest-edit/references/edl.schema.json) 和 [完整示例](skills/video-ingest-edit/references/normalization.md)。

`review-page` 先生成本地低码率 `review.preview.mp4`，页面可定位接点和隐私区间，也可查看未经处理的原段。导入会写入 `review.confirmation.json`，未提及的决定保留。清单、片段、字幕或预览变更时旧确认失效。重新生成页面后再审。导入不会改写 EDL 或自动导出，旧版直接 `render` 流程仍可用。详见[审片与隐私检查](skills/video-ingest-edit/references/review-privacy.md)。

输出目录为 `03_output/video/`。无损直切可能带关键帧前滚，删除敏感内容或需要精确边界请用 `--mode normalized`。含遮挡、消音、淡化或烧录时自动规范化，强制直拷会报错。核对 render_report.json 的帧数与音轨时长，并在原尺寸成片核查遮挡、消音、同步及 HDR 到 SDR 的效果。

## 照片

```sh
media-studio photo index
media-studio photo review-page
# 打开 02_work/photo/review.html，勾选并导出 JSON，再传入实际下载路径
media-studio photo review-page --selection selection.json
# 将 ID 换为页面中的照片编号
media-studio photo crop-preview --id ID --crop 0.1 0.1 0.8 0.8 --angle 1 --ratio 3:2
media-studio photo crop-review
# 在 crop_review.html 审阅构图，导出 crop_decisions.json
media-studio photo import-decisions --input crop_decisions.json --dry-run
media-studio photo import-decisions --input crop_decisions.json
media-studio photo tune --id ID --exposure 0.3 --saturation 1 --hl-recovery Coloropp --sharpening
media-studio photo tune-review
# 在 tune_review.html 确认试调，导出 tone_decisions.json
media-studio photo import-decisions --input tone_decisions.json --dry-run
media-studio photo import-decisions --input tone_decisions.json
media-studio photo export --name source --csv --zip --gallery --dry-run
media-studio photo export --name source --csv --zip --gallery
```

- 照片索引、审片页、试调图和 session.json 在 `02_work/photo/`。若不想把几十 GB 的 RAW 复制进 `01_inbox/`，可运行 `media-studio photo index --source DIR` 以只读模式直接索引外部目录（`photo_index.json` 会记录 `source_root`，后续 `tune` / `finalize` / `export` 自动沿用，且 `workspace clean` 永不触碰外部目录）。同目录内优先按基名配对，其次按唯一拍摄时间配对。2 秒内的连续照片按机型聚组。清晰度和曝光标签是可复核的规则建议，Agent 可在 photo_index.json 中补充 recommendation 与 reasons。建议不会自动选片或删除照片。
- 审片页支持文件名或编号搜索，用逗号分隔多项。点击照片放大，← → 翻图，F 固定或取消参考图，空格勾选当前照片，Esc 关闭。80 张以内内嵌预览，超过 80 张需保留页面旁的 previews 文件夹。拍摄时间优先保留小数秒，分组不代表相机开启了连拍模式。
- 构图示意基于审片 JPG，用 `x y w h` 表示左上角和宽高，范围 0 到 1。目标比例居中内接。预览与试调的 `--angle` 都以逆时针为正。RAW 实际可用边缘、镜头校正及拉直可能与示意有偏差，务必以试调为准。JPG 单片可审阅，不能显影导出。
- 索引中的 raw_size 是元数据尺寸。首次传入裁切或比例时，tune 用 RawTherapee 临时显影一张未缩放的中性 JPG，以 Pillow 读取显示方向下的实际宽高，按 RAW 哈希和引擎版本信息缓存在 `02_work/photo/dimensions/`。命令返回的 measured_sizes 可用于核对。已知实际显影尺寸时可用 `--size 宽 高` 跳过测量。
- 两种合并页均支持 `--id ID1 ID2` 与 `--groups groups.json`（ID 到组名的映射）。在当前试调版本上明确同意才可导出，也可手动执行 `media-studio photo finalize --id ID`。取消勾选或重新试调只撤销对应照片的定稿。
- 每次 tune 从中性配方开始，依次叠加 `--preset FILE.pp3` 的调色部分、组内命令参数、`--overrides edits.json` 的单张参数、已确认几何与预览缩放。外部修改的草稿须先保存为预设或明确用 `--reset-style` 放弃。暗光组可用 `--denoise-luma 38 --denoise-detail 65`，例外可写 `{"ID2":{"denoise_luma":40}}`。白平衡建议同时指定色温与色调。更多示例见[照片工作流](skills/raw-photo-curator/SKILL.md)。
- export 默认按 ID 命名，原名交付用 `--name source`，统一加 ID 后缀用 `--name source-id`。输出 JPEG 质量 95 或 `--format tiff` 16 位，附原尺寸 PP3。可单独选用 `--csv` 清单、`--zip` 逐项校验的压缩包及 `--gallery` 本地画廊。核对 `02_work/photo/export_verification.json` 和 `photo_stats.json`。分享前检查 EXIF、GPS 和其他隐私信息。

## 清理与测试

```sh
media-studio workspace clean
media-studio workspace clean --scope all --dry-run
python -m pytest -v
```

clean 默认仅列出 02_work 下待递归删除的项目，`--scope inbox` 指向原片，`--scope all` 包括工作文件和原片。只有在用户已取走成品、确认备份及清单后，才可为相同范围显式加上 `--yes`。三个顶层目录和 03_output 内容均保留。

测试还可使用 `python -m unittest discover -s tests`。外部 RAW 引擎和 EXIF 工具有模拟测试，真实视频测试需要完整 FFmpeg 构建。可选 Node.js 18+ 用于离线检查审片页导出。两套 [视频](skills/video-ingest-edit/SKILL.md) 和 [照片](skills/raw-photo-curator/SKILL.md) Skill 可整目录复制到支持 Agent Skills 的工具，运行环境中需安装此 CLI。
