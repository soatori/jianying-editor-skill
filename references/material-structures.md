# 段结构与 aux 材质模板（可 verbatim 复制）

本文件给出三类新段（文本 / 追加视频 / 淡入淡出音频）在 `draft_content.json` 里
`value["tracks"]` 与 `value["materials"]` 的**最小可写入形状**。所有 id 用
`str(uuid.uuid4()).upper()` 现生成；所有时间为**微秒**。写盘前先与目标草稿里的真实段对齐一遍
（不同剪映版本字段增减偶有差异，以草稿自身已有段为准，本文件是兜底模板）。

新段构造完后统一：
- `material_id` 指向该段对应的核心材质（videos/audios/texts 里的那条）。
- `extra_material_refs` = 该段引用的所有 aux 材质 id 列表（顺序不敏感）。
- aux 材质对象在 `value["materials"][bucket]` 里各 append 一条，bucket 缺失时
  `value["materials"].setdefault(bucket, [])`。
- 追加到 track：`track["segments"].append(new_seg)`；无该 track 时新建 track（见文末）。

---

## 1. 文本段（title / 字幕）

参考样式（实测样本）：点宋体 `HelloFont_ID_JianSong_95.ttf`、黄 `#ffde00`、
黑描边 width 0.08、`size` 13~15、`line_spacing` 0.25、`clip.transform` y=0.625 居中靠上、铺满整片、静态无动画。
**字号等具体值一律以参考草稿实测字段为准**，本文件只是兜底模板：同一套工程里**竖屏字幕常用 10 号**，
横屏标题才有 13~15，别把模板值当竖屏口径。两条实测换算（实测口径直接内联在此，无外部出处，勿再外引）：
`transform` 按**半画布**归一（y=0.625 → 0.625×960≈600px，1080×1920 下块中心距顶 ≈360px）；
该字体 CJK 字身 ≈1em（字号 13 ≈80px/字），**不要**套用「7.26×字号」那类旧常数（系统性偏大会导致无谓折行）。

### `content` 有两种形态——改文字前必须先看清

| 形态 | 出现处 | `content` | 样式区间字段 | `range` 形状 |
|---|---|---|---|---|
| **A（真实草稿常见）** | 已有草稿的 `materials.texts[i]` | **一段 JSON 字符串** `{"text":"…","styles":[{"range":[0,4],…}]}` | 在该 JSON **内部** | 二元列表 `[start, end]` |
| B（旧/兜底模板） | 手搓新材质 | 纯文本 | 材质顶层 `styles[]` | 对象 `{"start":0,"end":n}` |

两种形态下材质顶层都还有一个纯文本 `text` 字段。判形态：`content.strip().startswith("{")` 且能 `json.loads` 即 A。
`scripts/jy_batch_kit.py` 的 `set_text_material_text(material, text)` 两种都处理，**优先调它**，别手改单点。

> **为什么 range 必须跟着改**（静默错误）：新标题通常比原标题长。样式区间仍是旧的 `[0, 原标题长度]` 时，
> 只有那一截前缀保留参考配色/描边，其余字符回落默认白字——表现为"半截有颜色半截没颜色"，
> 上游 `validate_content` 现会解析 `texts` 的 `content`，对 `styles[*].range` 上界 < `len(text)`（`\n` 计入）报 error；旧版本不报。所以：`range = [0, len(text)]`，换行符 `"\n"` 也计入长度，不 +1。

text material（形态 B 兜底模板；形态 A 请直接深拷草稿已有材质再 `set_text_material_text`）：

```json
{
  "id": "<NEW>",
  "text": "两端同时加工\n效率直接翻倍",
  "content": "两端同时加工\n效率直接翻倍",
  "font_path": "<字体目录>\\HelloFont_ID_JianSong_95.ttf",
  "font_resource_id": "7080096967543493150",
  "font_size": 15.0,
  "line_spacing": 0.25,
  "letter_spacing": 0.0,
  "transform": {"x": 0.0, "y": 0.625, "z": 0.0},
  "alignment": 1,
  "stroke": {"width": 0.08, "color": {"r": 0.0, "g": 0.0, "b": 0.0, "a": 1.0}},
  "colors": [{"r": 1.0, "g": 0.87058824300766, "b": 0.0, "a": 1.0}],
  "typesetting": "none",
  "styles": [
    {
      "fill": {"alpha": 1.0, "content": {"render_type": "solid", "value": {"r": 1.0, "g": 0.87058824300766, "b": 0.0}}},
      "range": {"start": 0, "end": 13},
      "stroke": {"alpha": 1.0, "color": {"r": 0.0, "g": 0.0, "b": 0.0, "a": 1.0}, "width": 0.08}
    }
  ]
}
```

改文本时**必须同步**：`content`（形态 A 时是其 JSON 里的 `text` + `styles[].range`）、顶层 `text`、
顶层 `styles[i]["range"]`，以及 ASR 副本 `recognize_text` 与逐字 `words[].text`（不同步则逐字动效/重新对齐/
「更新识别」会以旧文本错位；此「三字段一致」规则内联在此，无外部出处）。分行排版是**文案层**决定，在传入 `text` 之前做好，函数只负责把区间铺满最终字符串：
**横屏标题**沿用两行折行、「逗号去掉、问号保留在行尾」；**竖屏 9:16** 走
`jianying-rough-cut/references/subtitle-proofreading-and-audio-alignment.md`「Segmentation ladder」的竖屏交付段
（一句一行、切完标点全删不留行尾、单行 ≤10 汉字**且用程序计数**、语气词独立成行），两套口径不可互套。

text segment（放在 `type=="text"` 的 track.segments）：

```json
{
  "id": "<NEW_SEG>",
  "material_id": "<TEXT_MAT_ID>",
  "target_timerange": {"start": 0, "duration": 13000000},
  "source_timerange": {"start": 0, "duration": 13000000},
  "extra_material_refs": ["<ANIM_STUB_ID>"],
  "clip": {"transform": {"x": 0.0, "y": 0.625, "z": 0.0}, "scale": {"x": 1.0, "y": 1.0}},
  "render_index": 14000,
  "track_render_index": 1,
  "visible": true,
  "flags": 0
}
```

唯一 aux：`material_animations` 里 append 一个空 stub（静态文本，无关键帧）：

```json
{"id": "<ANIM_STUB_ID>", "type": "sticker_animation", "is_animating": false, "animations": []}
```

实测也存在更瘦的形态 `{"id":…, "type":"sticker_animation"}`（无 `is_animating`/`animations`）——
复刻他轨时**照搬参考里的那份**并换新 id 即可，不要拿本文件模板去"补全"它。

---

## 1A. 跨时间线复刻已有标题样式（批量加标题主流程）

场景：参考时间线（如时间线01）已有一条做好样式的标题轨，要把同样的样式铺到其余时间线。
现成实现：`scripts/jy_batch_kit.py` 的 `clone_text_track_from_reference()`——只克隆参考轨第一个段，
多于一段**直接抛错**。手工做则逐条走七步（与 SKILL.md §2A 同一七步）：

1. **探测分流**（`probe` 已给 duration + tracks）：
   - `duration_us == 0` → 空时间线，**跳过并在报告里说明**，不要生成零长段；
   - 已有 `text` track → 只就地改其 material 的文字（第 4 步的 `set_text_material_text`），**不要**再加一条轨；
   - 有内容但无 `text` track → 走下面的克隆。
2. 从参考时间线取三件套：text track（含 `segments[0]`）、其 `material_id` 指向的 `materials.texts` 材质、
   段 `extra_material_refs` 指向的全部 aux（标题通常是那个 `sticker_animation` stub）。
3. **深拷 + 换新 UUID**：material、每个 aux、track、segment 各自 `str(uuid.uuid4()).upper()`；
   其余样式字段原样保留（字体/颜色/描边/transform/render_index 全部继承）。
4. **改文字并同步样式区间**：走 §1 的 `set_text_material_text`，`content` JSON 内层 `text`/`styles[].range`、
   顶层 `text`/`styles[].range` 一起改成 `[0, len(text)]`（`\n` 计入长度）。
5. 注册材质到**目标** value：`materials.texts.append(新材质)`、aux 进各自桶（缺桶先 `setdefault`）。
6. **回填引用并挂轨**：`seg["material_id"] = 新材质 id`、`seg["extra_material_refs"] = [新 aux id…]`，
   `target_value["tracks"].append(新 track)`。漏回填是典型的跨时间线错误——新段还指着参考时间线里的 id，
   在目标 value 里根本解析不到。
7. 时长用**本片自己**的：`seg["target_timerange"] = {"start": 0, "duration": 目标时间线自身 v["duration"]}`
   （标题铺满整片；源轨有 `source_timerange` 的话 duration 一起改）。**不要照抄参考时间线的时长**
   （参考 12s、本片 13s 就会短一截）。之后照常 `validate_content` + `_write_content` + 磁盘回读复核（见 SKILL.md §3）。

自检补充：新 track 追加在 `tracks` 末尾即可，渲染层级由 `render_index` 决定；
若要跟参考草稿的轨顺序完全一致，可插在 video 之后。参考轨有多段（如整条字幕）时本流程只覆盖单段标题，
多段需逐段映射各自的 material（`clone_text_track_from_reference` 对多段直接抛错），别只拷 `segments[0]` 就当作处理完。


## 2. 追加片尾视频段

核心 video material（`materials.videos`）。`path` 用 `media_stage.stage_local_asset(DRAFT, src)` 返回的草稿内绝对路径；
`duration` = 源素材总时长（微秒），让片尾**原速原长**：

```json
{
  "id": "<VIDEO_MAT_ID>",
  "path": "<草稿>\\materials\\<md5>.mp4",
  "type": "video",
  "duration": 1672000,
  "width": 1080, "height": 1920,
  "material_name": "ztz.mp4",
  "vibrative_speed": null,
  "video_algorithm": []
}
```

干净新段（**关键**：`volume`=1 有声、`clip.scale`=1 居中、无 `effects`、无 `transition`）：

```json
{
  "id": "<NEW_SEG>",
  "material_id": "<VIDEO_MAT_ID>",
  "target_timerange": {"start": 13000000, "duration": 1672000},
  "source_timerange": {"start": 0, "duration": 1672000},
  "speed": 1.0,
  "volume": 1.0,
  "last_nonzero_volume": 1.0,
  "clip": {"transform": {"x": 0.0, "y": 0.0, "z": 0.0}, "scale": {"x": 1.0, "y": 1.0, "z": 1.0}, "alpha": 1.0},
  "extra_material_refs": ["<SPEED>","<PLACEHOLDER>","<CANVAS>","<ANIM>","<SNDCH>","<COLOR>","<VSEP>"],
  "render_index": 9999,
  "track_render_index": 0,
  "visible": true,
  "flags": 0
}
```

追加完把时间线总时长拉长：`value["duration"] = 原duration + 片尾duration`。
追加段的 `target_timerange.start` 用**现有段的最大 end** 计算，不要硬编码。

片尾 aux stubs（各 bucket 一条；这些是剪映默认识别的空壳，仅 `type` 有意义）：

```json
// speeds
{"id": "<SPEED>", "type": "speed", "value": 1.0}
// placeholder_infos
{"id": "<PLACEHOLDER>", "type": "placeholder", "meta_type": "none"}
// canvases
{"id": "<CANVAS>", "type": "canvas_color"}
// material_animations
{"id": "<ANIM>", "type": "sticker_animation", "is_animating": false, "animations": []}
// sound_channel_mappings
{"id": "<SNDCH>", "type": "none", "audio_channel_mapping": 0, "is_config_open": false}
// material_colors
{"id": "<COLOR>", "type": "material_color"}
// vocal_separations
{"id": "<VSEP>", "type": "vocal_separation"}
```

> 不要引用 `hsl` / `effects` / `transitions`，否则新片尾会带上多余滤镜或转场。

---

## 3. 淡入淡出音频段

audio material（`materials.audios`），`path` 同样走 staging；`duration` = 源音频总时长（确保裁减后仍够用）：

```json
{
  "id": "<AUDIO_MAT_ID>",
  "path": "<草稿>\\materials\\<md5>.mp3",
  "type": "music",
  "name": "<md5>",
  "check_flag": 1,
  "category_name": "default",
  "music_id": "",
  "source_platform": 0,
  "wave_points": [],
  "duration": 196000000
}
```

材质 `type` 必须用剪映识别的 `"music"`（本地导入 BGM/音乐），**绝不能写 `"audio"`/`"local"`**——
写 "audio" 会被导入归一化成 `type:"none"`：混音器能出声但时间线不画音轨块。合法音频材质类型全集：
`music / sound / text_to_audio / video_original_sound / extract_music`。

audio segment（放在 `type=="audio"` 的 track.segments）：

```json
{
  "id": "<NEW_SEG>",
  "material_id": "<AUDIO_MAT_ID>",
  "target_timerange": {"start": 0, "duration": 13000000},
  "source_timerange": {"start": 880000, "duration": 13000000},
  "speed": 1.0,
  "volume": 1.0,
  "last_nonzero_volume": 1.0,
  "extra_material_refs": ["<SPEED>","<FADE>","<SNDCH>","<VSEP>"],
  "render_index": 10000,
  "track_render_index": 0,
  "visible": true,
  "flags": 0
}
```

- `source_timerange.start` = silencedetect 测得的前导静音结束点（无前导静音则 0）：
  取**首个 ≈0（≤0.05s）开始的静音**的配对 `silence_end`；首个静音不从头开始（中段/尾静音）、
  无静音事件、或整段静音（配对 end 到达文件尾）→ 0，整段静音另告警。
  优先调 `scripts/jy_batch_kit.py` 的 `leading_silence_us()`，判定已内置。
- `target_timerange.duration` = **主内容时长**（要求"不含片尾"时 = 片尾前那一刻，如 13s），铺满主内容。
- 裁剪后若源音频不足该时长，把可用部分铺满并提醒。

淡入淡出 aux —— 本段核心（`audio_fades` bucket），是音频淡入淡出的**唯一载体**：

```json
{"id": "<FADE>", "type": "audio_fade", "fade_type": 0, "fade_in_duration": 500000, "fade_out_duration": 500000}
```

其余 stubs：

```json
// speeds
{"id": "<SPEED>", "type": "speed", "value": 1.0}
// sound_channel_mappings
{"id": "<SNDCH>", "type": "none", "audio_channel_mapping": 0, "is_config_open": false}
// vocal_separations
{"id": "<VSEP>", "type": "vocal_separation"}
```

---

## 4. track 缺失时新建

探测发现某条时间线没有目标类型 track（如无 `text` / 无 `audio`），新建一条：

```json
{
  "id": "<NEW_TRACK>",
  "type": "audio",
  "segments": [],
  "flag": 0,
  "is_lock": false,
  "name": "",
  "render_index": 0,
  "source_duration": 0,
  "duration": 0,
  "extra_info": ""
}
```

`type` ∈ `{"video","audio","text","sticker","effect","draw"}`；新建后 append 到 `value["tracks"]`，
再往其 `segments` 放新段。render_index 用于层叠顺序，视频/音频一般给较大值置于合理层级即可。

---

## 5. 抽无字封面

优先**直接从源素材 mp4 抽帧**（源画面无字，绕开叠加的文字层）。抽前先取一帧人工确认源画面无烧录字幕。

1. 遍历 video track 段，确定候选源：
   - 跳过 `target_timerange.start >= 主内容结束点`（排除片尾）；
   - 跳过材质 `path == ""` 的复合片段（无法取源）；
   - 底层优先（默认 `prefer_lower_track=True`）：先排除搬运片源，同类内按段级
     `render_index` 判定底层（层级值越小越靠后；基础轨无层级字段视为最底层；
     数组序与渲染层级可能不一致，不用 tracks 数组下标判定）；
   - 每段在其 `source_timerange` 内取若干候选时间戳：`src_t = m["path"]` 处的
     `seg["source_timerange"]["start"] + 偏移`。
2. 取帧与清晰度（依赖 numpy + opencv-python）：

```python
import cv2, numpy as np

def sharpness(frame):
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())

cap = cv2.VideoCapture(path)          # 中文路径可正常打开
cap.set(cv2.CAP_PROP_POS_MSEC, src_t / 1000.0)
ok, frame = cap.read()
```

3. 写文件——**cv2.imwrite 对含中文路径静默失败**（返回成功但文件不存在）：

```python
ok, buf = cv2.imencode(".png", frame)
if ok:
    Path(out_path).write_bytes(buf.tobytes())   # 绕开 cv2 路径处理
```

4. 取拉普拉斯方差最大的一张。**低分不一定是废帧**：浅景深背景虚化会拉低整体方差，
   主体合焦即可——抽查清晰度最低的几张人工确认。
5. 网络盘（如 Z:）取帧慢，批量任务放后台跑。

---

## 6. 校验要点（写入前自查）

- 新段 `material_id` 与所有 `extra_material_refs` 都能在 `value["materials"]` 各 bucket 找到对应 id。
- 所有新 id 唯一，未与草稿已有 id 冲突。
- 追加段 `target_timerange.start` == 现有段的最大 `start+duration`（不要硬编码 13s）。
- 音频/文本若要求"不含片尾"，`duration` 用主内容长度而非全时间线长度。
- 追加视频后 `value["duration"]` 已拉长。
- 文本：`content`（形态 A 时是其 JSON 内部）与顶层 `styles[].range` 都已铺成 `[0, len(text)]`（`\n` 计入，不 +1）；
  `validate_content` 现会对区间上界 < `len(text)` 报 error，回读时仍逐条断言。
- 复刻他轨样式：新 material / aux / track / segment **四类 id 都换了**，且段引用指向新 id（不是参考时间线的旧 id）。
- `validate_content(value, expected_id=tid)` 返回的 `ok` 为真**且** `errors` 为空后，才 `p._write_content(tid, value)`（双字段都查，缺一不可）。
