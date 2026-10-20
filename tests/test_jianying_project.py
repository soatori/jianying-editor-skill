import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import jianying_project as project_runtime
from jianying_project import (
    JianyingProject,
    assemble_keep_blocks,
    ensure_local_material_ids,
    validate_content,
)

try:  # encryption backend needs Windows + an installed compatible Jianying build
    from jy_draft_crypto import JyDraftCrypto
    _CRYPTO = JyDraftCrypto()
except Exception:  # pragma: no cover - environment dependent
    _CRYPTO = None


def content(timeline_id="T1"):
    return {
        "id": timeline_id,
        "duration": 10_000_000,
        "materials": {"videos": [{"id": "M1"}]},
        "tracks": [{
            "id": "V1", "type": "video", "segments": [{
                "id": "S1", "material_id": "M1",
                "target_timerange": {"duration": 10_000_000},
                "source_timerange": {"start": 20_000_000, "duration": 10_000_000},
            }]
        }],
    }


class RuntimeTests(unittest.TestCase):
    def test_running_jianying_is_an_advisory_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            project = JianyingProject(Path(directory))
            tasklist = type("TasklistResult", (), {"stdout": "JianYingPro.exe\n", "stderr": ""})()
            with patch.object(project_runtime.os, "name", "nt"), \
                    patch.object(project_runtime.subprocess, "run", return_value=tasklist):
                warning = project._assert_editor_closed()
            self.assertIsNotNone(warning)
            self.assertIn("recommended", warning)
            self.assertIn("jianyingpro.exe", warning.lower())

    def test_probe_plaintext_multi_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Timelines" / "T1").mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "main_timeline_id": "T1", "timelines": [{"id": "T1", "name": "one"}]
            }), encoding="utf-8")
            (root / "timeline_layout.json").write_text(json.dumps({"activeTimeline": "T1"}), encoding="utf-8")
            raw = json.dumps(content()).encode()
            (root / "draft_content.json").write_bytes(raw)
            (root / "Timelines" / "T1" / "draft_content.json").write_bytes(raw)
            project = JianyingProject(root)
            result = project.probe()
            self.assertEqual(result["layout"], "hybrid")
            self.assertEqual(result["active_timeline_id"], "T1")
            self.assertEqual(result["timelines"][0]["encoding"], "plaintext")

    def test_root_main_is_not_assumed_to_be_active_replica(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for timeline_id in ("T1", "T2"):
                (root / "Timelines" / timeline_id).mkdir(parents=True)
                (root / "Timelines" / timeline_id / "draft_content.json").write_text(
                    json.dumps(content(timeline_id)), encoding="utf-8"
                )
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "main_timeline_id": "T1",
                "timelines": [{"id": "T1", "name": "main"}, {"id": "T2", "name": "active"}],
            }), encoding="utf-8")
            (root / "timeline_layout.json").write_text(json.dumps({"activeTimeline": "T2"}), encoding="utf-8")
            (root / "draft_content.json").write_text(json.dumps(content("T1")), encoding="utf-8")
            project = JianyingProject(root)
            self.assertEqual(project.active_timeline_id(), "T2")
            self.assertNotIn(root / "draft_content.json", project.replica_paths("T2"))

    def test_apply_plan_writes_and_reads_back_plaintext_replicas(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Timelines" / "T1").mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "main_timeline_id": "T1", "timelines": [{"id": "T1", "name": "one"}]
            }), encoding="utf-8")
            (root / "timeline_layout.json").write_text(json.dumps({"activeTimeline": "T1"}), encoding="utf-8")
            raw = json.dumps(content()).encode()
            (root / "draft_content.json").write_bytes(raw)
            (root / "Timelines" / "T1" / "draft_content.json").write_bytes(raw)
            project = JianyingProject(root)
            with patch.object(project, "_editor_close_warning", return_value="close recommended"):
                result = project.apply_plan("T1", {
                    "version": 1, "ripple": "all",
                    "keep_blocks": [{"start_us": 0, "end_us": 5_000_000}],
                })
            self.assertTrue(result["ok"])
            self.assertEqual(result["warnings"], ["close recommended"])
            self.assertEqual(project.decode(root / "draft_content.json").value["duration"], 5_000_000)
            self.assertTrue(Path(result["backup"]).is_dir())

    def test_keep_blocks_split_and_reorder(self):
        value = assemble_keep_blocks(content(), [(5_000_000, 10_000_000), (0, 2_000_000)], "all", [])
        segments = value["tracks"][0]["segments"]
        self.assertEqual(value["duration"], 7_000_000)
        self.assertEqual(segments[0]["source_timerange"]["start"], 25_000_000)
        self.assertEqual(segments[1]["target_timerange"]["start"], 5_000_000)
        self.assertTrue(validate_content(value, "T1")["ok"])

    def test_replica_manifest_reports_observed_roles_without_fixed_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            timeline = root / "Timelines" / "T1"
            timeline.mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "timelines": [{"id": "T1", "name": "one"}],
            }), encoding="utf-8")
            raw = json.dumps(content()).encode()
            for name in ("draft_content.json", ".bak", "template-2.tmp"):
                (timeline / name).write_bytes(raw)
            project = JianyingProject(root)
            manifest = project.replica_manifest("T1", include_root_mirror=False)
            self.assertEqual(manifest["count"], 3)
            self.assertEqual(
                {item["role"] for item in manifest["replicas"]},
                {"primary", "writable-backup", "writable-template"},
            )
            self.assertEqual(manifest["errors"], [])

    def test_locate_uses_tolerance_for_rounded_subtitle_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            timeline = root / "Timelines" / "T1"
            timeline.mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "timelines": [{"id": "T1", "name": "one"}],
            }), encoding="utf-8")
            value = content()
            value["materials"] = {"texts": [{"id": "TXT1", "content": "重点句"}]}
            value["tracks"] = [{
                "id": "TEXT1", "type": "text", "segments": [{
                    "id": "SUB1", "material_id": "TXT1",
                    "target_timerange": {"start": 766_667, "duration": 1_000_000},
                }],
            }]
            raw = json.dumps(value).encode()
            (timeline / "draft_content.json").write_bytes(raw)
            project = JianyingProject(root)
            result = project.locate(
                "T1", track_type="text", start_us=767_000, text="重点句"
            )
            self.assertEqual(result["match_count"], 1)
            self.assertEqual(result["matches"][0]["segment_id"], "SUB1")
            self.assertEqual(result["matches"][0]["start_delta_us"], -333)

    def test_resolve_locator_requires_one_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            timeline = root / "Timelines" / "T1"
            timeline.mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "timelines": [{"id": "T1", "name": "one"}],
            }), encoding="utf-8")
            value = content()
            value["tracks"] = [{
                "id": "TEXT1", "type": "text", "segments": [{
                    "id": "SUB1", "target_timerange": {"start": 766_667, "duration": 1_000_000},
                }],
            }]
            (timeline / "draft_content.json").write_text(json.dumps(value), encoding="utf-8")
            project = JianyingProject(root)
            match = project.resolve_locator("T1", {
                "track_id": "TEXT1", "segment_id": "SUB1", "start_us": 767_000,
            })
            self.assertEqual(match["segment_id"], "SUB1")

    def test_apply_plan_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Timelines" / "T1").mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "main_timeline_id": "T1", "timelines": [{"id": "T1", "name": "one"}]
            }), encoding="utf-8")
            raw = json.dumps(content()).encode()
            path = root / "Timelines" / "T1" / "draft_content.json"
            path.write_bytes(raw)
            project = JianyingProject(root)
            result = project.apply_plan("T1", {
                "version": 1, "ripple": "all",
                "keep_blocks": [{"start_us": 0, "end_us": 5_000_000}],
            }, dry_run=True)
            self.assertTrue(result["dry_run"])
            self.assertEqual(path.read_bytes(), raw)

    def test_validation_compares_semantic_timeranges_not_raw_zero_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            timeline = root / "Timelines" / "T1"
            timeline.mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "timelines": [{"id": "T1", "name": "one"}],
            }), encoding="utf-8")
            primary = content()
            replica = content()
            replica["tracks"][0]["segments"][0]["target_timerange"]["start"] = 0
            (timeline / "draft_content.json").write_text(json.dumps(primary), encoding="utf-8")
            (timeline / ".bak").write_text(json.dumps(replica), encoding="utf-8")
            result = JianyingProject(root).validate("T1")
            self.assertTrue(result["ok"], result)


class MediaStageTests(unittest.TestCase):
    def test_stage_copies_external_file_into_draft(self):
        from media_stage import is_inside_draft, stage_local_asset

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = root / "draft"
            draft.mkdir()
            external = root / "clip.mp4"
            external.write_bytes(b"fake-video")
            staged = stage_local_asset(draft, external)
            self.assertTrue(staged.is_file())
            self.assertTrue(is_inside_draft(draft, staged))
            self.assertEqual(staged.read_bytes(), b"fake-video")
            self.assertEqual(staged.parent.name, "materials")

    def test_stage_skips_when_already_inside_draft(self):
        from media_stage import stage_local_asset

        with tempfile.TemporaryDirectory() as directory:
            draft = Path(directory)
            media = draft / "materials" / "a.mp4"
            media.parent.mkdir()
            media.write_bytes(b"inside")
            staged = stage_local_asset(draft, media)
            self.assertEqual(staged, media.resolve())

    def test_stage_missing_source_raises(self):
        from media_stage import stage_local_asset

        with tempfile.TemporaryDirectory() as directory:
            draft = Path(directory)
            with self.assertRaises(FileNotFoundError):
                stage_local_asset(draft, draft / "nope.mp4")

    def test_stage_rejects_escaping_subdir(self):
        from media_stage import MediaStageError, stage_local_asset

        with tempfile.TemporaryDirectory() as directory:
            draft = Path(directory) / "draft"
            draft.mkdir()
            external = Path(directory) / "x.mp4"
            external.write_bytes(b"x")
            with self.assertRaises(MediaStageError):
                stage_local_asset(draft, external, subdir="../escape")

    def test_prepare_media_without_normalize_stages_source(self):
        from media_stage import prepare_media_for_draft

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = root / "draft"
            draft.mkdir()
            external = root / "b.wav"
            external.write_bytes(b"RIFF")
            report = prepare_media_for_draft(draft, external, normalize=False)
            self.assertTrue(report["ok"] if "ok" in report else report["inside_draft"])
            self.assertTrue(Path(report["staged_path"]).is_file())
            self.assertFalse(report["normalized"])
            self.assertEqual(report["note"], "normalize_disabled")

    def test_cli_stage_media_entry(self):
        from jianying_project import main

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            draft = root / "draft"
            draft.mkdir()
            external = root / "c.bin"
            external.write_bytes(b"data")
            code = main([
                "stage-media", str(draft), "--media", str(external), "--no-normalize",
            ])
            self.assertEqual(code, 0)
            self.assertTrue(any((draft / "materials").iterdir()))


def content_with_media(timeline_id="T1"):
    return {
        "id": timeline_id,
        "duration": 10_000_000,
        "materials": {
            "videos": [
                {"id": "M1", "path": "materials\\raw_a.mp4"},
                {"id": "M2", "path": "materials/raw_b.mp4", "local_material_id": "keepme"},
            ],
            "audios": [{"id": "A1", "path": "materials/voice_001.wav"}],
            "texts": [{"id": "TXT1", "content": "x"}],
        },
        "tracks": [{
            "id": "V1", "type": "video", "segments": [{
                "id": "S1", "material_id": "M1",
                "target_timerange": {"start": 0, "duration": 10_000_000},
                "source_timerange": {"start": 0, "duration": 10_000_000},
            }]
        }],
    }


class AnalysisSnapshotTests(unittest.TestCase):
    @staticmethod
    def _timeline(timeline_id: str, subtitle: str = "当前字幕") -> dict:
        value = content_with_media(timeline_id)
        value["materials"]["texts"][0].update({
            "content": json.dumps({"text": subtitle, "styles": []}, ensure_ascii=False),
            "font_size": 10.0,
        })
        value["tracks"] = [
            {"id": "TEXT1", "name": "Subtitle", "type": "text", "segments": [{
                "id": "SUB1", "material_id": "TXT1",
                "target_timerange": {"duration": 1_500_000},
            }]},
            {"id": "VIDEO1", "name": "Picture", "type": "video", "segments": [{
                "id": "VID1", "material_id": "M1",
                "target_timerange": {"start": 1_500_000, "duration": 2_000_000},
            }]},
            {"id": "AUDIO1", "name": "Audio", "type": "audio", "segments": [{
                "id": "AUD1", "material_id": "A1",
                "target_timerange": {"start": 0, "duration": 3_500_000},
            }]},
        ]
        return value

    @classmethod
    def _hybrid_draft(cls, root: Path, active: str = "T1", root_timeline: str = "T1") -> dict[str, Path]:
        timelines = root / "Timelines"
        paths: dict[str, Path] = {}
        entries = []
        for timeline_id in ("T1", "T2"):
            timeline_dir = timelines / timeline_id
            timeline_dir.mkdir(parents=True)
            value = cls._timeline(timeline_id, f"字幕-{timeline_id}")
            path = timeline_dir / "draft_content.json"
            path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
            paths[timeline_id] = path
            entries.append({"id": timeline_id, "name": f"Timeline {timeline_id}"})
        (timelines / "project.json").write_text(json.dumps({
            "main_timeline_id": "T1", "timelines": entries,
        }), encoding="utf-8")
        (root / "timeline_layout.json").write_text(json.dumps({"activeTimeline": active}), encoding="utf-8")
        (root / "draft_content.json").write_bytes(paths[root_timeline].read_bytes())
        return paths

    @staticmethod
    def _run_cli(draft: Path, output: Path, timeline: str = "active") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = project_runtime.main([
                    "inspect", str(draft), "--timeline", timeline,
                    "--analysis-out", str(output),
                ])
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_inspect_analysis_out_writes_versioned_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            paths = self._hybrid_draft(root)
            output = Path(directory) / "analysis.json"

            code, stdout, stderr = self._run_cli(root, output, "T1")

            self.assertEqual(code, 0, stderr)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["schema_version"], "jianying_timeline_observation@1")
            self.assertEqual(snapshot["source"]["timeline_id"], "T1")
            self.assertEqual(snapshot["source"]["duration_us"], 10_000_000)
            self.assertEqual(snapshot["source"]["primary_sha256"], "sha256:" + hashlib.sha256(paths["T1"].read_bytes()).hexdigest())
            self.assertEqual([track["id"] for track in snapshot["tracks"]], ["TEXT1", "VIDEO1", "AUDIO1"])
            self.assertEqual(snapshot["segments"][0]["target_start_us"], 0)
            self.assertEqual(snapshot["segments"][0]["text"], "字幕-T1")
            self.assertEqual(snapshot["subtitle_units"][0]["text"], "字幕-T1")
            self.assertTrue(any(item["id"] == "M1" and item["bucket"] == "videos" for item in snapshot["materials"]))
            summary = json.loads(stdout)
            self.assertEqual(summary["timeline_id"], "T1")
            self.assertEqual(summary["analysis_out"], str(output))

    def test_inspect_analysis_out_decodes_selected_timeline_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            paths = self._hybrid_draft(root)
            output = Path(directory) / "analysis.json"
            project = JianyingProject(root)
            decode = project.decode
            decoded_paths: list[Path] = []

            def count_decode(path):
                decoded_paths.append(Path(path).resolve())
                return decode(path)

            with patch.object(project_runtime, "JianyingProject", return_value=project), \
                    patch.object(project, "decode", side_effect=count_decode):
                code, _, stderr = self._run_cli(root, output, "T2")

            self.assertEqual(code, 0, stderr)
            self.assertEqual(decoded_paths, [paths["T2"].resolve()])

    def test_inspect_analysis_out_preserves_selector_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            self._hybrid_draft(root, active="T2", root_timeline="T1")
            output = Path(directory) / "analysis.json"

            code, _, stderr = self._run_cli(root, output, "active")

            self.assertEqual(code, 0, stderr)
            self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["source"]["timeline_id"], "T2")

    def test_inspect_analysis_out_supports_plain_drafts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            (root / "draft_content.json").write_text(
                json.dumps(self._timeline("PLAIN"), ensure_ascii=False), encoding="utf-8"
            )
            output = Path(directory) / "analysis.json"

            code, _, stderr = self._run_cli(root, output, "active")

            self.assertEqual(code, 0, stderr)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["source"]["timeline_id"], "PLAIN")

    def test_inspect_analysis_out_marks_missing_evidence_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            (root / "draft_content.json").write_text(json.dumps({"id": "EMPTY", "duration": 0}), encoding="utf-8")
            output = Path(directory) / "analysis.json"

            code, _, stderr = self._run_cli(root, output, "active")

            self.assertEqual(code, 0, stderr)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["evidence_status"]["motion_events"], "unavailable")
            self.assertEqual(snapshot["evidence_status"]["word_timing"], "unavailable")
            self.assertEqual(snapshot["evidence_status"]["audio_events"], "unavailable")

    def test_inspect_analysis_out_distinguishes_observed_empty_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            (root / "draft_content.json").write_text(json.dumps({
                "id": "EMPTY", "duration": 0, "tracks": [], "materials": {},
            }), encoding="utf-8")
            output = Path(directory) / "analysis.json"

            code, _, stderr = self._run_cli(root, output, "active")

            self.assertEqual(code, 0, stderr)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["evidence_status"]["audio_events"], "observed_empty")

    def test_inspect_analysis_out_includes_video_material_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            value = self._timeline("VIDEO_AUDIO")
            value["materials"]["videos"][0]["has_audio"] = True
            value["tracks"] = [{"id": "VIDEO1", "type": "video", "segments": [{
                "id": "VID1", "material_id": "M1", "volume": 1.0,
                "target_timerange": {"duration": 2_000_000},
            }]}]
            (root / "draft_content.json").write_text(json.dumps(value), encoding="utf-8")
            output = Path(directory) / "analysis.json"

            code, _, stderr = self._run_cli(root, output, "VIDEO_AUDIO")

            self.assertEqual(code, 0, stderr)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["evidence_status"]["audio_events"], "available")
            self.assertEqual(snapshot["audio_events"][0]["material_id"], "M1")
            self.assertEqual(snapshot["audio_events"][0]["source_type"], "video_material")

    def test_inspect_analysis_out_marks_unknown_video_audio_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            value = self._timeline("VIDEO_AUDIO_UNKNOWN")
            value["tracks"] = [{"id": "VIDEO1", "type": "video", "segments": [{
                "id": "VID1", "material_id": "M1",
                "target_timerange": {"duration": 2_000_000},
            }]}]
            (root / "draft_content.json").write_text(json.dumps(value), encoding="utf-8")
            output = Path(directory) / "analysis.json"

            code, _, stderr = self._run_cli(root, output, "VIDEO_AUDIO_UNKNOWN")

            self.assertEqual(code, 0, stderr)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["evidence_status"]["audio_events"], "unavailable")

    def test_inspect_analysis_out_marks_malformed_audio_track_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            value = self._timeline("MALFORMED_AUDIO")
            value["tracks"] = [{"id": "AUDIO1", "type": "audio"}]
            (root / "draft_content.json").write_text(json.dumps(value), encoding="utf-8")
            output = Path(directory) / "analysis.json"

            code, _, stderr = self._run_cli(root, output, "MALFORMED_AUDIO")

            self.assertEqual(code, 0, stderr)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["evidence_status"]["audio_events"], "unavailable")

    def test_inspect_analysis_out_preserves_source_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            paths = self._hybrid_draft(root)
            before = {path: path.read_bytes() for path in [*paths.values(), root / "draft_content.json"]}

            code, _, stderr = self._run_cli(root, Path(directory) / "analysis.json", "T1")

            self.assertEqual(code, 0, stderr)
            self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_inspect_analysis_out_rejects_output_inside_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            paths = self._hybrid_draft(root)
            before = {path: path.read_bytes() for path in [*paths.values(), root / "draft_content.json"]}
            output = root / "analysis.json"

            code, stdout, _ = self._run_cli(root, output, "T1")

            self.assertEqual(code, 1)
            self.assertIn("draft", json.loads(stdout)["error"].lower())
            self.assertFalse(output.exists())
            self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_inspect_analysis_out_does_not_leave_partial_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            self._hybrid_draft(root)
            missing_parent = Path(directory) / "missing" / "analysis.json"

            code, stdout, _ = self._run_cli(root, missing_parent, "T1")

            self.assertEqual(code, 1)
            self.assertFalse(missing_parent.exists())
            self.assertFalse(list(Path(directory).rglob("*.tmp")))
            self.assertIn("parent", json.loads(stdout)["error"].lower())

    def test_inspect_analysis_out_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "draft"
            root.mkdir()
            self._hybrid_draft(root)
            output = Path(directory) / "analysis.json"
            output.write_text("keep", encoding="utf-8")

            code, stdout, _ = self._run_cli(root, output, "T1")

            self.assertEqual(code, 1)
            self.assertIn("exists", json.loads(stdout)["error"].lower())
            self.assertEqual(output.read_text(encoding="utf-8"), "keep")


class PreflightWriteTests(unittest.TestCase):
    def _draft(self, directory: str) -> tuple[Path, dict[str, Path]]:
        root = Path(directory) / "draft"
        root.mkdir()
        return root, AnalysisSnapshotTests._hybrid_draft(root)

    @staticmethod
    def _run(project: JianyingProject, draft: Path, wait_seconds: int = 0, timeline: str = "T1") -> tuple[int, str]:
        output, error = io.StringIO(), io.StringIO()
        with patch.object(project_runtime, "JianyingProject", return_value=project), \
                redirect_stdout(output), redirect_stderr(error):
            try:
                code = project_runtime.main([
                    "preflight-write", str(draft), "--timeline", timeline,
                    "--wait-seconds", str(wait_seconds),
                ])
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, output.getvalue() + error.getvalue()

    def test_preflight_write_ready_when_editor_is_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root, paths = self._draft(directory)
            project = JianyingProject(root)
            decode = project.decode
            decoded: list[Path] = []

            def count_decode(path):
                decoded.append(Path(path).resolve())
                return decode(path)

            with patch.object(project, "_editor_process_state", side_effect=["closed", "closed"], create=True), \
                    patch.object(project, "decode", side_effect=count_decode):
                code, output = self._run(project, root)

            self.assertEqual(code, 0, output)
            report = json.loads(output)
            self.assertEqual(report["status"], "ready")
            self.assertEqual(report["timeline_id"], "T1")
            self.assertTrue(report["source_sha256"].startswith("sha256:"))
            self.assertEqual(decoded, [paths["T1"].resolve()])

    def test_preflight_write_waits_for_manual_editor_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _ = self._draft(directory)
            project = JianyingProject(root)
            running = project_runtime.subprocess.CompletedProcess(
                ["tasklist"], 0, "Image Name\nJianyingPro.exe\n", ""
            )
            closed = project_runtime.subprocess.CompletedProcess(
                ["tasklist"], 0, "Image Name\nNo tasks are running\n", ""
            )
            with patch.object(project_runtime.subprocess, "run", side_effect=[running, closed, closed]) as tasklist, \
                    patch.object(project_runtime.time, "sleep", return_value=None) as sleep:
                code, output = self._run(project, root, wait_seconds=1)

            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output)["status"], "ready")
            self.assertEqual(tasklist.call_count, 3)
            self.assertEqual([call.args[0] for call in tasklist.call_args_list], [["tasklist"]] * 3)
            sleep.assert_called_once()

    def test_preflight_write_refreshes_active_timeline_after_manual_close(self):
        with tempfile.TemporaryDirectory() as directory:
            root, paths = self._draft(directory)
            project = JianyingProject(root)
            decode = project.decode
            decoded: list[Path] = []

            def count_decode(path):
                decoded.append(Path(path).resolve())
                return decode(path)

            def switch_active_timeline(_seconds):
                (root / "timeline_layout.json").write_text(
                    json.dumps({"activeTimeline": "T2"}), encoding="utf-8"
                )

            with patch.object(project, "_editor_process_state", side_effect=["running", "closed", "closed"], create=True), \
                    patch.object(project_runtime.time, "sleep", side_effect=switch_active_timeline), \
                    patch.object(project, "decode", side_effect=count_decode):
                code, output = self._run(project, root, wait_seconds=1, timeline="active")

            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output)["timeline_id"], "T2")
            self.assertEqual(decoded, [paths["T2"].resolve()])

    def test_preflight_write_times_out_while_editor_is_running(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _ = self._draft(directory)
            project = JianyingProject(root)
            with patch.object(project, "_editor_process_state", return_value="running", create=True), \
                    patch.object(project, "decode") as decode:
                code, output = self._run(project, root, wait_seconds=0)

            self.assertEqual(code, 1)
            report = json.loads(output)
            self.assertEqual(report["status"], "blocked")
            self.assertIn("save and close", report["error"].lower())
            decode.assert_not_called()

    def test_preflight_write_blocks_when_process_state_is_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _ = self._draft(directory)
            project = JianyingProject(root)
            with patch.object(project, "_editor_process_state", return_value="unknown", create=True), \
                    patch.object(project, "decode") as decode:
                code, output = self._run(project, root, wait_seconds=1)

            self.assertEqual(code, 1)
            report = json.loads(output)
            self.assertEqual(report["status"], "blocked")
            self.assertIn("cannot determine", report["error"].lower())
            decode.assert_not_called()

    def test_preflight_write_blocks_if_editor_reopens_during_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _ = self._draft(directory)
            project = JianyingProject(root)
            with patch.object(project, "_editor_process_state", side_effect=["closed", "running"], create=True):
                code, output = self._run(project, root)

            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output)["status"], "blocked")

    def test_preflight_write_blocks_when_tasklist_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _ = self._draft(directory)
            project = JianyingProject(root)
            failed = project_runtime.subprocess.CompletedProcess(["tasklist"], 1, "", "denied")
            with patch.object(project_runtime.subprocess, "run", return_value=failed) as run, \
                    patch.object(project, "decode") as decode:
                code, output = self._run(project, root)

            self.assertEqual(code, 1)
            self.assertIn("cannot determine", json.loads(output)["error"].lower())
            self.assertEqual(run.call_args.args[0], ["tasklist"])
            decode.assert_not_called()


class LocalMaterialIdTests(unittest.TestCase):
    def test_backfills_videos_and_audios_from_stem_and_preserves_existing(self):
        value = content_with_media()
        changed = ensure_local_material_ids(value)
        self.assertEqual(changed, 2)
        videos = value["materials"]["videos"]
        self.assertEqual(videos[0]["local_material_id"], "raw_a")
        self.assertEqual(videos[1]["local_material_id"], "keepme")  # existing preserved
        self.assertEqual(value["materials"]["audios"][0]["local_material_id"], "voice_001")
        self.assertNotIn("local_material_id", value["materials"]["texts"][0])  # non-target bucket

    def test_skips_material_without_a_path(self):
        value = {"materials": {"videos": [{"id": "M1"}]}}
        self.assertEqual(ensure_local_material_ids(value), 0)
        self.assertNotIn("local_material_id", value["materials"]["videos"][0])

    def test_write_funnel_persists_backfilled_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "Timelines" / "T1").mkdir(parents=True)
            (root / "Timelines" / "project.json").write_text(json.dumps({
                "main_timeline_id": "T1", "timelines": [{"id": "T1", "name": "one"}]
            }), encoding="utf-8")
            (root / "timeline_layout.json").write_text(json.dumps({"activeTimeline": "T1"}), encoding="utf-8")
            raw = json.dumps(content_with_media()).encode()
            (root / "draft_content.json").write_bytes(raw)
            (root / "Timelines" / "T1" / "draft_content.json").write_bytes(raw)
            project = JianyingProject(root)
            project._assert_editor_closed = lambda: None
            result = project.apply_plan("T1", {
                "version": 1, "ripple": "all",
                "keep_blocks": [{"start_us": 0, "end_us": 10_000_000}],
            })
            self.assertTrue(result["ok"])
            written = project.decode(root / "Timelines" / "T1" / "draft_content.json").value
            self.assertEqual(written["materials"]["videos"][0]["local_material_id"], "raw_a")
            self.assertEqual(written["materials"]["videos"][1]["local_material_id"], "keepme")
            self.assertEqual(written["materials"]["audios"][0]["local_material_id"], "voice_001")

    @unittest.skipIf(_CRYPTO is None, "Jianying videoeditor.dll crypto backend unavailable")
    def test_encrypted_round_trip_preserves_backfilled_id(self):
        value = content_with_media()
        self.assertGreater(ensure_local_material_ids(value), 0)
        encrypted = _CRYPTO.encrypt_json(value)
        self.assertNotEqual(encrypted[:1], b"{")  # really ciphertext
        self.assertEqual(_CRYPTO.decrypt_json(encrypted), value)


if __name__ == "__main__":
    unittest.main()
