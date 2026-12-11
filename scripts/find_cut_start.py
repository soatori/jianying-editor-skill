#!/usr/bin/env python3
"""Find a suggested cut start for a processing/material video by sampling frames.

Samples early/mid/late frames, composes a contact sheet, optionally computes a
motion curve (frame-to-frame grayscale difference), and prints a suggested start
timestamp. Read-only against the source video; every output goes to --out
(workspace) — nothing is written beside the source material.

Usage:
    python find_cut_start.py <video> [--out <dir>] [--ffmpeg <path>] [--ffprobe <path>]
                            [--motion-curve] [--samples N]

Dependencies: ffmpeg/ffprobe on PATH (or passed explicitly), Pillow (PIL).
If ffmpeg is not on PATH the tool reports it honestly and exits non-zero; pass
--ffmpeg <path> to use a local build.
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def probe_tool(name: str, explicit: str | None) -> str:
    """Resolve ffmpeg/ffprobe: explicit path wins, else PATH lookup."""
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return str(p)
        raise SystemExit(f"指定的 {name} 不存在或不可执行: {explicit}")
    found = shutil.which(name)
    if found:
        return found
    raise SystemExit(
        f"未在 PATH 找到 {name}；请用 --{name} <路径> 指定，或把 {name} 加入 PATH。"
    )


def pil_available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def video_duration(ffprobe: str, video: str) -> float:
    r = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", video],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if r.returncode != 0:
        raise SystemExit(f"ffprobe 读取时长失败: {r.stderr.strip()}")
    try:
        return float(r.stdout.strip())
    except ValueError:
        raise SystemExit(f"ffprobe 时长解析失败: {r.stdout.strip()!r}")


def extract_frame(ffmpeg: str, video: str, t: float, out_png: Path) -> None:
    r = subprocess.run(
        [ffmpeg, "-ss", f"{t:.3f}", "-i", video, "-frames:v", "1", "-y", str(out_png)],
        capture_output=True,
    )
    if r.returncode != 0 or not out_png.is_file():
        raise SystemExit(f"ffmpeg 抽帧失败 t={t:.3f}s: {r.stderr.decode('utf-8', 'replace').strip()}")


def motion_score(prev, cur) -> float:
    """Mean abs grayscale difference between two PIL frames (0..255 scale)."""
    from PIL import Image, ImageChops
    a = prev.convert("L").resize((160, 90))
    b = cur.convert("L").resize((160, 90))
    diff = ImageChops.difference(a, b)
    hist = diff.histogram()
    total = sum(i * h for i, h in enumerate(hist))
    return total / (160 * 90)


def sample_times(duration: float, n: int) -> list[float]:
    """采样时刻：早/中/晚等分；末点钳到 EOF 之前一帧，避免 -ss 落边界抽不到帧。"""
    last = max(0.0, duration - 1 / 25)
    return [round(min(i / (n - 1) * duration, last), 3) for i in range(n)]


def is_blank_frame(image, threshold: float = 2.0) -> bool:
    """黑帧/空帧/纯色帧判定：灰度均值与标准差都接近 0。"""
    from PIL import ImageStat
    g = image.convert("L")
    stat = ImageStat.Stat(g)
    return stat.mean[0] < threshold and stat.stddev[0] < threshold


def build_contact(frames: list[Path], labels: list[str], out_jpg: Path, width: int = 480) -> None:
    from PIL import Image, ImageDraw
    imgs = []
    for path in frames:
        im = Image.open(path).convert("RGB")
        ratio = width / im.width
        im = im.resize((width, int(im.height * ratio)))
        imgs.append(im)
    gap = 10
    h = sum(im.height for im in imgs) + gap * (len(imgs) - 1)
    sheet = Image.new("RGB", (width, h), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    y = 0
    for im, label in zip(imgs, labels):
        sheet.paste(im, (0, y))
        draw.text((8, y + 8), label, fill=(255, 235, 0))
        y += im.height + gap
    sheet.save(out_jpg, quality=88)


def draw_curve(times: list[float], scores: list[float], out_png: Path) -> None:
    """Simple motion-curve line chart: x = sample time, y = frame diff score."""
    from PIL import Image, ImageDraw
    w, h = 480, 240
    pad = 24
    img = Image.new("RGB", (w, h), (20, 20, 20))
    draw = ImageDraw.Draw(img)
    draw.line([(pad, h - pad), (w - pad, h - pad)], fill=(180, 180, 180))
    draw.line([(pad, pad), (pad, h - pad)], fill=(180, 180, 180))
    if not scores:
        img.save(out_png)
        return
    smax = max(scores) or 1.0
    pts = []
    for i, s in enumerate(scores):
        x = pad + (w - 2 * pad) * i / max(1, len(scores) - 1)
        y = h - pad - (h - 2 * pad) * s / smax
        pts.append((x, y))
    draw.line(pts, fill=(255, 235, 0), width=2)
    for x, y in pts:
        draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(255, 235, 0))
    draw.text((pad + 4, 6), f"motion curve (n={len(times)} samples)", fill=(220, 220, 220))
    img.save(out_png)


def main() -> None:
    ap = argparse.ArgumentParser(description="按早/中/晚抽帧拼对照图并给建议起点")
    ap.add_argument("video", help="待分析的加工素材视频（只读）")
    ap.add_argument("--out", help="输出目录（默认工作区临时目录）；产物只写这里")
    ap.add_argument("--ffmpeg", help="ffmpeg 可执行文件路径（默认 PATH 查找）")
    ap.add_argument("--ffprobe", help="ffprobe 可执行文件路径（默认 PATH 查找）")
    ap.add_argument("--motion-curve", action="store_true",
                    help="输出运动量曲线（相邻抽帧灰度差）并据此给建议起点")
    ap.add_argument("--samples", type=int, default=3,
                    help="抽帧点数（默认 3：早/中/晚）")
    args = ap.parse_args()

    video = Path(args.video)
    if not video.is_file():
        raise SystemExit(f"素材不存在: {video}")

    ffmpeg = probe_tool("ffmpeg", args.ffmpeg)
    ffprobe = probe_tool("ffprobe", args.ffprobe)
    if not pil_available():
        raise SystemExit("缺少 Pillow(PIL)，无法拼图；请先 pip install pillow。")

    out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="cut_start_"))
    out_dir.mkdir(parents=True, exist_ok=True)

    report: dict = {
        "video": str(video),
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "contact_sheet": None,
        "motion_scores": None,
        "suggested_start_s": None,
    }

    duration = video_duration(ffprobe, str(video))
    report["duration_s"] = round(duration, 3)
    if duration <= 0:
        raise SystemExit(f"素材时长异常: {duration}s")

    n = max(2, args.samples)
    times = sample_times(duration, n)

    frames_dir = out_dir / "_frames"
    frames_dir.mkdir(exist_ok=True)
    frames = []
    for i, t in enumerate(times):
        png = frames_dir / f"frame_{i}.png"
        extract_frame(ffmpeg, str(video), t, png)
        frames.append(png)

    from PIL import Image
    blank_frames = [str(p) for p in frames if is_blank_frame(Image.open(p))]
    report["blank_frames"] = blank_frames

    if n == 3:
        tags = ["早", "中", "晚"]
    else:
        tags = [str(i) for i in range(n)]
    labels = [f"{tags[i]} @ {t:.2f}s" for i, t in enumerate(times)]
    contact = out_dir / "cut_start_contact.jpg"
    build_contact(frames, labels, contact)
    report["contact_sheet"] = str(contact)

    if args.motion_curve:
        from PIL import Image
        scores = []
        prev = Image.open(frames[0]).convert("RGB")
        for f in frames[1:]:
            cur = Image.open(f).convert("RGB")
            scores.append(round(motion_score(prev, cur), 3))
            prev = cur
        # 启发式：运动量最高的那一帧段起点作为建议起点（仅供选片参考，人工确认）。
        best = max(range(len(scores)), key=lambda i: scores[i])
        report["motion_scores"] = scores
        report["suggested_start_s"] = round(times[best], 3)
        report["note"] = "运动量启发式建议起点，须结合对照图人工确认；不构成自动定稿。"
        curve = out_dir / "motion_curve.png"
        draw_curve(times, scores, curve)
        report["motion_curve"] = str(curve)
    else:
        # 未算曲线时默认避开片头：建议起点取 15% 处（不超过全长）。
        report["suggested_start_s"] = round(min(duration * 0.15, duration), 3)
        report["note"] = "未启用 --motion-curve；建议起点为默认片头偏移，需结合对照图人工确认。"

    report_path = out_dir / "cut_start_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    report["report_json"] = str(report_path)
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
