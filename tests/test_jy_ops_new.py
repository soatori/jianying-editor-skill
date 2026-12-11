# -*- coding: utf-8 -*-
"""Unit tests for unified jianying-editor-skill additions:
- attach_transition
- apply_keep_blocks
- set_text_material_text
- JianyingProject.check_write_guard
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import jianying_project as jp  # noqa: E402
import jy_ops  # noqa: E402


def test_attach_transition_adds_material_and_ref():
    value = {"materials": {}, "tracks": []}
    seg = {"id": "SEG-1", "extra_material_refs": []}
    tid = jy_ops.attach_transition(
        value, seg, effect_id="6724845717472416269", name="叠化", duration_us=466_666, is_overlap=True
    )
    assert tid in seg["extra_material_refs"]
    transitions = value["materials"]["transitions"]
    assert len(transitions) == 1
    assert transitions[0]["id"] == tid
    assert transitions[0]["type"] == "transition"
    assert transitions[0]["effect_id"] == "6724845717472416269"
    assert transitions[0]["duration"] == 466_666
    assert transitions[0]["is_overlap"] is True


def test_apply_keep_blocks_slices_preserves_speed_and_updates_duration():
    value = {
        "id": "TL-1",
        "duration": 10_000_000,
        "materials": {
            "videos": [{"id": "V1", "type": "video"}],
            "audios": [{"id": "A1", "type": "music"}],
        },
        "tracks": [
            {
                "id": "VT1",
                "type": "video",
                "segments": [
                    {
                        "id": "S1",
                        "material_id": "V1",
                        "speed": 2.0,
                        "target_timerange": {"start": 0, "duration": 4_000_000},
                        "source_timerange": {"start": 1_000_000, "duration": 8_000_000},
                        "extra_material_refs": [],
                    },
                    {
                        "id": "S2",
                        "material_id": "V1",
                        "speed": 1.0,
                        "target_timerange": {"start": 4_000_000, "duration": 6_000_000},
                        "source_timerange": {"start": 10_000_000, "duration": 6_000_000},
                        "extra_material_refs": [],
                    },
                ],
            },
            {
                "id": "AT1",
                "type": "audio",
                "segments": [
                    {
                        "id": "AS1",
                        "material_id": "A1",
                        "speed": 1.0,
                        "target_timerange": {"start": 0, "duration": 10_000_000},
                        "source_timerange": {"start": 0, "duration": 10_000_000},
                        "extra_material_refs": [],
                    }
                ],
            },
        ],
    }

    # Keep [1s..3s] (from S1) and [5s..8s] (from S2)
    out = jy_ops.apply_keep_blocks(value, [(1_000_000, 3_000_000), (5_000_000, 8_000_000)])
    assert out["duration"] == 5_000_000
    vsegs = out["tracks"][0]["segments"]
    assert len(vsegs) == 2
    # S1 slice: target [0, 2s], source start = 1s + (1s * 2.0) = 3s, source dur = 2s * 2.0 = 4s
    assert vsegs[0]["target_timerange"] == {"start": 0, "duration": 2_000_000}
    assert vsegs[0]["source_timerange"] == {"start": 3_000_000, "duration": 4_000_000}
    assert vsegs[0]["id"] != "S1"
    # S2 slice: target [2s, 3s], source start = 10s + 1s = 11s, source dur = 3s
    assert vsegs[1]["target_timerange"] == {"start": 2_000_000, "duration": 3_000_000}
    assert vsegs[1]["source_timerange"] == {"start": 11_000_000, "duration": 3_000_000}
    # Linked full-span audio track is also sliced cleanly
    asegs = out["tracks"][1]["segments"]
    assert len(asegs) == 2
    assert asegs[0]["target_timerange"] == {"start": 0, "duration": 2_000_000}
    assert asegs[1]["target_timerange"] == {"start": 2_000_000, "duration": 3_000_000}
    # Original dict untouched
    assert value["duration"] == 10_000_000
    assert jp.validate_content(out, expected_id="TL-1")["ok"]


def test_apply_keep_blocks_rejects_invalid_blocks():
    value = {
        "duration": 2_000_000,
        "tracks": [{"type": "video", "segments": [{"target_timerange": {"start": 0, "duration": 2_000_000}}]}],
    }
    with pytest.raises(ValueError):
        jy_ops.apply_keep_blocks(value, [])
    with pytest.raises(ValueError):
        jy_ops.apply_keep_blocks(value, [(1_000_000, 1_500_000), (1_200_000, 1_800_000)])
    with pytest.raises(ValueError):
        jy_ops.apply_keep_blocks(value, [(1_000_000, 1_000_000)])


def test_set_text_material_text_syncs_both_json_and_top_level():
    inner = {"text": "旧", "styles": [{"range": [0, 1]}]}
    mat = {
        "id": "T1",
        "text": "旧",
        "content": json.dumps(inner, ensure_ascii=False),
        "styles": [{"range": {"start": 0, "end": 1}}],
    }
    new_text = "第一行\n第二行字数多"
    jy_ops.set_text_material_text(mat, new_text)
    parsed = json.loads(mat["content"])
    assert parsed["text"] == new_text
    assert parsed["styles"][0]["range"] == [0, len(new_text)]
    assert mat["text"] == new_text
    assert mat["styles"][0]["range"] == {"start": 0, "end": len(new_text)}


def test_check_write_guard_blocks_locked_and_warns_running(tmp_path, monkeypatch):
    (tmp_path / "draft_content.json").write_text("{}", encoding="utf-8")
    proj = jp.JianyingProject(tmp_path)

    # Running without .locked -> warns, does not block
    monkeypatch.setattr(proj, "_list_jianying_pids", lambda: ["12345"])
    guard = proj.check_write_guard()
    assert guard["locked"] is False
    assert guard["running"] is True
    assert guard["pids"] == ["12345"]
    assert guard["note"]

    # .locked present -> blocks
    (tmp_path / ".locked").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"\.locked"):
        proj.check_write_guard(allow_running=True)


def _seed_two_timeline_draft(tmp_path: Path) -> tuple[Path, str, str, jp.JianyingProject, dict]:
    t1 = "11111111-1111-1111-1111-111111111111"
    t2 = "22222222-2222-2222-2222-222222222222"
    root = tmp_path / "draft"
    (root / "Timelines" / t1).mkdir(parents=True)
    (root / "Timelines" / t2).mkdir(parents=True)
    (root / "Timelines" / "project.json").write_text(
        json.dumps({"main_timeline_id": t1, "timelines": [{"id": t1}, {"id": t2}]}),
        encoding="utf-8",
    )

    def _content(tid: str, tag: str) -> dict:
        inner = {"text": tag, "styles": [{"range": [0, len(tag)]}]}
        return {
            "id": tid,
            "duration": 1_000_000,
            "materials": {"texts": [{"id": f"m_{tid}", "content": json.dumps(inner, ensure_ascii=False)}], "videos": [], "audios": []},
            "tracks": [],
        }

    orig = {
        "t1_primary": root / "Timelines" / t1 / "draft_content.json",
        "t1_bak": root / "Timelines" / t1 / "draft_content.json.bak",
        "mirror": root / "draft_content.json",
        "t2_primary": root / "Timelines" / t2 / "draft_content.json",
    }
    b1 = json.dumps(_content(t1, "原始主线"), ensure_ascii=False).encode("utf-8")
    b2 = json.dumps(_content(t2, "原始副线"), ensure_ascii=False).encode("utf-8")
    orig["t1_primary"].write_bytes(b1)
    orig["t1_bak"].write_bytes(b1)
    orig["mirror"].write_bytes(b1)
    orig["t2_primary"].write_bytes(b2)
    return root, t1, t2, jp.JianyingProject(str(root)), {"paths": orig, "b1": b1, "b2": b2, "content_fn": _content}


def test_write_with_snapshot_rolls_back_committed_timelines_on_failure(tmp_path, monkeypatch):
    root, t1, t2, proj, info = _seed_two_timeline_draft(tmp_path)
    monkeypatch.setattr(jy_ops, "assert_jianying_closed", lambda allow_running=False: None)

    orig_write = proj._write_content

    def failing_write(tid: str, value: dict, allow_running: bool = False):
        if tid == t2:
            raise OSError("injected second timeline failure")
        return orig_write(tid, value, allow_running=True)

    monkeypatch.setattr(proj, "_write_content", failing_write)
    new_v1 = info["content_fn"](t1, "已修改主线")
    new_v2 = info["content_fn"](t2, "已修改副线")

    with pytest.raises(RuntimeError, match="已自动从快照回滚"):
        jy_ops.write_with_snapshot(proj, root, [(t1, new_v1), (t2, new_v2)], allow_running=True)

    # First timeline and root mirror must be completely restored to pre-write bytes
    assert info["paths"]["t1_primary"].read_bytes() == info["b1"]
    assert info["paths"]["t1_bak"].read_bytes() == info["b1"]
    assert info["paths"]["mirror"].read_bytes() == info["b1"]
    assert info["paths"]["t2_primary"].read_bytes() == info["b2"]


def test_write_with_snapshot_reports_snapshot_and_affected_timelines_when_rollback_fails(tmp_path, monkeypatch):
    root, t1, t2, proj, info = _seed_two_timeline_draft(tmp_path)
    monkeypatch.setattr(jy_ops, "assert_jianying_closed", lambda allow_running=False: None)

    orig_write = proj._write_content

    def failing_write(tid: str, value: dict, allow_running: bool = False):
        if tid == t2:
            raise OSError("injected second timeline failure")
        return orig_write(tid, value, allow_running=True)

    monkeypatch.setattr(proj, "_write_content", failing_write)
    monkeypatch.setattr(
        jy_ops,
        "_rollback_from_snapshot",
        lambda draft_root, bak, rel_paths: ([], [(rel_paths[0], "PermissionError: locked")]),
    )

    with pytest.raises(RuntimeError) as exc_info:
        jy_ops.write_with_snapshot(
            proj,
            root,
            [(t1, info["content_fn"](t1, "主线改")), (t2, info["content_fn"](t2, "副线改"))],
            allow_running=True,
        )

    msg = str(exc_info.value)
    assert "_bak_" in msg
    assert t1 in msg
    assert t2 in msg
    assert "robocopy /MIR" in msg
