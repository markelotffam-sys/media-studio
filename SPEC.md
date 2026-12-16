# Media Studio — 高保真视频整理剪辑与 RAW 照片交互工作流规格书 (`SPEC.md`)

> 本文档是 `media-studio` 工程实现与后续开源演进的单一真源（Single Source of Truth）。

---

## 1. 核心定位与不可妥协的红线

构建一套**本地优先、忠于原始素材、支持人机逐步交互确认**的个人影像后处理工具链与可移植 Agent Skills：
- **目标 A（多源视频整理与剪辑）**：快速导入手机、AI 眼镜、摄像机拍摄的原始视频，统一元数据重命名，配合 AI（含原生多模态音视频理解）与人工确认剪去冗余片段，高保真拼接成片并支持添加转场与字幕。
- **目标 B（相机 JPG+RAW 联选与交互调色构图）**：对相机 SD 卡导出的 JPG+RAW 成对素材先联选淘汰废片，再与用户逐步交互确认每张（或每组）照片的构图裁切与色调方向，最后基于原始 RAW 无损渲染导出成片。
- **目标 C（开源友好与可移植 Skill 化）**：代码与 `SKILL.md` 从第一天起遵循开源仓库规范，路径完全解耦，不含本机硬编码路径或个人隐私数据。

### 绝对红线（Hard Constraints）
1. **忠于原片，严禁二次创造**：
   - 视频禁止使用 AI 补帧、AI 超分、美颜、生成式画面修改/扩充。
   - 照片禁止使用大模型直接生成/重绘像素，也禁止用 Pillow/OpenCV 简易滤镜替代 RAW 引擎显影；所有调色与构图最终输出必须通过专业开源 RAW 引擎（首选 `rawtherapee-cli` + `.pp3` 侧车文件）从原始 RAW 渲染。
2. **原始素材只读保护**：
   - 统一入口目录 `01_inbox/` 仅作只读源，任何脚本不得原地修改或删除 `01_inbox/` 中的原文件（除非用户显式执行带确认的清理命令）。
   - 所有批量重命名、迁移、清理操作均须提供 `--dry-run` 预览能力。
3. **路径解耦与跨平台**：
   - 严禁在代码、测试或 `SKILL.md` 中硬编码个人本机绝对路径。
   - 工作空间目录通过 CLI 参数 `--workspace`、环境变量 `MEDIA_STUDIO_WORKSPACE` 或配置文件 `config.toml` 解析（默认 `./media-workspace`）。
   - 所有文件路径统一使用 `pathlib.Path`，外部二进制通过 `shutil.which()` 查找。

---

## 2. 仓库与工作空间目录结构

### 2.1 开源代码与 Skill 仓库结构（`shared-projects/media-studio/`）

```text
shared-projects/media-studio/
├── SPEC.md                          # 本规格文档
├── README.md                        # 安装、依赖说明与快速上手
├── LICENSE                          # MIT License
├── pyproject.toml                   # Python 3.10+ 包配置与 CLI 入口 `media-studio`
├── skills/
│   ├── video-ingest-edit/
│   │   ├── SKILL.md                 # 视频工作流 Skill 契约
│   │   └── references/              # EDL schema 与跨设备规范化说明
│   └── raw-photo-curator/
│       ├── SKILL.md                 # 照片选片与交互调色构图 Skill 契约
│       └── assets/                  # 中性基础 .pp3 模板与本地 HTML 审片页模板
├── src/
│   └── media_studio/
│       ├── __init__.py
│       ├── cli.py                   # 统一 CLI 入口 (doctor, video ..., photo ..., workspace ...)
│       ├── config.py                # 工作区路径与安全校验
│       ├── doctor.py                # 外部依赖探测 (ffmpeg, ffprobe, exiftool, rawtherapee-cli, python packages)
│       ├── workspace.py             # 01_inbox / 02_work / 03_output 初始化与安全清理
│       ├── video/
│       │   ├── ingest.py            # 只读导入、哈希去重、元数据解析与规范重命名
│       │   ├── analyze.py           # 代理视频、带时间戳关键帧拼图、静音/场景分析、字幕草稿钩子
│       │   ├── timing.py            # 逐接点重叠及整数帧、采样点计算
│       │   ├── privacy.py           # 动态遮罩与平滑消音
│       │   ├── review.py            # 本地带效果审片预览与确认导入
│       │   ├── review.html          # 源码与 wheel 共用的页面模板
│       │   └── render.py            # 按 edl.json 无损直切或规范化拼接、转场与字幕渲染
│       └── photo/
│           ├── index.py             # JPG+RAW 强成对绑定、EXIF 抽取、清晰度/曝光/连拍聚簇初筛
│           ├── review.py            # 生成 1280px 审片图与本地静态 HTML 交互选片/确认页面
│           ├── pp3.py               # .pp3 INI 配方读写（白平衡/曝光/高光/阴影/对比度/裁切/旋转）
│           └── render.py            # 构图对比图绘制 + 调用 rawtherapee-cli 渲染试调预览与全分辨率导出
└── tests/                           # 完整单元测试（外部重型 CLI 工具支持 mock 与条件跳过）
```

### 2.2 统一素材流转目录（固定存放地点，用完即删）

用户在工作流中只需与一个固定目录交互（通过 `--workspace` 或 `MEDIA_STUDIO_WORKSPACE` 指定，默认为 `./media-workspace/`）：

```text
<workspace>/
├── 01_inbox/     # [唯一入口] 用户把手机/AI眼镜/相机视频，或 SD 卡 JPG+RAW 直接丢进来
├── 02_work/      # [临时工作区] 规范重命名副本、manifest.json、代理视频/小图、edl.json、.pp3 草稿、HTML 审片页
└── 03_output/    # [唯一出口] 最终成品视频(+字幕)与 RAW 导出高清成片(+最终 .pp3 配方)
```

生命周期：`放入 01_inbox` → `AI + 脚本处理并逐步确认` → `从 03_output 拷走成品` → `清空 01_inbox 与 02_work`（支持 `media-studio workspace clean --dry-run` / `--yes`）。

---

## 3. 核心功能详细规格

### 3.1 环境自检与工作区命令
- `media-studio doctor`：检查 `python`、`ffmpeg`、`ffprobe`、`exiftool`、`rawtherapee-cli` 及可选 Python 依赖（如 `faster-whisper`、`opencv-python`/`Pillow`），输出 JSON 或清晰表格，对缺失工具给出 `winget` / `brew` / `apt` 安装指引。
- `media-studio workspace init [--workspace PATH]`：创建 `01_inbox`、`02_work`、`03_output`。
- `media-studio workspace clean [--workspace PATH] [--scope work|inbox|all] [--dry-run] [--yes]`：默认 `--dry-run` 列出待删清单；仅在显式 `--yes` 时执行删除，且支持保留目录骨架。

### 3.2 视频工作流（`video-ingest-edit`）
1. **导入与重命名（`media-studio video ingest`）**：
   - 扫描 `01_inbox` 中的视频文件（`.mp4`, `.mov`, `.m4v`, `.mkv`, `.avi`, `.mts`, `.mxf` 等）。
   - 依次尝试 DateTimeOriginal、Apple QuickTime creationdate、creation_time、CreateDate、文件名时间、文件 mtime。带时区时间先用 `astimezone()` 转成本地时间，无时区按相机钟面读数。文件名识别 YYYYMMDD 和 HHMMSS，可用短横线、下划线、空格或 T 分隔。新记录保留 `creation_time_raw`、`filename_time`、`taken_local`、`time_source` 和兼容字段 `taken`。
   - 自动识别 iPhone、Glasses 和已知相机型号，未匹配回退 Camera。`--device TAG` 手动覆盖本批新导入项，限 1–32 个英文字母、数字或下划线。SHA-256 去重，保留已导入文件名。
   - **复制**（不删除源文件）至 `02_work/video/clips/` 并重命名为 `YYYYMMDD_HHMMSS_<DeviceTag>_<Seq>.<ext>`，生成 `02_work/video/manifest.json` 记录原路径、哈希与流信息（编码、分辨率、帧率、是否 VFR、像素格式、色彩空间、音频采样率/声道）。
2. **智能分析与 EDL 生成（`media-studio video analyze`）**：
   - 生成低码率代理视频及按原片 PTS 采样的 5×4 时间戳拼图，单格等比缩放后补边。步长为 `min(5, ceil(时长秒数 / 120) / 2)` 秒，另保留首末帧。`analysis/sheets.json` 逐页记录素材 ID、相对文件名、步长、首末帧时间和采样时间数组。保留旧版 `analysis.sheet` 首图引用。Windows 缺少字体时跳过 drawtext 并警告。
   - 检测静音/低音量片段（通过 FFmpeg `silencedetect`），若安装 `faster-whisper` 则生成带词/句级时间戳的字幕草稿 `.srt`（未安装时优雅降级并提示）。
   - 输出标准 `02_work/video/edl.json`（含待裁剪片段 `clips`、`keep_ranges`/`cut_ranges`、转场设置、字幕文件引用、导出模式），供人与 AI 共同审核确认。
3. **剪辑提案与本地审片（`media-studio video review-page [--selection JSON]`）**
   - POV 连续记录单段至少 30 秒，建议 90–300 秒或完整路线，同场景间隔 ≤15 秒合并。紧凑剪辑单段至少 5 秒，建议 8–25 秒，间隔 ≤3 秒合并。仅在隐私安全的前提下合并。短素材或必要例外记录理由交用户确认。这些是 Skill 提案约束，CLI 仍支持精确短段。
   - `review.html` 与 `review.preview.mp4` 位于 `02_work/video`。使用原片生成低码率预览，按裁剪后片段、删除项、接点、首尾及隐私位置导航。原始代理链接标明未经处理。模板通过包资源加载，不依赖当前目录。
   - 页面导出 `version`、`edl_sha256`、`segments`、字幕与预览哈希、`confirmed` 和 `pending`。导入到 `review.confirmation.json` 时验证源片哈希、预览、清单、片段明细、字幕和 ID；拒绝过期、重复或冲突的决定。部分导入保留未提及项，显式 pending 撤销勾选。版本变化后无参数重建，重置确认并提示。保持 EDL 不变，导入与成片渲染相互独立。
4. **高保真渲染（`media-studio video render`）**
   - 支持两种模式（也可由 `edl.json` 自动判断）：
     - **`lossless`（同源纯裁剪/直切拼接）** 仅在流参数一致、无指定目标、无隐私处理、无淡化且无硬烧字幕时使用 `ffmpeg -c copy`。直拷可能有前滚，隐私删段需明确选择规范化。
     - **`normalized`（跨设备混剪 / 转场 / 烧录字幕）**：根据 `ffprobe` 探测结果构建标准化 `ffmpeg` 滤镜链——统一目标分辨率（等比缩放+黑边，不拉伸裁变形）、统一 CFR 帧率、统一音频为 `48kHz stereo`、规范处理 HDR/HLG 到 SDR Rec.709（或保持一致色彩标签），转场仅限克制的硬切或短时长 `xfade`（如 `fade`），字幕支持外挂 `.srt` 或矢量 `.ass` 烧录；编码采用高码率低损参数（默认 H.265/H.264 `crf 15` 或 `prores`）。
   - 依据 [EDL 契约](skills/video-ingest-edit/references/edl.schema.json) 和[规范化样例](skills/video-ingest-edit/references/normalization.md) 执行。先取保留区间再扣除删除区间。`transitions` 按实际 N 段列 N−1 项。默认硬切，仅明确的大跨度切换可逐点指定短叠化。禁止提案全片统一批量叠化。原有单数 `transition` 继续兼容。`edges.intro/outro` 在合成后分别对画面和原声淡入淡出。
   - `clips[].blur_regions[].keyframes` 记录 `[原片秒数, 左, 上, 右, 下]`。后四项为补边后输出画布的归一化坐标，线性插值并向外取偶数边界。采用 sendcmd、drawbox、lut、boxblur、maskedmerge，所有颜色平面同步遮挡。`clips[].mute_ranges` 使用原片秒数，aeval 在区间外各做 12 ms 平滑过渡。两者均在接点合成前应用。未知隐私或滤镜指令、无效坐标及越界时间必须拒绝。
   - 规范化与预览通过 `-/filter_complex` 加载临时滤镜脚本。采用有理数帧率，逐段和逐接点对齐到整数帧，按绝对帧位置折算 48 kHz 采样点，避免累积误差。核对实际帧数、视频时长、音频时长（容差一个 AAC 包加 1 ms）、流起点和流参数，验证通过再替换输出。
   - 输出到 `03_output/video/`，`render_report.json` 记录实际命令和校验结果。规范化时另存滤镜图文本、脚本摘要、帧数、计划音频采样数和各段位置。临时脚本随本次调用清理。最终交付前依[审片与隐私检查](skills/video-ingest-edit/references/review-privacy.md) 复看全分辨率成片。

### 3.3 照片工作流（`raw-photo-curator`）
1. **JPG+RAW 成对索引与初筛（`media-studio photo index`）**：
   - 扫描 `01_inbox` 中的照片，识别主流相机 RAW（`.arw`, `.cr2`, `.cr3`, `.nef`, `.raf`, `.orf`, `.rw2`, `.dng`, `.pef`）与 `.jpg/.jpeg`。
   - 按 `目录+基名`（及 EXIF 拍摄时间回退）强绑定成对，建立 `02_work/photo/photo_index.json`（标明 `paired` / `raw_only` / `jpg_only`）。
   - 自动抽取预览图（优先机内 JPG，其次提取 RAW 内嵌预览）并缩放为 `1280px` 审片图存入 `02_work/photo/previews/`。
   - 若可用 OpenCV/Pillow，计算本地确定性质量指标：清晰度分数（Laplacian 方差）、直方图高光溢出与死黑比例、按时间阈值（如 2 秒内）连拍聚簇 `burst_group_id`。
2. **本地交互审片页生成（`media-studio photo review-page`）**：
   - 生成单文件静态 HTML 页面（`02_work/photo/review.html`），按连拍分组展示缩略图、EXIF（焦距/光圈/快门/ISO）、清晰度与曝光告警标签、AI 推荐标签（`keep` / `candidate` / `reject`）及理由。
   - 用户可在页面上勾选最终入选照片并导出勾选 JSON（或直接把选定 ID 回填 `session.json`）。
3. **交互式构图与调色（`media-studio photo crop-preview` / `tune`）**：
   - **构图预览**：输入目标照片 ID、裁切框（归一化 `[x, y, w, h]`）、旋转拉直角度 `angle` 及目标比例，生成左（原图+三分线+裁切框叠加）右（裁切后效果）对比预览图，供用户确认或微调。
   - **`.pp3` 配方管理**：通过 `ConfigParser`（保持键名大小写与 RawTherapee INI 兼容）精确读写中性基础 `.pp3` 模板中的常用保真参数：
     - `[Exposure]`（曝光补偿、高光压缩、阴影恢复、对比度）
     - `[White Balance]`（色温、色调）
     - `[Rotation]`（拉直角度）
     - `[Crop]`（启用、坐标 `X/Y/W/H`、比例）
     - `[LensProfile]` / `[Vignetting]` 等镜头基础校正（按需启用）
   - **试调预览**：调用 `rawtherapee-cli` 按当前 `.pp3` 从**原始 RAW** 导出 `1600px` 试调图，与机内直出 JPG 并排展示（或在 HTML 对比页中支持滑块对比），供用户逐张/逐组确认微调。
4. **定稿批量导出（`media-studio photo export`）**：
   - 仅对 `session.json` 中标记定稿的照片，调用 `rawtherapee-cli` 从原始 RAW 输出全分辨率成片（支持 `jpg` 质量 95 或 `tiff` 16-bit）到 `03_output/photo/`，并将对应最终 `.pp3` 一并复制到 `03_output/photo/` 留档（确保保留 EXIF）。

---

## 4. 验收标准

1. `pyproject.toml` 可通过 `pip install -e .` 安装，提供 `media-studio` CLI 命令。
2. `media-studio doctor` 与 `media-studio workspace init/clean --dry-run` 可在当前环境实际跑通。
3. 针对 `ffmpeg`、`ffprobe`（可真实测试合成测试视频）以及 `exiftool`、`rawtherapee-cli`（支持 mock 与真实调用分支），提供完备且全部通过的 `pytest` 单元测试。
4. `skills/video-ingest-edit/SKILL.md` 与 `skills/raw-photo-curator/SKILL.md` 符合标准 Agent Skill 规范（含 YAML frontmatter、清晰触发条件、确定性 CLI 调用步骤与保真红线）。
