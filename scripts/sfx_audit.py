#!/usr/bin/env python3
"""音效同屏与重复度审计。

口径：同屏按**段起止时间重叠**聚屏（禁用间隙阈值）；同屏只允许一条音效；
每预设 ≤2 次；相邻两拍不同声且隔一拍也不同（防 A-B-A）。

输入 JSON（--input 模式）：
{
  "segments": [{"id": "a1", "start": 1.0, "end": 4.2}, ...],
  "sounds":   [{"segment": "a1", "sfx": "打字"}, ...]
}

--draft 模式：解密**只读**回读剪映草稿目录，检查：sound 材质 id 唯一、volume 存在且
≤ 上限（默认 1.0）、同屏不双响、相邻不同声（含 A-B-A）。解密复用只读参考 skill
``jianying-decrypt`` 的纯实现（``jy_pure_crypto.PureCrypto``），不修改该 skill，
不读取 ``crypto_key_store.dat``；草稿目录本身不做任何写入。

兜底选声规则（写 cue 计划时遵守，--input / --draft 两条链路一致）：某拍候选被占用或
超次需要兜底时，必须**排除相邻两拍已用的声音**（含隔一拍的 A-B-A 回环），不得从相邻拍
同名预设里回选；音效材质必须走 ``draft_apply`` 的 ``add_asset`` / ``clone_asset``，
禁止会话内手写材质（``{**src, "id": uuid}`` 会被参考材质原 id 覆盖导致撞 id）。

退出码：0 通过；1 有违规；2 输入错误。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


class DSU:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def load(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data.get("segments"), list) or not isinstance(
        data.get("sounds"), list
    ):
        raise ValueError("缺少 segments / sounds 数组")
    return data


def build_screens(segments: list[dict]) -> dict[str, int]:
    """按区间重叠做传递闭包，返回 段id → 屏号。"""
    n = len(segments)
    dsu = DSU(n)
    for i in range(n):
        for j in range(i + 1, n):
            a, b = segments[i], segments[j]
            if max(a["start"], b["start"]) < min(a["end"], b["end"]):
                dsu.union(i, j)
    roots = sorted({dsu.find(i) for i in range(n)})
    order = {root: idx for idx, root in enumerate(roots)}
    return {segments[i]["id"]: order[dsu.find(i)] for i in range(n)}


def audit(data: dict, max_per_screen: int, max_per_preset: int) -> list[str]:
    segments = data["segments"]
    sounds = data["sounds"]
    screen_of = build_screens(segments)
    spans: dict[int, tuple[float, float]] = {}
    for seg in segments:
        idx = screen_of[seg["id"]]
        lo, hi = spans.get(idx, (seg["start"], seg["end"]))
        spans[idx] = (min(lo, seg["start"]), max(hi, seg["end"]))

    per_screen: dict[int, list[str]] = {}
    unknown: list[str] = []
    for cue in sounds:
        idx = screen_of.get(cue.get("segment"))
        if idx is None:
            unknown.append(f"音效 {cue.get('sfx')} 指向未知段 {cue.get('segment')}")
            continue
        per_screen.setdefault(idx, []).append(cue["sfx"])

    problems: list[str] = list(unknown)

    for idx in sorted(per_screen):
        names = per_screen[idx]
        lo, hi = spans[idx]
        print(f"屏 {idx + 1}  {lo:.2f}-{hi:.2f}s  {len(names)} 条：{'/'.join(names)}")
        if len(names) > max_per_screen:
            problems.append(
                f"屏 {idx + 1}（{lo:.2f}-{hi:.2f}s）同屏双响：{len(names)} 条音效 -> {'/'.join(names)}"
            )

    total: dict[str, int] = {}
    for names in per_screen.values():
        for name in names:
            total[name] = total.get(name, 0) + 1
    for name, count in sorted(total.items()):
        if count > max_per_preset:
            problems.append(f"预设「{name}」共用 {count} 次，超过上限 {max_per_preset}")

    beats = [(idx, per_screen[idx][0]) for idx in sorted(per_screen) if per_screen[idx]]
    for i in range(len(beats) - 1):
        if beats[i][1] == beats[i + 1][1]:
            problems.append(
                f"相邻两拍同声：屏 {beats[i][0] + 1} 与屏 {beats[i + 1][0] + 1} 都是「{beats[i][1]}」"
            )
    for i in range(len(beats) - 2):
        if beats[i][1] == beats[i + 2][1]:
            problems.append(
                f"A-B-A：屏 {beats[i][0] + 1} / {beats[i + 1][0] + 1} / {beats[i + 2][0] + 1}"
                f" 形成「{beats[i][1]}」回环"
            )

    if not per_screen:
        print("没有挂载音效")
    return problems


# ---- --draft 草稿回读模式（修改单 4.1 / 4.2）----

# 分类以材质 type 为准、track 名作兜底；不按名称关键词子串判定，避免 BGM/人声名命中音效词被误判。
SFX_MATERIAL_TYPES = {"sound", "extract_sound", "sound_effect", "audio_effect"}
MUSIC_MATERIAL_TYPES = {"music"}
VOICE_MATERIAL_TYPES = {"voice", "dialogue", "speech", "narration", "voiceover"}
MUSIC_TRACK_KEYWORDS = ("bgm", "music", "音乐")
VOICE_TRACK_KEYWORDS = ("voice", "dialogue", "speech", "narration", "人声", "旁白", "配音", "原声")
DRAFT_SKIP_DIRS = {"subdraft", "deepagent", "Resources", "attachment", "matting", "common_attachment"}


def _decrypt_backend():
    """从只读参考 skill jianying-decrypt 引入纯解密实现；不修改该 skill。"""
    import os

    candidate_dirs = [
        os.environ.get("JIANYING_DECRYPT_SCRIPTS", ""),
        str(Path(__file__).resolve().parents[2] / "jianying-decrypt" / "scripts"),
        r"C:\Users\Admin\.agents\skills\jianying-decrypt\scripts",
    ]
    for directory in candidate_dirs:
        if directory and Path(directory).is_dir():
            sys.path.insert(0, directory)
            from jy_pure_crypto import PureCrypto, looks_encrypted  # type: ignore

            return PureCrypto(), looks_encrypted
    raise RuntimeError(
        "找不到 jianying-decrypt 纯实现脚本（jy_pure_crypto.py）；"
        "可用环境变量 JIANYING_DECRYPT_SCRIPTS 指定其 scripts 目录"
    )


def discover_draft_content_files(draft: Path) -> list[Path]:
    """列出草稿目录下需要回读的 draft_content.json（跳过隐藏目录与子草稿/资源目录）。"""
    found: list[Path] = []
    for path in sorted(draft.rglob("draft_content.json")):
        rel_parts = path.relative_to(draft).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if rel_parts and rel_parts[0] in DRAFT_SKIP_DIRS:
            continue
        found.append(path)
    return found


def _classify_audio(material: dict | None, track_name: str) -> str:
    """按材质 type 判定，track 名作兜底；材质缺失返回 ``missing``。

    不做名称关键词子串匹配：BGM/人声的名字里即便带「星光/叮咚/叮」等字样，
    也不得被误判成 sfx。
    """
    if material is None:
        return "missing"
    mat_type = str(material.get("type", "")).lower()
    tname = str(track_name or "").lower()
    if mat_type in SFX_MATERIAL_TYPES:
        return "sfx"
    if mat_type in MUSIC_MATERIAL_TYPES:
        return "music"
    if mat_type in VOICE_MATERIAL_TYPES:
        return "voice"
    if any(k in tname for k in MUSIC_TRACK_KEYWORDS):
        return "music"
    if any(k in tname for k in VOICE_TRACK_KEYWORDS):
        return "voice"
    return "other"


def audit_draft(
    draft_dir: str,
    *,
    max_volume: float = 1.0,
    max_per_preset: int = 2,
    max_per_screen: int = 1,
) -> tuple[list[str], list[str], dict]:
    """只读回读草稿，返回 (errors, warnings, stats)。不写草稿目录。"""
    draft = Path(draft_dir)
    if not draft.is_dir():
        raise ValueError(f"草稿目录不存在：{draft_dir}")
    crypto, looks_encrypted = _decrypt_backend()
    files = discover_draft_content_files(draft)
    if not files:
        raise ValueError("草稿目录下未找到 draft_content.json")

    errors: list[str] = []
    warnings: list[str] = []
    stats: dict[str, int] = {
        "content_files": len(files),
        "sfx_segments": 0,
        "music_segments": 0,
        "voice_segments": 0,
        "other_segments": 0,
        "missing_segments": 0,
        "missing_volume": 0,
        "over_volume": 0,
        "duplicate_material_ids": 0,
        "double_screens": 0,
        "adjacent_same": 0,
        "over_reuse": 0,
    }

    for path in files:
        rel = path.relative_to(draft)
        raw = path.read_bytes()
        try:
            if looks_encrypted(raw):
                doc = crypto.decrypt_json(raw)
            else:
                doc = json.loads(raw.decode("utf-8-sig"))
        except Exception as exc:  # 单文件失败不阻断其余时间线
            warnings.append(f"{rel}: 解密/解析失败（跳过）：{type(exc).__name__}: {exc}")
            continue
        if not isinstance(doc, dict):
            warnings.append(f"{rel}: 解密后不是 JSON 对象（跳过）")
            continue

        materials = doc.get("materials", {})
        audios = materials.get("audios", []) if isinstance(materials, dict) else []
        audio_index: dict[str, dict] = {}
        seen_ids: dict[str, list[str]] = {}
        for mat in audios:
            if not isinstance(mat, dict):
                continue
            mid = str(mat.get("id", ""))
            seen_ids.setdefault(mid, []).append(str(mat.get("name", "")))
            audio_index[mid] = mat
        for mid, names in seen_ids.items():
            if mid and len(names) > 1:
                stats["duplicate_material_ids"] += 1
                errors.append(
                    f"{rel}: 音频材质 id 重复：{mid}（{', '.join(names)}）——"
                    "禁止会话内手写材质，必须走 draft_apply 的 add_asset / clone_asset"
                )

        cues: list[dict] = []
        for track in doc.get("tracks", []):
            if not isinstance(track, dict) or track.get("type") != "audio":
                continue
            track_name = track.get("name")
            for seg in track.get("segments", []) or []:
                if not isinstance(seg, dict):
                    continue
                mid = str(seg.get("material_id", ""))
                mat = audio_index.get(mid)
                kind = _classify_audio(mat, track_name)
                tr = seg.get("target_timerange", {}) or {}
                start = tr.get("start")
                duration = tr.get("duration")
                end = start + duration if isinstance(start, int) and isinstance(duration, int) else None
                cues.append({
                    "rel": str(rel), "kind": kind, "material_id": mid,
                    "name": (mat or {}).get("name", mid), "volume": seg.get("volume"),
                    "start": start, "duration": duration, "end": end,
                })
                stats[f"{kind}_segments"] = stats.get(f"{kind}_segments", 0) + 1

        for cue in cues:
            label = f"{cue['rel']} 段 {cue['material_id']}（{cue['name']}）"
            if cue["kind"] == "missing":
                warnings.append(f"{label}: 引用的音频材质缺失，仍纳入重叠/相邻检查")
            if cue["volume"] is None:
                if cue["kind"] == "sfx":
                    stats["missing_volume"] += 1
                    errors.append(f"{label}: sound 段缺少 volume（缺省按 100% 播放）")
                else:
                    warnings.append(f"{label}: {cue['kind']} 段缺少 volume")
            elif isinstance(cue["volume"], bool) or not isinstance(cue["volume"], (int, float)):
                errors.append(f"{label}: volume 非数值：{cue['volume']!r}")
            elif cue["volume"] > max_volume:
                if cue["kind"] == "sfx":
                    stats["over_volume"] += 1
                    errors.append(f"{label}: volume={cue['volume']} 超过上限 {max_volume}")
                else:
                    warnings.append(f"{label}: volume={cue['volume']} 超过上限 {max_volume}")

        # 缺失材质段保留进重叠/相邻/A-B-A/超次检查；其余非音效段不参与音效判定。
        sfx = [
            c for c in cues
            if c["kind"] in {"sfx", "missing"} and c["start"] is not None and c["end"] is not None
        ]

        # 同屏聚屏（重叠传递闭包），簇内条数超过阈值即双响。
        cluster = DSU(len(sfx))
        for i in range(len(sfx)):
            for j in range(i + 1, len(sfx)):
                a, b = sfx[i], sfx[j]
                if max(a["start"], b["start"]) < min(a["end"], b["end"]):
                    cluster.union(i, j)
        clusters: dict[int, list[dict]] = {}
        for i, cue in enumerate(sfx):
            clusters.setdefault(cluster.find(i), []).append(cue)
        for members in clusters.values():
            if len(members) > max_per_screen:
                stats["double_screens"] += 1
                names = "、".join(c["name"] for c in members)
                lo = min(c["start"] for c in members) / 1e6
                hi = max(c["end"] for c in members) / 1e6
                errors.append(
                    f"{members[0]['rel']}: 同屏双响：{len(members)} 条音效同屏 -> {names}（{lo:.2f}-{hi:.2f}s）"
                )

        ordered = sorted(sfx, key=lambda c: c["start"])

        def cue_key(c: dict) -> str:
            return c["material_id"] or c["name"]

        for i in range(len(ordered) - 1):
            if cue_key(ordered[i]) == cue_key(ordered[i + 1]):
                stats["adjacent_same"] += 1
                errors.append(f"{ordered[i]['rel']}: 相邻两拍同声：「{ordered[i]['name']}」")
        for i in range(len(ordered) - 2):
            if cue_key(ordered[i]) == cue_key(ordered[i + 2]):
                stats["adjacent_same"] += 1
                errors.append(f"{ordered[i]['rel']}: A-B-A 回环：「{ordered[i]['name']}」在隔一拍后重复")

        reuse: dict[str, int] = {}
        for cue in sfx:
            reuse[cue_key(cue)] = reuse.get(cue_key(cue), 0) + 1
        for key, count in reuse.items():
            if count > max_per_preset:
                stats["over_reuse"] += 1
                errors.append(f"{rel}: 预设「{key}」共用 {count} 次，超过上限 {max_per_preset}")

    return errors, warnings, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="音效同屏与重复度审计")
    parser.add_argument("--input", help="音效计划 JSON（--input 模式）")
    parser.add_argument("--draft", help="剪映草稿目录（只读回读模式，与 --input 二选一）")
    parser.add_argument("--max-per-screen", type=int, default=1)
    parser.add_argument("--max-per-preset", type=int, default=2)
    parser.add_argument("--max-volume", type=float, default=1.0,
                        help="草稿回读模式下 sound 段 volume 上限，默认 1.0")
    args = parser.parse_args(argv)

    if args.draft:
        if args.max_per_screen < 1:
            print("输入错误：--max-per-screen 必须 ≥ 1", file=sys.stderr)
            return 2
        try:
            errors, warnings, stats = audit_draft(
                args.draft,
                max_volume=args.max_volume,
                max_per_preset=args.max_per_preset,
                max_per_screen=args.max_per_screen,
            )
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            print(f"输入错误：{exc}", file=sys.stderr)
            return 2
        print(f"草稿：{args.draft}")
        print(f"统计：{json.dumps(stats, ensure_ascii=False)}")
        for msg in warnings:
            print(f"[提示] {msg}", file=sys.stderr)
        if errors:
            print("", file=sys.stderr)
            for msg in errors:
                print(f"[违规] {msg}", file=sys.stderr)
            return 1
        print("通过：材质 id 唯一、volume 齐全且未超上限、无同屏双响、无相邻同声/回环")
        return 0

    if not args.input:
        print("输入错误：--input 与 --draft 必须提供其一", file=sys.stderr)
        return 2

    try:
        data = load(args.input)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"输入错误：{exc}", file=sys.stderr)
        return 2

    problems = audit(data, args.max_per_screen, args.max_per_preset)
    if problems:
        print("", file=sys.stderr)
        for msg in problems:
            print(f"[违规] {msg}", file=sys.stderr)
        return 1
    print("通过：无同屏双响、无超次、无相邻同声/回环")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
