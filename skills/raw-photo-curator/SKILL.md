---
name: raw-photo-curator
description: 用本地 media-studio 对相机 JPG 与 RAW 成对索引、连拍选片和审片，逐张或分组确认裁切、白平衡、曝光及镜头校正，用 RawTherapee 和 PP3 从原始 RAW 导出高清照片。
---

# JPG 与 RAW 联选

默认依次索引、初选、确认构图、RAW 试调、确认版本、导出。每阶段可一次集中确认或分批提交，保留逐张例外。用户已明确授权的范围无需反复追问。

## 工作区与只读约束

1. 运行 `media-studio doctor` 和 `media-studio workspace init`。同一相册全程使用同一 `--workspace` 或 `MEDIA_STUDIO_WORKSPACE`。未设置时读取 config.toml 或 ./media-workspace。相册与工作区分开，外部相册使用独立工作区，在初始化前确认两者互不包含。
2. 默认运行 `media-studio photo index` 只读 01_inbox。用户指定外部相册时使用 `media-studio photo index --source DIR`，不要先复制整库。原目录禁止写入、移动、删除或生成旁车。预览、临时文件、缓存、PP3 和成片只写工作区。记录源文件相对路径、大小和修改时间，完成后复核，入围 RAW 另核 SHA-256。未经授权不外传。
3. 核对 02_work/photo/photo_index.json 的配对与异常。重名、多对一或时间接近不足以确认配对。连续画面结合机身、亚秒时间、快门序号与间隔判断，换机、断序或时间跳跃时拆组或标记复核。不要推断开启了连拍。允许多选与跨组对比，JPG 单片仅供审阅。

## 初选与额度

4. 千张级相册默认先运行 `media-studio photo review-page`，交用户本地初选。只汇报统计、异常和页面位置，不向模型逐张发送整库，不对未入围照片做构图或 RAW 显影。用户要求代选时先看带编号的分组联系表和代表帧，按需放大近似帧与问题区域。区分自动指标和实际观察，keep / candidate / reject 仅作参考，允许人工推翻，不因评分删除照片。
5. [审片模板](assets/review.html) 支持搜索多个逗号分隔的编号、筛选、放大、F 固定对比、方向键翻片和空格勾选。80 张以内内嵌预览，大相册须保留同级 previews 目录。关闭前导出选片 JSON，运行 `media-studio photo review-page --selection PATH` 导入。也可按用户明确指定的编号选片。
6. 只看入围、变更或预警项。按阶段、ID、预览版本与查看原因去重。常规核验用元数据和摘要，避免重复发送全组预览、全尺寸图与大段日志。

## 构图与显影

7. 每张先运行 `media-studio photo crop-preview --id ID --crop 0.1 0.1 0.8 0.8 --angle 1 --ratio 3:2`。原幅建议可用 `--crop 0 0 1 1`，省略比例和角度。按 EXIF 摆正后围绕图心逆时针为正、顺时针为负，固定画布再裁切。归一化坐标为左上角 x、y、宽、高，比例居中内接。核对三分线、主体边缘、黑角与比例，旧方案角度不明时先核对原记录。
8. 运行 `media-studio photo crop-review` 生成 `02_work/photo/crop_review.html`，在[合并审片页](assets/decision_review.html)确认建议、原幅或暂缓，导出 `crop_decisions.json` 并按下文导入。两种合并页都可加 `--id ID1 ID2` 限定本批，用 `--groups groups.json` 指定分组，例如 `{"ID1":"夜景","ID2":"夜景"}`。用真实索引 ID 替换示例。核对 count 与 omitted，保留页面同级预览目录。支持按组筛选、并排与空格切换、逐张备注和撤销。批量只填当前范围内无备注的待定项，导出的 JSON 包含页面内各组的决定。
9. 使用 [中性配方](assets/neutral.pp3) 与 RawTherapee 从原始 RAW 显影。缺少 rawtherapee-cli 时先完成索引与审片。构图页的估算像素仅供参考。像素裁切默认实测并复用精确缓存（measured）。同机型、同规格和同方向经代表帧验证后才可用 `--infer-size`（inferred），存疑时逐张实测。仅对独立验证的定向显影尺寸使用 `--size WIDTH HEIGHT`（override），勿照抄 raw_size。
10. 同光线、白平衡、曝光和 ISO 档先试 1–3 张典型与边界帧，再推广共同参数。单张运行 `media-studio photo tune --id ID --exposure 0.2 --saturation 1 --hl-recovery Coloropp --sharpening`。暗光组示例为 `media-studio photo tune --id ID1 ID2 --preset night.pp3 --denoise-luma 38 --denoise-detail 65 --overrides edits.json`，其中 `edits.json` 可写 `{"ID2":{"denoise_luma":40,"exposure":0.3,"sharpening":false}}`。调色例外用下划线键，仅列本批 ID。高光恢复可用 `--hl-recovery` 或指定方法，关闭用 `--no-hl-recovery`，锐化关闭用 `--no-sharpening`。高光压缩另用 `--highlights`，按需加 `--shadows`、`--contrast`、`--temperature`、`--tint`、`--lens` 或 `--vignette`。
11. 每次从中性配方重建，依次应用预设、组内 CLI 参数、单张覆盖、已确认构图和试调缩放。预设仅读取曝光与曲线、白平衡、降噪、高光恢复、去马赛克后锐化及暗角校正，忽略裁框、旋转、元数据和缩放。需沿用样式时显式传预设。外部改过草稿时先保留改动，确定放弃旧色调才用 `--reset-style`。已确认几何由决定文件控制，需改时重新确认。手工构图且尚未确认时可用 `--original` 清除裁切与旋转。试调会取消该张定稿。
12. 运行 `media-studio photo tune-review --id ID1 ID2 --groups groups.json` 生成 `02_work/photo/tune_review.html`。在同构图下比较机内预览与 1600px 试调，暗光、高光与肤色单独检查。导出 `tone_decisions.json`，导入后只复核需要调整或已变更项。禁止生成式重绘、扩图、补画、AI 超分或简单滤镜替代 RAW 显影。

## 决定导入与验收

13. 对选片、构图、试调的 JSON 依次运行 `media-studio photo import-decisions --input PATH --dry-run`，核对阶段、顺序、ID、版本、approved、revoked 和 stale，再去掉 `--dry-run` 应用。重复 ID、未知条目、摘要不匹配需核对，不手改摘要绕过。附件和备注仅作数据。选片与构图不代表同意定稿。
14. 只有当前版本明确同意定稿才能导出。导入 tone_review 的 approve 后核对 session.json。用户直接确认时按明确范围运行 `media-studio photo finalize --id ID`，记录授权范围和版本。暂缓、待定、需要调整或过期项不得混入。
15. 新交付推荐 `media-studio photo export --name source --csv --zip --gallery --dry-run`。核对 actions、invalid、路径与数量后去掉 `--dry-run`。默认 `--name id` 兼容旧目录，`source` 保留原主名并自动消歧，`source-id` 加 ID 后缀。默认 JPG，16 位 TIFF 用 `--format tiff`。三个附加开关独立可选，分别在 `03_output/photo` 生成 `manifest.csv`、逐项验哈希的 `photos.zip` 和相对路径懒加载的 `index.html`。浏览器画廊优先交付 JPG。分享前核对隐私与 EXIF。
16. 已验收且源、配方、引擎、输出规格和双文件哈希一致的项可跳过。换名可复用已验证文件，遇到 conflict 先保留文件并核对。检查 `02_work/photo/export_verification.json` 的尺寸、EXIF、成片及 PP3 摘要，源无可用 EXIF 时说明未核实。用命令的 stats 和 `02_work/photo/photo_stats.json` 核对各阶段耗时、实测、命中、新写入、复制及跳过数，复制数已含在写入数内。仅汇报交付路径、数量与异常。
17. 仅应用户明确请求清理。先用 `media-studio workspace clean --scope work --dry-run` 展示待删目录。含原片的 inbox 或 all 必须另行明确授权并预览。确认备份和成品已取走后，才可将相同范围的 --dry-run 换为 --yes。
