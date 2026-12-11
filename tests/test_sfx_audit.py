#!/usr/bin/env python3
"""Regression tests for sfx_audit classification and draft-mode screening.

分类口径（M-08）：以材质 type / track 名判定，不按名称关键词子串；
材质缺失段单列 warning，且仍保留进重叠/相邻检查。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sfx_audit.py"
SPEC = importlib.util.spec_from_file_location("sfx_audit", SCRIPT)
if SPEC is None or SPEC.loader is None:  # pragma: no cover - environment failure
    raise RuntimeError(f"cannot load {SCRIPT}")
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


def _write_draft(tmp: Path, doc: dict) -> None:
    (tmp / "draft_content.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8"
    )


class ClassifyTests(unittest.TestCase):
    def test_bgm_name_with_sound_keywords_not_misjudged(self) -> None:
        # 旧关键词口径下「星光/叮咚/叮」会把 BGM 误判成 sfx；type=music 必须判为 music。
        for name in ("星光闪烁BGM.mp3", "叮咚叮咚 背景音乐", "叮一下的旋律.wav"):
            material = {"id": "m", "type": "music", "name": name}
            self.assertEqual(AUDIT._classify_audio(material, ""), "music", name)

    def test_neutral_named_sfx_detected_by_type(self) -> None:
        for mat_type in ("sound", "extract_sound", "sound_effect", "audio_effect"):
            material = {"id": "m", "type": mat_type, "name": "素材A1"}
            self.assertEqual(AUDIT._classify_audio(material, ""), "sfx", mat_type)

    def test_voice_and_track_fallback(self) -> None:
        self.assertEqual(
            AUDIT._classify_audio({"id": "m", "type": "voice", "name": "旁白"}, ""), "voice"
        )
        # type 缺失时按 track 名兜底：bgm 轨判 music。
        self.assertEqual(
            AUDIT._classify_audio({"id": "m", "type": "", "name": "x"}, "BGM"), "music"
        )

    def test_missing_material_is_missing(self) -> None:
        self.assertEqual(AUDIT._classify_audio(None, ""), "missing")


class DraftAuditTests(unittest.TestCase):
    def _doc(self) -> dict:
        return {
            "materials": {"audios": [
                {"id": "m1", "type": "music", "name": "星光叮咚BGM.mp3"},
                {"id": "m2", "type": "sound", "name": "素材A1"},
            ]},
            "tracks": [
                {"type": "audio", "name": "bgm", "segments": [
                    {"material_id": "m1", "volume": 0.4,
                     "target_timerange": {"start": 0, "duration": 2_000_000}},
                ]},
                {"type": "audio", "name": "sfx", "segments": [
                    {"material_id": "m2", "volume": 0.5,
                     "target_timerange": {"start": 0, "duration": 1_000_000}},
                    {"material_id": "MISSING-1",
                     "target_timerange": {"start": 500_000, "duration": 1_000_000}},
                    {"material_id": "MISSING-2",
                     "target_timerange": {"start": 600_000, "duration": 1_000_000}},
                ]},
            ],
        }

    def test_missing_material_warning_and_retained_in_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_draft(tmp_path, self._doc())
            errors, warnings, stats = AUDIT.audit_draft(str(tmp_path))

        self.assertEqual(stats["music_segments"], 1)
        self.assertEqual(stats["sfx_segments"], 1)
        self.assertEqual(stats["missing_segments"], 2)
        # 缺失材质段单列 warning（两条以上）。
        self.assertGreaterEqual(
            sum("材质缺失" in w for w in warnings), 2
        )
        # 缺失段仍保留进重叠检查：簇内 m2 + 2 条缺失共 3 条，默认上限 1 → 双响 1 组。
        self.assertEqual(stats["double_screens"], 1)
        self.assertTrue(any("同屏双响" in e for e in errors))

    def test_missing_segment_volume_is_warning_not_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            doc = self._doc()
            _write_draft(tmp_path, doc)
            errors, warnings, stats = AUDIT.audit_draft(str(tmp_path))

        self.assertEqual(stats["missing_volume"], 0)
        self.assertTrue(any("缺失" in w for w in warnings))
        self.assertFalse(any("sound 段缺少 volume" in e for e in errors))

    def test_max_per_screen_threshold_wired_in(self) -> None:
        doc = {
            "materials": {"audios": [
                {"id": "a", "type": "sound", "name": "翻书"},
                {"id": "b", "type": "sound", "name": "翻页"},
            ]},
            "tracks": [{"type": "audio", "name": "sfx", "segments": [
                {"material_id": "a", "volume": 0.5,
                 "target_timerange": {"start": 0, "duration": 1_000_000}},
                {"material_id": "b", "volume": 0.5,
                 "target_timerange": {"start": 500_000, "duration": 1_000_000}},
            ]}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_draft(tmp_path, doc)
            _, _, default_stats = AUDIT.audit_draft(str(tmp_path))
            _, _, loose_stats = AUDIT.audit_draft(str(tmp_path), max_per_screen=2)
        self.assertEqual(default_stats["double_screens"], 1)
        self.assertEqual(loose_stats["double_screens"], 0)

    def test_draft_fixture_reports_duplicate_id_over_volume_aba_and_double_screen(self) -> None:
        # 迁入原 scratch verify_4_1.py 的审计 fixture：撞 id / 超音量 / A-B-A / 同屏双响。
        fixture = {
            "materials": {"audios": [
                {"id": "m1", "name": "啾", "type": "sound"},
                {"id": "m1", "name": "啾-撞id", "type": "sound"},  # 撞 id
                {"id": "m2", "name": "翻书声", "type": "sound"},
                {"id": "m3", "name": "叮", "type": "sound"},
            ]},
            "tracks": [{
                "id": "t-audio", "type": "audio", "name": "SFX", "segments": [
                    {"id": "s1", "material_id": "m1",
                     "target_timerange": {"start": 1_000_000, "duration": 400_000}},
                    {"id": "s2", "material_id": "m2", "volume": 2.2,
                     "target_timerange": {"start": 1_500_000, "duration": 300_000}},
                    {"id": "s3", "material_id": "m1",
                     "target_timerange": {"start": 1_900_000, "duration": 400_000}},
                    {"id": "s4", "material_id": "m3",
                     "target_timerange": {"start": 2_000_000, "duration": 300_000}},
                ],
            }],
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_draft(tmp_path, fixture)
            errors, _, stats = AUDIT.audit_draft(str(tmp_path))

        self.assertEqual(stats["missing_volume"], 3)  # s1, s3, s4
        self.assertEqual(stats["over_volume"], 1)
        self.assertEqual(stats["duplicate_material_ids"], 1)
        self.assertEqual(stats["double_screens"], 1)
        self.assertGreaterEqual(stats["adjacent_same"], 1)  # A-B-A 回环
        self.assertTrue(any("撞 id" in e or "重复" in e for e in errors))

    def test_clean_draft_fixture_passes(self) -> None:
        clean = {
            "materials": {"audios": [
                {"id": "m1", "name": "啾", "type": "sound"},
                {"id": "m2", "name": "叮", "type": "sound"},
            ]},
            "tracks": [{"id": "t", "type": "audio", "name": "SFX", "segments": [
                {"id": "c1", "material_id": "m1", "volume": 0.3,
                 "target_timerange": {"start": 1_000_000, "duration": 400_000}},
                {"id": "c2", "material_id": "m2", "volume": 0.3,
                 "target_timerange": {"start": 2_000_000, "duration": 400_000}},
            ]}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _write_draft(tmp_path, clean)
            errors, _, stats = AUDIT.audit_draft(str(tmp_path))
        self.assertFalse(errors, errors)
        self.assertEqual(stats["missing_volume"], 0)
        self.assertEqual(stats["over_volume"], 0)
        self.assertEqual(stats["double_screens"], 0)


if __name__ == "__main__":
    unittest.main()
