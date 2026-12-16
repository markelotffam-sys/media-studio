---
name: video-ingest-edit
description: 用本地 media-studio 整理手机、眼镜或相机视频，制作时间戳拼图，规划连续 POV 或紧凑剪辑，审核隐私遮挡、消音、转场和字幕，执行原片直切或跨设备高保真导出。
---

# 原片整理与剪辑

用户仅说“剪一下”时，先完成导入、分析与审片提案。用户确认方案后才从原片导出成片。未经授权不上传素材，禁止 AI 补帧、AI 超分、美颜、生成填充或重绘。

## 导入与分析

1. 运行 `media-studio doctor` 检查 ffmpeg、ffprobe，按用户指定的 `--workspace` 或 `MEDIA_STUDIO_WORKSPACE` 运行 `media-studio workspace init`。未指定时沿用 config.toml 或 ./media-workspace。默认只读 `01_inbox`。
2. 先运行 `media-studio video ingest --dry-run`（若素材在外部目录且不想先复制，可加只读 `--source DIR`），核对副本、重名与重复项，再按相同范围执行 `media-studio video ingest`。需要手动标识设备时，两次均加 `--device TAG`。检查 `02_work/video/manifest.json` 中的设备、方向、色彩、音轨及原始时间和本地时间。发现文件名时钟与元数据错位时核实叙事顺序。
3. 运行 `media-studio video analyze`，转写只使用本地缓存，可加 `--model PATH` 或 `--no-transcribe`。依据 `analysis/sheets.json` 逐页查看 5×4 拼图，对照代理与原声查验边界。静音、场景变化、拼图与转写仅作线索。缺少视听能力时标明待人工核对区间。

## 先选节奏，再确定剪点

优先采用用户明确的节奏。行走、骑行、通勤、第一视角体验默认采用 POV 连续记录，明确要精简或集锦时选紧凑剪辑。

| 档位 | 单段最短保留 | 建议时长 | 同场景间隔合并阈值 |
| --- | ---: | ---: | ---: |
| POV 连续记录 | 30 秒 | 90–300 秒或整段路线 | ≤ 15 秒 |
| 紧凑剪辑 | 5 秒 | 8–25 秒 | ≤ 3 秒 |

- 以扣除删除区间后的实际保留段检查下限。不得为凑建议时长拆开完整动作、对话、路段或环境声。短于下限先扩展或合并，整条素材过短、关键事件或用户指定例外要列理由确认。
- 同场景间隔在阈值内必须合并，先确保间隔未含明确要求删除或无法遮挡的内容。短暂隐私优先 `blur_regions` / `mute_ranges`，禁止为每次出现制造碎切。无法可靠保护时删除完整风险段并说明。
- 默认硬切，同一路线续拍保持直接衔接。禁止全片统一批量叠化。仅在昼夜变化、跨地点或其他明确大跨度切换处单独指定短叠化，片头和片尾另设 `edges`。

## 审核与输出

1. 阅读 [EDL 契约](references/edl.schema.json)、[规范化与样例](references/normalization.md) 和 [审片与隐私检查](references/review-privacy.md)。以原片秒数列保留、删除区间、理由、各接点与预计总时长。将待审方案写入 `02_work/video/edl.json`，保留已有人工决定，重复分析只从 `edl.proposed.json` 合并。剪辑后重新对齐字幕，核对人名与数字，烧录前征得明确同意。
2. 运行 `media-studio video review-page`，交付本地页面。用 `media-studio video review-page --selection FILE` 导入用户导出的确认 JSON，保留部分进度。待确认项逐一核实，版本变化重新审片。
3. 全部确认后运行 `media-studio video render`。检查 `03_output/video/render_report.json` 中的模式、时长、流参数与校验结果，复看隐私区间、关键帧边界、转场、同步、字幕和肤色，报告输出路径及偏差。
4. 仅在用户要求清理时先运行 `media-studio workspace clean --scope work --dry-run`。另有清理原片授权时预览 inbox 或 all。用户确认已备份、取走成品并核对同一清单后，才可改为 `--yes`。
