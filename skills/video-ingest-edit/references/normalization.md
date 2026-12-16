# 剪辑清单与跨设备处理

文件基准目录为 `02_work/video`。下例包含三个保留段。请将 ID 和时间换为本批次素材的实际值。

```json
{
  "mode": "auto",
  "clips": [
    {
      "id": "0123456789abcdef",
      "keep_ranges": [[2, 125]],
      "cut_ranges": [],
      "blur_regions": [
        {"kind": "车牌", "keyframes": [[12.1, 0.1, 0.4, 0.3, 0.55], [13.4, 0.5, 0.45, 0.75, 0.65]]}
      ],
      "mute_ranges": [[31.6, 32.8]]
    },
    {"id": "aabbccddeeff0011", "keep_ranges": [[0, 96]]},
    {"id": "0123456789abcdee", "keep_ranges": [[4, 145]]}
  ],
  "transitions": [{"type": "cut"}, {"type": "fade", "duration": 0.3}],
  "edges": {"intro": 0.5, "outro": 0.8},
  "subtitles": {"mode": "none", "file": null},
  "target": {"width": 1920, "height": 1080, "fps": "30000/1001", "codec": "h264"}
}
```

- `clips` 的顺序决定输出顺序。按源片本地秒数标出半开区间，起点递增、互不重叠。先取 `keep_ranges` 再扣除 `cut_ranges`。省略保留区间代表全片，空数组代表本条不参与。`analysis` 仅供分析提示。隐私字段放在对应 clip 上，详见[审片与隐私检查](review-privacy.md)。
- `transitions` 按裁剪后每两个相邻保留段列出一个接点，包括同一素材内的接点。N 段必须有 N−1 项。默认硬切。`fade`（也接受 `xfade`）表示画面与声音一起交叉淡化，默认 0.25 秒，最多 1 秒且帧对齐后不能超过任一相邻段的一半。禁止全片统一批量叠化。旧清单的单数 `transition` 仍可读取，使用数组时应移除旧全局淡化。
- `edges.intro` 与 `edges.outro` 是合成后从黑场和静音淡入、向黑场和静音淡出的秒数，默认均为 0。两者之和不能超过成片时长，不额外添加黑帧。转场与首尾时长按目标帧率取整。
- `auto` 仅在编码、尺寸、时间基、像素、帧率、方向、色彩及音轨等参数匹配，且无 target、隐私处理、淡化和烧录时直拷。`lossless` 使用 ffconcat 和 `-c copy`，可能带关键帧前滚和额外边缘帧。删除隐私内容或精确裁切时显式指定 `normalized`。
- `normalized` 默认取首片显示尺寸与平均帧率。可指定偶数宽高和 1–240 fps（支持分数）。保持比例、黑边补齐、统一 CFR 和 48 kHz 双声道，缺音轨补静音。H.264/H.265 为 CRF 15，ProRes 为 HQ 档。PQ 与 HLG 按 BT.2020 输入用 zscale 和 tonemap 转 SDR BT.709。输入标签缺失或错误时先人工查明。
- `subtitles.file` 为工作目录下的 SRT 或 ASS 相对路径，`external` 复制为同名旁挂，`burn` 烧录需 libass。字幕按成片时间轴计时，按实际整数帧数扣除所有叠化重叠。
