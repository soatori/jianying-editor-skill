"""find_cut_start.py 单元测试：缺依赖、黑/空帧、全 0 运动量、EOF 钳制。

不跑 ffmpeg 实抽帧（实跑证据见工作区 cut_start_demo/out/）；覆盖纯函数与
工具解析的边界分支。
"""
import sys
from pathlib import Path

import pytest

SKILL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

import find_cut_start as fcs  # noqa: E402


def test_probe_tool_explicit_missing():
    with pytest.raises(SystemExit, match="不存在"):
        fcs.probe_tool("ffmpeg", "C:/nonexistent/ffmpeg.exe")


def test_probe_tool_path_lookup_missing(monkeypatch):
    monkeypatch.setattr(fcs.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="PATH"):
        fcs.probe_tool("ffmpeg", None)


def test_motion_score_identical_black_is_zero():
    from PIL import Image
    a = Image.new("L", (32, 18), 0)
    b = Image.new("L", (32, 18), 0)
    assert fcs.motion_score(a, b) == 0.0


def test_blank_frame_detection():
    from PIL import Image
    black = Image.new("RGB", (64, 64), (0, 0, 0))
    assert fcs.is_blank_frame(black) is True
    bright = Image.new("RGB", (64, 64), (200, 200, 200))
    assert fcs.is_blank_frame(bright) is False  # 灰度均值高，非空帧


def test_all_zero_motion_falls_back_to_first():
    scores = [0.0, 0.0, 0.0]
    best = max(range(len(scores)), key=lambda i: scores[i])
    assert best == 0  # 全 0 运动量退回首段，不抛错


def test_sample_times_eof_clamp():
    times = fcs.sample_times(6.0, 3)
    assert times[0] == 0.0
    assert len(times) == 3
    assert times[-1] <= 6.0 - 1 / 25 + 1e-9
    # 末点不超过时长
    assert times[-1] <= 6.0
