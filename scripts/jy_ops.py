# -*- coding: utf-8 -*-
"""jianying-draft-batch-edit 工具库。

在剪映加密多时间线草稿上批量构造 文本/视频/音频 新段、把参考时间线的标题样式复刻到其余时间线、
事务写回、抽无字封面的可复用函数。
依赖：jianying-editor-skill 的 scripts 目录（jianying_project / media_stage）。
运行时务必 PYTHONUTF8=1；所有时间为微秒。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import warnings
from pathlib import Path

DEFAULT_EDITOR_SCRIPTS = Path(__file__).resolve().parent
REQUIRED_EDITOR_FILES = ("jianying_project.py", "media_stage.py")


def load_editor_api(scripts_dir: str | os.PathLike | None = None):
    """把 jianying-editor-skill/scripts 加入 sys.path 并返回 (jianying_project, media_stage)。

    两个模块都是硬依赖（最小接口清单见 SKILL.md §0.2）：缺文件或 import 失败一律报错，
    不静默降级（media_stage 失败不再置 None，如需降级由调用方显式传参处理）。
    """
    d = Path(scripts_dir) if scripts_dir else DEFAULT_EDITOR_SCRIPTS
    missing = [n for n in REQUIRED_EDITOR_FILES if not (d / n).is_file()]
    if missing:
        probed = d if d == DEFAULT_EDITOR_SCRIPTS else f"{d}（默认探测：{DEFAULT_EDITOR_SCRIPTS}）"
        raise FileNotFoundError(
            f"jianying-editor-skill 依赖缺失：{probed} 下缺 {list(missing)}；"
            f"请补齐该 scripts 目录后再运行")
    if str(d) not in sys.path:
        sys.path.insert(0, str(d))
    import jianying_project as jp
    import media_stage  # 硬依赖：ImportError 直接向上抛，不置 None
    return jp, media_stage


def nid() -> str:
    return str(uuid.uuid4()).upper()


# ---------------------------------------------------------------- 辅助材质 stubs

def stub_speed() -> dict:
    return {"id": nid(), "type": "speed", "value": 1.0}

def stub_audio_fade(fade_in_us: int, fade_out_us: int) -> dict:
    """音频淡入淡出的唯一载体：挂在段的 extra_material_refs。"""
    return {"id": nid(), "type": "audio_fade", "fade_type": 0,
            "fade_in_duration": int(fade_in_us), "fade_out_duration": int(fade_out_us)}

def stub_sound_channel() -> dict:
    return {"id": nid(), "type": "none", "audio_channel_mapping": 0, "is_config_open": False}

def stub_vocal_separation() -> dict:
    return {"id": nid(), "type": "vocal_separation"}

def stub_placeholder() -> dict:
    return {"id": nid(), "type": "placeholder", "meta_type": "none"}

def stub_canvas() -> dict:
    return {"id": nid(), "type": "canvas_color"}

def stub_animations() -> dict:
    return {"id": nid(), "type": "sticker_animation", "is_animating": False, "animations": []}

def stub_material_color() -> dict:
    return {"id": nid(), "type": "material_color"}


def put_material(value: dict, bucket: str, *objs: dict) -> list[str]:
    """把 stub 材质放入 value["materials"][bucket]（缺失时建桶），返回其 id 列表。"""
    mats = value.setdefault("materials", {})
    mats.setdefault(bucket, [])
    for o in objs:
        mats[bucket].append(o)
    return [o["id"] for o in objs]


def ensure_track(value: dict, track_type: str, render_index: int = 0) -> dict:
    """返回 value 里第一条指定类型 track；没有则新建并 append。"""
    for t in value.get("tracks", []):
        if t.get("type") == track_type:
            return t
    track = {"id": nid(), "type": track_type, "segments": [], "flag": 0, "is_lock": False,
             "name": "", "render_index": render_index, "source_duration": 0,
             "duration": 0, "extra_info": ""}
    value.setdefault("tracks", []).append(track)
    return track


def track_end_us(track: dict) -> int:
    """现有段的最大 end（微秒）。追加段的 target start 用它，不要硬编码。"""
    end = 0
    for s in track.get("segments", []):
        tr = s.get("target_timerange") or {}
        end = max(end, int(tr.get("start", 0)) + int(tr.get("duration", 0)))
    return end


def find_track(value: dict, track_type: str) -> dict | None:
    """返回 value 里第一条指定类型 track（不新建），没有则 None。"""
    for t in value.get("tracks", []):
        if t.get("type") == track_type:
            return t
    return None


# ---------------------------------------------------------------- 文字与样式区间同步

def _sync_style_ranges(container: dict, n: int) -> None:
    """把 container["styles"][*]["range"] 铺满 [0, n]。兼容 list [s,e] 与 dict {start,end}。"""
    for st in container.get("styles") or []:
        if not isinstance(st, dict):
            continue
        rng = st.get("range")
        if isinstance(rng, dict):
            rng["start"] = 0
            rng["end"] = n
        elif isinstance(rng, list) and len(rng) == 2:
            rng[0] = 0
            rng[1] = n


def set_text_material_text(material: dict, text: str) -> dict:
    """就地改 text material 的文字，并**同步所有样式区间**（返回同一对象，便于链式调用）。

    真实草稿里 `materials.texts[i]["content"]` 是一段 **JSON 字符串**
    （`{"text":"...","styles":[{"range":[0,n], ...}], ...}`，内层 range 是二元列表）；
    旧/兜底形态则是纯文本 content + 顶层 `styles[].range` 对象。两种形态这里都处理，
    顶层 `text` 字段一并同步。

    为什么必须同步 range：只改文字不改 range 是个**静默**错误——配色/描边只覆盖原标题
    长度的前缀，多出来的字符回落默认样式（表现为"半截有颜色半截没颜色"）。
    换行符（`\\n`）同样计入 range 长度。
    """
    import json
    n = len(text)
    content = material.get("content")
    if isinstance(content, str) and content.strip().startswith("{"):
        try:
            c = json.loads(content)
        except ValueError:
            c = None
        if isinstance(c, dict):
            c["text"] = text
            _sync_style_ranges(c, n)
            material["content"] = json.dumps(c, ensure_ascii=False, separators=(",", ":"))
        else:
            material["content"] = text
    else:
        material["content"] = text
    material["text"] = text
    _sync_style_ranges(material, n)
    return material


# ---------------------------------------------------------------- ffprobe / 静音

def media_duration_us(path: str | os.PathLike, stream: bool = False) -> int:
    """ffprobe 秒 → 微秒整数。stream=True 取 v:0 流时长，否则 format 总时长。"""
    args = ["ffprobe", "-v", "error"]
    if stream:
        args += ["-select_streams", "v:0"]   # 不限定会取到第一路流（可能是音频）
    args += ["-show_entries", "stream=duration" if stream else "format=duration",
             "-of", "csv=p=0", str(path)]
    out = subprocess.run(args, capture_output=True, text=True).stdout.strip().splitlines()
    for line in out:
        try:
            return int(float(line) * 1e6)
        except ValueError:
            continue
    raise RuntimeError(f"ffprobe 取时长失败：{path}")

def media_dims(path: str | os.PathLike) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True).stdout.strip()
    w, h = out.split(",")[:2]
    return int(w), int(h)


def leading_silence_us(audio: str | os.PathLike, noise: str = "-50dB", min_d: float = 0.3) -> int:
    """测音频前导静音结束点（微秒）。无前导静音返回 0。

    silencedetect 日志按顺序解析为事件表 [(kind, t)]，判定：
    - 无 start 事件 → 0；
    - 首个 start s0 若 > 0.05s → 首个静音不从头开始（中段/尾静音），返回 0。
      0.05s 是「≈0」容差而非启发式：实测文件头静音报 silence_start: 0，
      编码/容器偏移通常 <50ms（原 <0.5s 过宽，会把中段静音当前导静音）；
    - end 取 s0 之后的第一个 silence_end（配对 end）。不存在、或已到/超出文件尾
      （整段静音，无有效内容；实测 ffmpeg 会在 EOF 冲出 silence_end）→ 0 并置告警；
    - 否则 return round(end * 1e6)。
    """
    proc = subprocess.run(
        ["ffmpeg", "-i", str(audio), "-af", f"silencedetect=noise={noise}:d={min_d}", "-f", "null", "-"],
        capture_output=True, text=True)
    log = proc.stderr or ""
    events = [(m.group(1), float(m.group(2)))
              for m in re.finditer(r"silence_(start|end):\s*(-?[0-9.]+)", log)]
    i0 = next((i for i, (k, _) in enumerate(events) if k == "start"), None)
    if i0 is None:
        return 0
    if events[i0][1] > 0.05:
        return 0
    end = next((t for k, t in events[i0 + 1:] if k == "end"), None)
    if end is None:
        warnings.warn(f"{audio}: 整段静音（有 start 无配对 end），无有效内容", RuntimeWarning)
        return 0
    end_us = round(end * 1e6)
    if end_us >= media_duration_us(audio):
        warnings.warn(f"{audio}: 整段静音（配对 end 到达/超出文件尾），无有效内容", RuntimeWarning)
        return 0
    return end_us


# ---------------------------------------------------------------- 段构造

def build_video_segment(value: dict, staged_path: str, *, width: int, height: int,
                        append_at: int, duration_us: int, name: str = "") -> dict:
    """构造干净片尾/素材视频段（volume=1、scale=1 居中、无 effects/transition），并注册材质。
    返回新段；调用方负责 append 进 video track 的 segments 并更新 value["duration"]。"""
    mat = {"id": nid(), "path": staged_path, "type": "video", "duration": duration_us,
           "width": width, "height": height, "material_name": name,
           "vibrative_speed": None, "video_algorithm": []}
    refs = put_material(value, "videos", mat) + put_material(
        value, "speeds", stub_speed()) + put_material(value, "placeholder_infos", stub_placeholder()) \
        + put_material(value, "canvases", stub_canvas()) + put_material(value, "material_animations", stub_animations()) \
        + put_material(value, "sound_channel_mappings", stub_sound_channel()) \
        + put_material(value, "material_colors", stub_material_color()) \
        + put_material(value, "vocal_separations", stub_vocal_separation())
    return {
        "id": nid(), "material_id": mat["id"],
        "target_timerange": {"start": append_at, "duration": duration_us},
        "source_timerange": {"start": 0, "duration": duration_us},
        "speed": 1.0, "volume": 1.0, "last_nonzero_volume": 1.0,
        "clip": {"transform": {"x": 0.0, "y": 0.0, "z": 0.0},
                 "scale": {"x": 1.0, "y": 1.0, "z": 1.0}, "alpha": 1.0},
        "extra_material_refs": refs[1:],  # refs[0] 是 videos 桶里的核心材质 id
        "render_index": 9999, "track_render_index": 0, "visible": True, "flags": 0,
    }


def build_audio_segment(value: dict, staged_path: str, *, source_start_us: int,
                        duration_us: int, fade_in_us: int = 500000,
                        fade_out_us: int = 500000, source_duration_us: int | None = None) -> dict:
    """构造带淡入淡出的音频段（铺 target start=0），并注册材质。
    source_start_us 传 leading_silence_us() 的结果；返回新段。
    材质 type 必须用剪映识别的 "music"（写 "audio" 会被导入归一化成 "none"：能出声但时间线不画音轨块）。"""
    mat = {"id": nid(), "path": staged_path, "type": "music", "name": Path(staged_path).stem,
           "check_flag": 1, "category_name": "default", "music_id": "", "resource_id": "",
           "source_platform": 0, "wave_points": [],
           "duration": source_duration_us or media_duration_us(staged_path)}
    core = put_material(value, "audios", mat)
    refs = core + put_material(value, "speeds", stub_speed()) \
        + put_material(value, "audio_fades", stub_audio_fade(fade_in_us, fade_out_us)) \
        + put_material(value, "sound_channel_mappings", stub_sound_channel()) \
        + put_material(value, "vocal_separations", stub_vocal_separation())
    return {
        "id": nid(), "material_id": mat["id"],
        "target_timerange": {"start": 0, "duration": duration_us},
        "source_timerange": {"start": source_start_us, "duration": duration_us},
        "speed": 1.0, "volume": 1.0, "last_nonzero_volume": 1.0,
        "extra_material_refs": refs[1:],
        "render_index": 10000, "track_render_index": 0, "visible": True, "flags": 0,
    }


def build_text_segment(value: dict, text: str, *, duration_us: int,
                       template_material: dict | None = None,
                       transform_y: float = 0.625, render_index: int = 14000) -> dict:
    """构造标题文本段。优先传草稿已有 text material 作 template（深拷贝后改内容，保留样式）；
    无模板时用内置兜底样式。改内容统一走 set_text_material_text，同步
    text / content（含 JSON 字符串形态）/ 内外层 styles[].range。
    （若参考样式在**另一条**时间线上，直接用 clone_text_track_from_reference，别手搓。）"""
    import copy
    if template_material:
        mat = copy.deepcopy(template_material)
        mat["id"] = nid()
    else:
        mat = {"id": nid(), "type": "text", "text": text, "content": text,
               "font_size": 8.0, "line_spacing": 0.02, "letter_spacing": 0.0,
               "transform": {"x": 0.0, "y": transform_y, "z": 0.0}, "alignment": 1,
               "typesetting": "none",
               "colors": [{"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0}],
               "styles": [{"fill": {"alpha": 1.0, "content": {"render_type": "solid",
                            "value": {"r": 1.0, "g": 1.0, "b": 1.0}}},
                           "range": {"start": 0, "end": len(text)}}]}
    set_text_material_text(mat, text)   # 同步 text/content（含 JSON 字符串形态）/内外层 styles[].range
    core = put_material(value, "texts", mat)
    refs = core + put_material(value, "material_animations", stub_animations())
    return {
        "id": nid(), "material_id": mat["id"],
        "target_timerange": {"start": 0, "duration": duration_us},
        "source_timerange": {"start": 0, "duration": duration_us},
        "extra_material_refs": refs[1:],
        "clip": {"transform": {"x": 0.0, "y": transform_y, "z": 0.0},
                 "scale": {"x": 1.0, "y": 1.0}},
        "render_index": render_index, "track_render_index": 1, "visible": True, "flags": 0,
    }


def attach_transition(
    value: dict,
    segment: dict,
    *,
    effect_id: str,
    name: str = "叠化",
    duration_us: int = 500_000,
    is_overlap: bool = True,
) -> str:
    """为指定视频段挂入转场材质并返回新建的 transition id。"""
    if int(duration_us) <= 0:
        raise ValueError("duration_us 必须为正整数")
    tid = nid()
    mat = {
        "id": tid,
        "type": "transition",
        "name": name,
        "effect_id": str(effect_id),
        "resource_id": str(effect_id),
        "duration": int(duration_us),
        "is_overlap": bool(is_overlap),
        "path": "",
        "platform": "all",
    }
    put_material(value, "transitions", mat)
    refs = segment.setdefault("extra_material_refs", [])
    if not isinstance(refs, list):
        raise ValueError("segment['extra_material_refs'] 必须是 list")
    refs.append(tid)
    return tid


def _validate_keep_blocks(keep_blocks_us: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not keep_blocks_us:
        raise ValueError("keep_blocks_us 不能为空")
    normalized: list[tuple[int, int]] = []
    prev_end = -1
    for idx, block in enumerate(keep_blocks_us):
        if not isinstance(block, (tuple, list)) or len(block) != 2:
            raise ValueError(f"keep_blocks_us[{idx}] 必须是二元组 (start_us, end_us)")
        s, e = int(block[0]), int(block[1])
        if s < 0 or e <= s:
            raise ValueError(f"keep_blocks_us[{idx}] 区间非法: ({s}, {e})")
        if s < prev_end:
            raise ValueError(f"keep_blocks_us[{idx}] 未按升序排列或存在重叠: ({s}, {e}) < {prev_end}")
        normalized.append((s, e))
        prev_end = e
    return normalized


def _slice_track_segments_by_blocks(segments: list[dict], blocks: list[tuple[int, int]]) -> list[dict]:
    import copy
    new_segments: list[dict] = []
    cursor_tl = 0
    for b_start, b_end in blocks:
        block_dur = b_end - b_start
        seg_matched = False
        for seg in segments:
            tr = seg.get("target_timerange") or {}
            seg_start = int(tr.get("start", 0))
            seg_dur = int(tr.get("duration", 0))
            seg_end = seg_start + seg_dur
            ov_start = max(b_start, seg_start)
            ov_end = min(b_end, seg_end)
            if ov_end <= ov_start:
                continue
            seg_matched = True
            ov_dur = ov_end - ov_start
            speed = float(seg.get("speed") or 1.0)
            if speed <= 0:
                speed = 1.0
            sr = seg.get("source_timerange") or {"start": 0, "duration": round(seg_dur * speed)}
            src_base = int(sr.get("start", 0))
            src_offset = round((ov_start - seg_start) * speed)
            src_dur = round(ov_dur * speed)

            new_seg = copy.deepcopy(seg)
            new_seg["id"] = nid()
            new_seg["target_timerange"] = {
                "start": cursor_tl + (ov_start - b_start),
                "duration": ov_dur,
            }
            new_seg["source_timerange"] = {
                "start": src_base + src_offset,
                "duration": src_dur,
            }
            new_segments.append(new_seg)
        if not seg_matched:
            raise ValueError(f"keep block ({b_start}, {b_end}) 未命中任何主轨片段")
        cursor_tl += block_dur
    return new_segments


def apply_keep_blocks(value: dict, keep_blocks_us: list[tuple[int, int]]) -> dict:
    """按 keep_blocks_us=[(start_us, end_us), ...] 对主视频轨（及同步主音频轨）非破坏性重排，
    重算 source_timerange（保留 speed 倍率）并将 target_timerange 从 0 连续重排，更新 duration。"""
    import copy
    blocks = _validate_keep_blocks(keep_blocks_us)
    out = copy.deepcopy(value)
    tracks = out.get("tracks")
    if not isinstance(tracks, list):
        raise ValueError("draft content 缺少 tracks 列表")
    video_tracks = [t for t in tracks if isinstance(t, dict) and t.get("type") == "video" and t.get("segments")]
    if not video_tracks:
        raise ValueError("draft content 没有包含片段的视频轨")
    primary_video = video_tracks[0]
    primary_segs = primary_video.get("segments", [])
    v_start = min(int((s.get("target_timerange") or {}).get("start", 0)) for s in primary_segs)
    v_end = max(
        int((s.get("target_timerange") or {}).get("start", 0))
        + int((s.get("target_timerange") or {}).get("duration", 0))
        for s in primary_segs
    )
    primary_video["segments"] = _slice_track_segments_by_blocks(primary_segs, blocks)

    # 若存在与主视频起止一致的独立音频轨（如分离后的人声轨），同步裁剪
    for tr in tracks:
        if not isinstance(tr, dict) or tr.get("type") != "audio":
            continue
        asegs = tr.get("segments") or []
        if not asegs:
            continue
        a_start = min(int((s.get("target_timerange") or {}).get("start", 0)) for s in asegs)
        a_end = max(
            int((s.get("target_timerange") or {}).get("start", 0))
            + int((s.get("target_timerange") or {}).get("duration", 0))
            for s in asegs
        )
        if a_start == v_start and a_end == v_end:
            try:
                tr["segments"] = _slice_track_segments_by_blocks(asegs, blocks)
            except ValueError:
                pass

    total_dur = sum(e - s for s, e in blocks)
    out["duration"] = total_dur
    return out


# ---------------------------------------------------------------- 复刻参考标题样式

def clone_text_track_from_reference(ref_value: dict, target_value: dict, text: str, *,
                                    duration_us: int | None = None,
                                    ref_track: dict | None = None) -> tuple[dict, dict]:
    """把参考时间线（ref_value）里已有的整条文本轨样式复刻到 target_value，并写入新标题。

    深拷 reference 的 text track + 其 text material + 段引用的全部 aux 材质（标题通常是
    一个 `sticker_animation` 空 stub），**全部换新 UUID**，回填
    `seg["material_id"]` / `seg["extra_material_refs"]`，再把 track append 进
    `target_value["tracks"]`、材质 append 进对应桶。

    `duration_us` 默认取 **target_value["duration"]**（标题铺满本片自身时长）——不要用
    参考时间线的时长。target 时长为 0（空时间线）直接报错，调用方应在探测阶段跳过。

    只克隆参考轨的**第一个段**；多于一个段时抛错，避免静默丢掉其余字幕行。
    返回 (新 track, 新 text material)。
    """
    import copy
    trk = ref_track or find_track(ref_value, "text")
    if not trk or not trk.get("segments"):
        raise ValueError("参考时间线没有 text track 或其中没有段，无法取样式")
    if len(trk["segments"]) > 1:
        raise ValueError(f"参考 text track 有 {len(trk['segments'])} 段，请逐段自行处理")
    ref_seg = trk["segments"][0]

    if duration_us is None:
        duration_us = int(target_value.get("duration") or 0)
    if duration_us <= 0:
        raise ValueError("目标时间线 duration=0（空时间线），应跳过")

    ref_mats = ref_value.get("materials") or {}
    bucket_of: dict[str, str] = {}
    for bucket, objs in ref_mats.items():
        if isinstance(objs, list):
            for o in objs:
                if isinstance(o, dict) and o.get("id"):
                    bucket_of[o["id"]] = bucket

    def _ref_mat_of(mid: str | None, bucket: str) -> dict:
        src = next((o for o in (ref_mats.get(bucket) or [])
                    if isinstance(o, dict) and mid and o.get("id") == mid), None)
        if src is None:
            raise ValueError(
                f"参考段引用悬空：materials.{bucket} 中找不到 id={mid!r}"
                f"（bucket 现有 {len(ref_mats.get(bucket) or [])} 条），拒绝兜底取 bucket[0]")
        return src

    src_mat = _ref_mat_of(ref_seg.get("material_id"), "texts")
    new_mat = set_text_material_text(copy.deepcopy(src_mat), text)
    new_mat["id"] = nid()
    put_material(target_value, "texts", new_mat)

    new_aux_ids: list[str] = []
    for aid in (ref_seg.get("extra_material_refs") or []):
        bucket = bucket_of.get(aid)
        if not bucket:
            continue  # 悬空 ref（参考草稿自身脏数据），不带过来
        src_aux = next(o for o in ref_mats[bucket] if isinstance(o, dict) and o.get("id") == aid)
        new_aux = copy.deepcopy(src_aux)
        new_aux["id"] = nid()
        put_material(target_value, bucket, new_aux)
        new_aux_ids.append(new_aux["id"])

    new_track = copy.deepcopy(trk)
    new_track["id"] = nid()
    seg = new_track["segments"][0]
    seg["id"] = nid()
    seg["material_id"] = new_mat["id"]
    seg["extra_material_refs"] = new_aux_ids
    seg["target_timerange"] = {"start": 0, "duration": int(duration_us)}
    if isinstance(seg.get("source_timerange"), dict):
        seg["source_timerange"] = {"start": int(seg["source_timerange"].get("start", 0)),
                                   "duration": int(duration_us)}
    target_value.setdefault("tracks", []).append(new_track)
    return new_track, new_mat


# ---------------------------------------------------------------- 剪映进程守卫

_JIANYING_PROCESS = "JianyingPro.exe"
_BOM = b"\xef\xbb\xbf"


def jianying_process_running() -> bool:
    """检测本机是否有 JianyingPro.exe 进程（Windows tasklist 精确镜像名匹配；非 Windows 返回 False）。

    口径与 jianying-editor-skill 的 `_assert_editor_closed` 一致：
    `tasklist /FI "IMAGENAME eq JianyingPro.exe" /NH`，stdout 命中进程名即视为在运行。
    """
    if os.name != "nt":
        return False
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {_JIANYING_PROCESS}", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    except OSError as exc:
        raise RuntimeError(f"cannot verify Jianying is closed: {exc}") from exc
    return _JIANYING_PROCESS in (completed.stdout or "")


def assert_jianying_closed(*, allow_running: bool = False) -> str | None:
    """写盘前进程提醒：JianyingPro.exe 运行不再拒绝写入，仅返回提醒文案。

    - 剪映未运行 → 返回 None；
    - 正在运行 → 返回提醒描述（不抛错、不阻断）：旧会话保存/退出会覆盖本次写入，
      建议写前彻底退出剪映、写后重开草稿核对，须写进报告告知用户；
    - `allow_running` 仅历史兼容参数，不再影响行为（函数名保留旧称以兼容调用方）。

    口径说明：本层只查进程且仅提醒；草稿目录 `.locked` 文件由上游 `jianying_project`
    的 `_guard_write` 硬守卫兜底（.locked 存在一律阻断并询问用户），本层不再重复检查。
    """
    if not jianying_process_running():
        return None
    return (f"{_JIANYING_PROCESS} 正在运行，仅提醒不阻断写入；"
            "风险：旧会话保存/退出时会覆盖本次写入，建议写前彻底退出剪映、"
            "写后重开草稿核对，须在报告中告知用户。")


# ---------------------------------------------------------------- 副本一致性辅助

def _looks_encrypted(data: bytes) -> bool:
    """与上游 jianying_project 同口径：去掉 BOM/空白后不以 `{` 开头即视为加密容器。"""
    return not data.lstrip(_BOM + b"\r\n\t ").startswith(b"{")


def _replica_role(path: Path) -> str:
    """副本角色（与上游 `_replica_role` 口径一致）：
    - 草稿根镜像主文件 `draft_content.json` → root-mirror（error）；
    - 根镜像备份 `draft_content.json.bak` → root-mirror-backup（warning）；
    - 其余 `.bak` → writable-backup（warning）；
    - `template*` → writable-template（error）；未知副本默认 writable-backup（warning）。
    """
    name = path.name
    if name == "draft_content.json":
        return "root-mirror"
    if name == "draft_content.json.bak":
        return "root-mirror-backup"
    if name.endswith(".bak"):
        return "writable-backup"
    if name.startswith("template"):
        return "writable-template"
    return "writable-backup"


def _role_is_error(role: str) -> bool:
    """error 级角色：根镜像主文件、模板副本、未知副本；备份类角色为 warning 级（同上游）。"""
    return role not in {"writable-backup", "root-mirror-backup"}


# ---------------------------------------------------------------- 事务写回

def _validate_or_raise(value: dict, timeline_id: str) -> None:
    """validate_content 返回契约 ok+errors 双字段都查：ok 为假或 errors 非空一律拒绝。"""
    import jianying_project  # load_editor_api 已把其目录加入 sys.path
    r = jianying_project.validate_content(value, expected_id=timeline_id)
    if isinstance(r, dict):
        ok, errors = r.get("ok", True), r.get("errors") or []
    else:
        ok, errors = True, r or []   # 兼容旧式纯 list/None 返回
    if not ok or errors:
        raise ValueError(f"validate_content 未通过: ok={ok} errors={errors}")


def _canonical(value: dict) -> str:
    """canonical 语义指纹：排序键 + 紧凑分隔符，用于回读值与写入值比对。"""
    import json
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _attach_guard_note(result: dict, kit_note: str | None) -> None:
    """把本层放行事实串注入写回结果；上游 `guard.note` 作为兜底（本层 note 优先）。"""
    if not isinstance(result, dict):
        return
    guard = result.get("guard")
    upstream_note = guard.get("note") if isinstance(guard, dict) else None
    result["guard_note"] = kit_note or upstream_note


def validate_and_write(p, timeline_id: str, value: dict, *, allow_running: bool = False) -> dict:
    """validate_content 逐条校验通过后走 _write_content 写回（单条）。

    写盘前先过 `assert_jianying_closed` 进程提醒（剪映在运行不阻断，仅返回提醒；
    `allow_running` 仅历史兼容并透传给上游写入口）。提醒串（本层 note 与上游
    guard.note 取其一）注入返回 dict 的 `guard_note`。草稿 `.locked` 存在时上游
    `_guard_write` 一律阻断并询问用户。_write_content 写后回读比对失败会
    _restore_backup 自动回滚并抛错（已实测）——批量写用 write_with_snapshot
    （自建快照+逐条复核+停错，双保险）。
    """
    guard_note = assert_jianying_closed(allow_running=allow_running)
    _validate_or_raise(value, timeline_id)
    result = p._write_content(timeline_id, value, allow_running=allow_running)
    _attach_guard_note(result, guard_note)
    return result


def snapshot_draft(draft_root: str | os.PathLike) -> Path:
    """写前整草稿 copytree 快照：`<draft>_bak_<ts>`（同秒碰撞自动加后缀），返回快照目录。"""
    root = Path(draft_root)
    base = f"{root.name}_bak_{time.strftime('%Y%m%d_%H%M%S')}"
    bak = root.parent / base
    idx = 1
    while bak.exists():
        bak = root.parent / f"{base}_{idx}"
        idx += 1
    shutil.copytree(root, bak)
    return bak


def _collect_affected_rel_paths(
    p,
    draft_root: Path,
    tids: list[str],
    committed_results: list[dict],
) -> list[str]:
    """收集受影响时间线（含已提交与失败当前条）在 draft_root 下的相对 POSIX 路径。"""
    resolved_root = draft_root.resolve()
    rels: list[str] = []
    seen: set[str] = set()

    def _add_candidate(raw_path) -> None:
        if not isinstance(raw_path, (str, os.PathLike)):
            return
        cand = Path(raw_path)
        if not cand.is_absolute():
            rel = cand.as_posix()
        else:
            try:
                rel = cand.resolve().relative_to(resolved_root).as_posix()
            except ValueError:
                return
        if rel and rel != "." and rel not in seen:
            seen.add(rel)
            rels.append(rel)

    for res in committed_results:
        if isinstance(res, dict):
            for fw in res.get("files_written") or []:
                _add_candidate(fw)

    replica_paths = getattr(p, "replica_paths", None)
    for tid in tids:
        _add_candidate(_primary_path(p, tid))
        if callable(replica_paths):
            for rp in replica_paths(tid) or []:
                _add_candidate(rp)
    return rels


def _rollback_from_snapshot(
    draft_root: Path,
    bak: Path,
    rel_paths: list[str],
) -> tuple[list[str], list[tuple[str, str]]]:
    """从快照目录恢复本次受影响文件，返回 (已恢复列表, 恢复失败 [(rel, err), ...])。"""
    restored: list[str] = []
    rollback_errors: list[tuple[str, str]] = []
    for rel in rel_paths:
        src = bak / rel
        dst = draft_root / rel
        tmp_dst = None
        try:
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp_dst = dst.parent / f"{dst.name}.rollback_{uuid.uuid4().hex[:8]}.tmp"
                shutil.copy2(src, tmp_dst)
                os.replace(tmp_dst, dst)
                tmp_dst = None
                restored.append(rel)
            elif dst.is_file():
                dst.unlink()
                restored.append(rel)
        except Exception as exc:
            if tmp_dst is not None and tmp_dst.exists():
                try:
                    tmp_dst.unlink()
                except OSError:
                    pass
            rollback_errors.append((rel, str(exc)))
    return restored, rollback_errors


def _primary_path(p, timeline_id: str) -> Path | None:
    raw = p.content_path(timeline_id)
    if not isinstance(raw, (str, os.PathLike)):
        return None
    return Path(raw)


def _file_baseline(path: Path) -> dict:
    """文件基线：存在性、mtime_ns、sha256（写前/写后/复核时刻各记一份）。"""
    if not path.is_file():
        return {"existed": False, "mtime_ns": None, "sha256": None}
    stat = path.stat()
    return {"existed": True, "mtime_ns": stat.st_mtime_ns,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write_with_snapshot(p, draft_root: str | os.PathLike,
                        writes: list[tuple[str, dict]], *,
                        allow_running: bool = False) -> list:
    """批量写盘防护：守卫 → 全部 validate 通过 → 写前快照 → 逐条 _write_content + 磁盘复核。

    写盘前先过 `assert_jianying_closed` 进程提醒：剪映在运行不阻断，提醒写进每条结果的
    `guard_note` 供报告落盘；草稿 `.locked` 存在时上游 `_guard_write` 一律阻断并询问用户。
    `allow_running` 仅历史兼容参数，同时透传给上游写入口，不再影响行为。
    _write_content 自身在写后回读比对失败时会 _restore_backup 自动回滚（已实测）；
    本函数的快照+逐条复核为**双保险**：
    任一条失败即停（后续不写），并**自动从写前快照回滚本次已提交的时间线及受影响文件**；
    若自动回滚成功则在报错中说明已回滚的时间线与快照路径；若自动回滚失败则在报错中返回
    快照位置、受影响时间线与手动回滚命令（robocopy /MIR 快照 → 草稿）。

    每条写前记录主文件基线（mtime_ns + sha256），写后复核两个窗口：
    回读语义与写入值一致（canonical 比对）、复核时刻与写后首次落盘状态一致。
    局限：整批全部结束之后的回改不在检测窗口内；写前外部改动由上游写前备份兜底（可回滚还原）。
    writes: [(timeline_id, value), ...]；返回逐条 _write_content 的结果列表。
    """
    guard_note = assert_jianying_closed(allow_running=allow_running)
    for tid, value in writes:
        _validate_or_raise(value, tid)          # 全部 validate 通过才动手
    root = Path(draft_root)
    bak = snapshot_draft(root)
    results = []
    committed_tids: list[str] = []
    for i, (tid, value) in enumerate(writes):
        try:
            primary = _primary_path(p, tid)
            pre_baseline = _file_baseline(primary) if primary is not None else None
            written = p._write_content(tid, value, allow_running=allow_running)
            post_baseline = _file_baseline(primary) if primary is not None else None
            decoded = verify_on_disk(p, tid)     # 首次复核结果直接复用，不再二次读盘
            _check_post_write(p, tid, pre_baseline, post_baseline, value, verify_value=decoded)
            _attach_guard_note(written, guard_note)
            results.append(written)
            committed_tids.append(tid)
        except Exception as e:
            affected_tids = list(committed_tids) + ([tid] if tid not in committed_tids else [])
            rel_paths = _collect_affected_rel_paths(p, root, affected_tids, results)
            restored, rollback_errors = _rollback_from_snapshot(root, bak, rel_paths)
            skipped = len(writes) - i - 1
            if not rollback_errors:
                raise RuntimeError(
                    f"写入失败于第 {i + 1} 条 {tid}（已停，后续 {skipped} 条未写）：{e}\n"
                    f"已自动从快照回滚受影响时间线 {affected_tids}（恢复 {len(restored)} 个文件）；"
                    f"快照保留于：{bak}"
                ) from e
            err_detail = "; ".join(f"{rel}: {err}" for rel, err in rollback_errors)
            raise RuntimeError(
                f"写入失败于第 {i + 1} 条 {tid}（已停，后续 {skipped} 条未写）：{e}\n"
                f"自动回滚未完全成功！快照位置：{bak}；受影响时间线：{affected_tids}；"
                f"失败文件：[{err_detail}]\n"
                f"手动回滚命令：robocopy /MIR \"{bak}\" \"{root}\""
            ) from e
    return results


def _check_post_write(p, timeline_id: str, pre_baseline: dict | None,
                      post_baseline: dict | None, expected_value: dict | None, *,
                      verify_value: dict | None = None) -> None:
    """写前基线复核，覆盖两个外部回改窗口：

    - 写中/写后回改：回读语义必须等于本次写入值（canonical 比对，不等即疑似会话保存）；
    - 复核窗口内回改：写后首次落盘状态（mtime_ns/sha256）与复核时刻必须一致。

    `pre_baseline` 为写前基线（留档/兜底对照）；不与写后状态直接比——本次写入本身会改变
    mtime/sha。局限见 `write_with_snapshot` docstring。
    """
    if pre_baseline is None:
        return
    primary = _primary_path(p, timeline_id)
    if primary is None:
        return
    if not primary.is_file():
        raise RuntimeError(f"目标线 {timeline_id} 主文件写入后缺失：{primary}")
    decoded = verify_value
    if decoded is None:
        decoded = p.decode(primary).value
    if expected_value is not None and _canonical(decoded) != _canonical(expected_value):
        raise RuntimeError(
            f"目标线 {timeline_id} 主文件回读与本次写入值不一致（疑似剪映会话保存/外部回改）：{primary}；"
            "请关闭剪映后从写前快照恢复重试。")
    if post_baseline is not None:
        cur = _file_baseline(primary)
        if cur["sha256"] != post_baseline["sha256"] or cur["mtime_ns"] != post_baseline["mtime_ns"]:
            raise RuntimeError(
                f"目标线 {timeline_id} 主文件在复核窗口内又被改动（疑似剪映会话保存）：{primary}；"
                "请关闭剪映后从写前快照恢复重试。")


def _check_replicas(p, timeline_id: str, primary_path: Path,
                    primary_encrypted: bool, primary_sha: str) -> tuple[list[str], list[str]]:
    """副本分级复核（与上游 validate 口径一致），返回 (errors, warnings)：

    - 同编码形态（同为加密 / 同为明文）下副本原始字节 sha256 必须等于主文件；
      不一致按角色分级：备份类（`.bak` / 根镜像备份）warning，其余（模板、根镜像主文件）error；
    - 副本缺失记 warning（跳过，不补建）；副本不可读（OSError）记 error，不裸崩；
    - 编码形态不同（一明一密）跳过字节比对。
    """
    errors: list[str] = []
    warnings: list[str] = []
    replica_paths = getattr(p, "replica_paths", None)
    if not callable(replica_paths):
        return errors, warnings
    for cand_str in replica_paths(timeline_id):
        cand = Path(cand_str)
        if cand.resolve() == primary_path.resolve():
            continue
        if not cand.is_file():
            warnings.append(f"Replica missing on disk (skipped): {cand}")
            continue
        try:
            cand_bytes = cand.read_bytes()
        except OSError as exc:
            errors.append(f"Replica unreadable: {cand}: {exc}")
            continue
        if _looks_encrypted(cand_bytes) != primary_encrypted:
            continue  # 编码形态不同，不做字节 sha 比对（与上游 validate 口径一致）
        if hashlib.sha256(cand_bytes).hexdigest() != primary_sha:
            msg = f"Replica sha256 differs from primary: {cand}"
            if _role_is_error(_replica_role(cand)):
                errors.append(msg)
            else:
                warnings.append(msg)
    return errors, warnings


def verify_on_disk(p, timeline_id: str) -> dict:
    """独立磁盘复核：重新 decode 主文件，并按上游 validate 口径比对已存在副本 sha256。

    - 副本分级见 `_check_replicas`：`.bak`/备份类不一致记 warning，模板/根镜像主文件记 error；
      缺失副本 warning、不可读副本 error，均不裸崩；
    - 根镜像对（草稿根 `draft_content.json` / `.bak`）仅在目标线是活动线
      （`main_timeline_id`）时由上游纳入副本集；非活动线不写根镜像、这里也不比对；
    - 语义回读比对由上游 `write_content` 的回滚闭环兜底；本函数只做 sha 复核，
      不在此重复 canonical 语义比对；返回解密 value 供调用方断言。
    非真实路径 / 无 `replica_paths` 接口的假项目（测试夹具）跳过字节比对。
    """
    raw = p.content_path(timeline_id)
    if not isinstance(raw, (str, os.PathLike)):
        return p.decode(raw).value
    primary_path = Path(raw)
    primary = p.decode(primary_path)
    if not primary_path.is_file():
        return primary.value
    primary_bytes = primary_path.read_bytes()
    primary_encrypted = _looks_encrypted(primary_bytes)
    primary_sha = hashlib.sha256(primary_bytes).hexdigest()
    errors, warnings = _check_replicas(p, timeline_id, primary_path, primary_encrypted, primary_sha)
    if errors:
        raise RuntimeError(
            f"verify_on_disk 副本一致性校验失败: {errors}"
            + (f"；warnings: {warnings}" if warnings else ""))
    return primary.value


# ---------------------------------------------------------------- 封面抽取

def estimate_main_end_us(value: dict, *, short_us: int = 3_000_000) -> int:
    """估主内容结束点（微秒）：从末尾向前剔除连续的「时长 < short_us 的短段」（片尾贴片实测约
    1.67s，主内容段通常 ≥5s，故阈值取 3s），剩余段的最大 end 即主内容结束点；若全部被剔除
    则回退 value["duration"] 并告警。只统计 video 轨段（片尾是视频贴片）。
    显式覆盖走 --main-end-us / 直接给 pick_cover 传 main_end_us。"""
    segs = []
    for tr in value.get("tracks", []):
        if tr.get("type") != "video":
            continue
        for s in tr.get("segments", []):
            tt = s.get("target_timerange") or {}
            start = int(tt.get("start", 0))
            segs.append((start, start + int(tt.get("duration", 0))))
    if not segs:
        return int(value.get("duration") or 0)
    segs.sort()
    kept = list(segs)
    while kept and (kept[-1][1] - kept[-1][0]) < short_us:
        kept.pop()
    if not kept:
        warnings.warn("全部视频段都是短段，主内容结束点回退 value['duration']", RuntimeWarning)
        return int(value.get("duration") or 0)
    return max(e for _, e in kept)

def safe_imwrite(frame, out_path: str | os.PathLike, ext: str = ".png") -> bool:
    """cv2.imwrite 对含中文路径静默失败，用 imencode + write_bytes 绕开。"""
    import cv2
    ok, buf = cv2.imencode(ext, frame)
    if not ok:
        return False
    Path(out_path).write_bytes(buf.tobytes())
    return Path(out_path).exists()


def rotation_to_cv2(rotation) -> int | None:
    """clip.rotation（度）→ cv2.rotate 常量；不需旋转返回 None。

    ±1° 视为噪声忽略；-180→ROTATE_180、-90→ROTATE_90_COUNTERCLOCKWISE 已实证，
    +90 取对称补 ROTATE_90_CLOCKWISE；其余值无法用 cv2.rotate 表达，抛错交人工确认朝向。
    """
    import cv2
    r = float(rotation or 0.0) % 360.0
    for center, code in ((0.0, None), (90.0, cv2.ROTATE_90_CLOCKWISE),
                         (180.0, cv2.ROTATE_180), (270.0, cv2.ROTATE_90_COUNTERCLOCKWISE)):
        if abs(((r - center + 180.0) % 360.0) - 180.0) <= 1.0:
            return code
    raise ValueError(f"clip.rotation={rotation} 无法用 cv2.rotate 表达，需人工确认朝向")


# 搬运片源识别：文件名/路径带平台话题标签或平台名（顶层搬运片常带烧录字幕/水印）。
_REPOST_PATTERN = re.compile(
    r"#|抖音|快手|视频号|小红书|youtube|douyin|kuaishou|xiaohongshu|搬运", re.I)


def _is_repost_source(material: dict) -> bool:
    name = str(material.get("material_name") or "")
    path = str(material.get("path") or "")
    return bool(_REPOST_PATTERN.search(name) or _REPOST_PATTERN.search(path))


def _track_layer(tr: dict) -> int:
    """轨道层级键（越大越前景）：取轨道内段级 `render_index` 的最大值（缺省回退
    `track_render_index`）；基础主轨段不带层级字段，记 -1（视为最底层）。
    不再用 tracks 数组下标判定层级——数组序与渲染层级可能不一致。
    """
    ridx: list[int] = []
    for seg in tr.get("segments", []):
        if not isinstance(seg, dict):
            continue
        for key in ("render_index", "track_render_index"):
            v = seg.get(key)
            if isinstance(v, int) and not isinstance(v, bool):
                ridx.append(v)
                break
    return max(ridx) if ridx else -1


def pick_cover(value: dict, main_end_us: int, *, candidates_per_seg: int = 6,
               prefer_lower_track: bool = True) -> dict | None:
    """从时间线 value 的源素材里挑封面帧，返回
    {'path','src_time_us','sharpness','rotation'} 或 None。跳过片尾段与 path='' 的复合片段。
    rotation 取胜出段的 clip.rotation，调用方抽帧后按 rotation_to_cv2 应用（cv2 不管手动旋转）。

    `prefer_lower_track=True`（默认）：优先底层视频轨——先排除搬运片源（文件名/路径带
    平台话题标签或平台名的顶层搬运片，常带烧录字幕水印），同类内再按段级 `render_index`
    判定底层（层级值越小越靠后；基础轨无字段视为最底层）优先，最后才比拉普拉斯方差；
    `prefer_lower_track=False` 退回旧口径：跨所有段只取清晰度最高者。
    搬运片是唯一可用源时兜底选取，不直接返回 None。
    """
    import cv2
    mats = {m.get("id"): m for bucket in (value.get("materials") or {}).values()
            if isinstance(bucket, list) for m in bucket if isinstance(m, dict)}
    cands: list[tuple[int, int, float, dict]] = []  # (class_rank, layer, -sharpness, result)
    for tr in value.get("tracks", []):
        if tr.get("type") != "video":
            continue
        layer = _track_layer(tr)
        for seg in tr.get("segments", []):
            tt = seg.get("target_timerange") or {}
            if int(tt.get("start", 0)) >= main_end_us:
                continue  # 片尾段
            m = mats.get(seg.get("material_id"), {})
            path = m.get("path") or ""
            if not path:
                continue  # 复合片段
            st = seg.get("source_timerange") or {}
            base, dur = int(st.get("start", 0)), int(st.get("duration", 0))
            rot = (seg.get("clip") or {}).get("rotation", 0.0)
            cap = cv2.VideoCapture(path)
            if not cap.isOpened():
                continue
            try:
                for i in range(candidates_per_seg):
                    t = base + int(dur * (i + 0.5) / candidates_per_seg)
                    cap.set(cv2.CAP_PROP_POS_MSEC, t / 1000.0)
                    ok, frame = cap.read()
                    if not ok:
                        continue
                    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    sc = float(cv2.Laplacian(g, cv2.CV_64F).var())
                    result = {"path": path, "src_time_us": t, "sharpness": sc, "rotation": rot}
                    rank = 1 if _is_repost_source(m) else 0
                    cands.append((rank, layer, -sc, result))
            finally:
                cap.release()
    if not cands:
        return None
    if prefer_lower_track:
        cands.sort(key=lambda c: (c[0], c[1], c[2]))
        return cands[0][3]
    return max(cands, key=lambda c: c[3]["sharpness"])[3]


# ---------------------------------------------------------------- CLI

def _parse_blocks_arg(raw: str) -> list[tuple[int, int]]:
    import json
    p = Path(raw)
    if p.is_file():
        data = json.loads(p.read_text(encoding="utf-8"))
        return [(int(item[0]), int(item[1])) for item in data]
    blocks: list[tuple[int, int]] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"非法块格式 {part!r}，应为 start_us:end_us 或 JSON 文件路径")
        s, e = part.split(":", 1)
        blocks.append((int(s), int(e)))
    return blocks


def _main(argv: list[str]) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="剪映草稿统一操作与批量工具")
    ap.add_argument("cmd", choices=["probe", "silence", "cover", "keep-blocks"])
    ap.add_argument("--draft", help="草稿根目录（probe/cover/keep-blocks 必填）")
    ap.add_argument("--timeline", help="时间线名或 ID（keep-blocks 必填）")
    ap.add_argument("--blocks", help="keep-blocks 保留区间：start:end,... 或 JSON 数组文件路径")
    ap.add_argument("--apply", action="store_true", help="keep-blocks 实际落盘（默认 dry-run 只输出预览）")
    ap.add_argument("--audio", help="音频文件（silence 必填）")
    ap.add_argument("--out", help="probe：结果 JSON 路径（默认 ./probe.json）；cover：输出目录（默认 cwd）")
    ap.add_argument("--main-end-us", type=int, default=None,
                    help="显式指定主内容结束点（微秒），覆盖默认的尾部短段剔除估计")
    ap.add_argument("--no-prefer-lower-track", action="store_true",
                    help="封面取帧退回旧口径：跨所有视频段只取清晰度最高者（默认优先底层素材轨、跳过顶层搬运片）")
    ap.add_argument("--editor-scripts", default=str(DEFAULT_EDITOR_SCRIPTS))
    a = ap.parse_args(argv)

    if a.cmd == "silence":
        if not a.audio:
            ap.error("silence 需要 --audio <音频文件>")
        print(leading_silence_us(a.audio)); return 0
    if not a.draft:
        ap.error(f"{a.cmd} 需要 --draft <草稿根目录>")

    jp, _ = load_editor_api(a.editor_scripts)
    p = jp.JianyingProject(a.draft)

    if a.cmd == "keep-blocks":
        if not a.timeline or not a.blocks:
            ap.error("keep-blocks 需要 --timeline 与 --blocks")
        entry = p.resolve_timeline(a.timeline)
        tid = entry["id"]
        src_val = p.decode(p.content_path(tid)).value
        blocks = _parse_blocks_arg(a.blocks)
        new_val = apply_keep_blocks(src_val, blocks)
        _validate_or_raise(new_val, tid)
        summary = {
            "timeline_id": tid,
            "timeline_name": entry.get("name"),
            "old_duration_us": src_val.get("duration"),
            "new_duration_us": new_val.get("duration"),
            "kept_blocks": len(blocks),
            "dry_run": not a.apply,
        }
        if not a.apply:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        res = write_with_snapshot(p, a.draft, [(tid, new_val)])
        summary["guard_note"] = res[0].get("guard_note") if res else None
        summary["written"] = True
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "probe":
        rows = []
        for e in sorted(p.timeline_entries(), key=lambda x: x["name"]):
            v = p.decode(p.content_path(e["id"])).value
            rows.append({"name": e["name"], "id": e["id"], "duration_us": v.get("duration"),
                         "tracks": [t.get("type") for t in v.get("tracks", [])]})
        out_json = Path(a.out) if a.out else Path.cwd() / "probe.json"
        out_json.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"probe -> {out_json}（{len(rows)} 条）"); return 0

    if a.cmd == "cover":
        import cv2
        out_dir = Path(a.out) if a.out else Path.cwd()
        out_dir.mkdir(parents=True, exist_ok=True)
        report = []
        for e in sorted(p.timeline_entries(), key=lambda x: x["name"]):
            v = p.decode(p.content_path(e["id"])).value
            # 主内容结束点：默认走尾部短段剔除估计，--main-end-us 可显式覆盖
            main_end = a.main_end_us if a.main_end_us is not None else estimate_main_end_us(v)
            best = pick_cover(v, main_end_us=main_end,
                              prefer_lower_track=not a.no_prefer_lower_track)
            row = {"name": e["name"], "main_end_us": main_end}
            report.append(row)
            if not best:
                print(f"{e['name']}: 无可用源段"); row["error"] = "无可用源段"; continue
            cap = cv2.VideoCapture(best["path"])
            cap.set(cv2.CAP_PROP_POS_MSEC, best["src_time_us"] / 1000.0)
            ok, frame = cap.read(); cap.release()
            if not ok:
                print(f"{e['name']}: 取帧失败"); row["error"] = "取帧失败"; continue
            code = rotation_to_cv2(best.get("rotation"))
            if code is not None:
                frame = cv2.rotate(frame, code)   # 草稿段手动旋转 cv2 不会自动应用
            outp = out_dir / f"{e['name']}.png"
            ok_w = safe_imwrite(frame, outp)
            row.update({"written": bool(ok_w), "out_png": str(outp), "sharpness": best["sharpness"],
                        "src": best["path"], "src_time_us": best["src_time_us"],
                        "rotation": best.get("rotation")})
            print(f"{e['name']}: written={ok_w} sharp={best['sharpness']:.1f} src={Path(best['path']).name}@{best['src_time_us']/1e6:.2f}s")
        (out_dir / "cover_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
