# -*- coding: utf-8 -*-
"""1.1–1.4 / M-01 / A1–A6 写入链验收（合成 fixture，不触碰真实草稿）。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

current_dir = os.path.dirname(os.path.abspath(__file__))
skill_root = os.path.dirname(current_dir)
scripts_path = os.path.join(skill_root, "scripts")
if scripts_path not in sys.path:
    sys.path.insert(0, scripts_path)

from jianying_project import (  # noqa: E402
    JianyingProject,
    _Decoded,
    _file_sha256,
    validate_content,
)

T1 = "11111111-1111-1111-1111-111111111111"
T2 = "22222222-2222-2222-2222-222222222222"


def text_mat(mid: str, text: str, end: int) -> dict:
    inner = {"styles": [{"range": [0, end], "size": 15.0}], "text": text}
    return {"id": mid, "content": json.dumps(inner, ensure_ascii=False)}


def make_content(tid: str, texts: list[dict]) -> dict:
    return {"id": tid, "materials": {"texts": texts, "videos": [], "audios": []}, "tracks": []}


class WriteChainFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="jy_writes_")
        self.root = Path(self.tmp) / "draft"
        (self.root / "Timelines" / T1).mkdir(parents=True)
        (self.root / "Timelines" / T2).mkdir(parents=True)
        self.index = {
            "main_timeline_id": T1,
            "timelines": [
                {"id": T1, "name": "活动线", "is_marked_delete": False},
                {"id": T2, "name": "副线", "is_marked_delete": False},
            ],
        }
        (self.root / "Timelines" / "project.json").write_text(
            json.dumps(self.index, ensure_ascii=False), encoding="utf-8"
        )
        self.project = JianyingProject(str(self.root))
        self.t1_primary = self.root / "Timelines" / T1 / "draft_content.json"
        self.t1_bak = Path(str(self.t1_primary) + ".bak")
        self.t1_tmp = self.root / "Timelines" / T1 / "template-2.tmp"
        self.mirror = self.root / "draft_content.json"
        self.mirror_bak = self.root / "draft_content.json.bak"
        self.t2_primary = self.root / "Timelines" / T2 / "draft_content.json"
        self.t2_bak = Path(str(self.t2_primary) + ".bak")
        self._seed_plaintext(self.t1_primary, make_content(T1, [text_mat("old", "旧快照", 3)]))
        self._seed_plaintext(self.t1_bak, make_content(T1, [text_mat("old", "旧快照", 3)]))
        self._seed_plaintext(self.t1_tmp, make_content(T1, [text_mat("old", "旧快照", 3)]))
        self._seed_plaintext(self.mirror, make_content(T1, [text_mat("old", "旧快照", 3)]))
        self._seed_plaintext(self.mirror_bak, make_content(T1, [text_mat("old", "旧快照", 3)]))
        self._seed_plaintext(self.t2_primary, make_content(T2, [text_mat("old2", "副线旧", 3)]))
        self._seed_plaintext(self.t2_bak, make_content(T2, [text_mat("old2", "副线旧", 3)]))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _seed_plaintext(path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    # ---- 1.4 range 校验 ----

    def test_range_validation_good_and_bad(self) -> None:
        single = "曲轴的一端是法兰"  # len 8
        self.assertTrue(validate_content(make_content("x", [text_mat("m1", single, len(single))]))["ok"])
        bad = validate_content(make_content("x", [text_mat("m1", single, len(single) - 1)]))
        self.assertFalse(bad["ok"])
        self.assertTrue(any("upper bound 7" in e and "text length 8" in e for e in bad["errors"]))

    def test_range_multiline_counts_newline(self) -> None:
        multi = "第一行\n第二行"  # len 7
        self.assertTrue(validate_content(make_content("x", [text_mat("m2", multi, len(multi))]))["ok"])
        bad = validate_content(make_content("x", [text_mat("m2", multi, len(multi) - 1)]))
        self.assertFalse(bad["ok"])
        self.assertTrue(any("upper bound 6" in e for e in bad["errors"]))

    def test_range_does_not_check_nested_fill_range(self) -> None:
        # 样式内嵌 fill.range 同名键不得被误检；样式级 range 仍合格。
        inner = {
            "styles": [{
                "range": [0, 4],
                "fill": {"range": [0, 0]},  # 嵌套同名 range，不应触发校验
            }],
            "text": "测试文本",
        }
        mat = {"id": "m3", "content": json.dumps(inner, ensure_ascii=False)}
        report = validate_content(make_content("x", [mat]))
        self.assertTrue(report["ok"], report["errors"])

    def test_range_non_str_content_errors(self) -> None:
        report = validate_content(make_content("x", [{"id": "m4", "content": {"x": 1}}]))
        self.assertFalse(report["ok"])
        self.assertTrue(any("not a JSON string" in e for e in report["errors"]))

    # ---- 1.1 活动线副本刷新 + sha 一致 ----

    def test_active_line_refreshes_all_replicas_same_bytes(self) -> None:
        new_value = make_content(T1, [text_mat("new", "新内容文本", 5)])
        result = self.project.write_content(T1, new_value, allow_running=True)
        expected = [self.t1_primary, self.t1_bak, self.t1_tmp, self.mirror, self.mirror_bak]
        rel = [p.resolve().relative_to(self.root).as_posix() for p in expected]
        for item in rel:
            self.assertIn(item, result["files_written"])
        primary_sha = _file_sha256(self.t1_primary)
        for p in expected[1:]:
            self.assertEqual(_file_sha256(p), primary_sha, f"sha mismatch: {p}")
        for p in expected:
            decoded = self.project.decode(p).value
            self.assertEqual(json.dumps(decoded, ensure_ascii=False, sort_keys=True),
                             json.dumps(new_value, ensure_ascii=False, sort_keys=True))
        report = self.project.validate(T1)
        self.assertTrue(report["ok"], report["errors"])

    def test_non_active_line_protects_root_mirror(self) -> None:
        mirror_before = _file_sha256(self.mirror)
        mirror_bak_before = _file_sha256(self.mirror_bak)
        self.project.write_content(T2, make_content(T2, [text_mat("new2", "副线新内容", 5)]),
                                   allow_running=True)
        self.assertEqual(_file_sha256(self.mirror), mirror_before)
        self.assertEqual(_file_sha256(self.mirror_bak), mirror_bak_before)
        # 副线自身副本仍随主文件刷新
        self.assertEqual(_file_sha256(self.t2_bak), _file_sha256(self.t2_primary))

    def test_missing_replicas_are_not_created(self) -> None:
        self.t1_bak.unlink()
        self.t1_tmp.unlink()
        self.project.write_content(T1, make_content(T1, [text_mat("n", "新", 1)]), allow_running=True)
        self.assertFalse(self.t1_bak.exists())
        self.assertFalse(self.t1_tmp.exists())
        self.assertTrue(self.t1_primary.is_file())

    # ---- 1.2 索引双写 ----

    def test_index_bak_written_equal(self) -> None:
        index2 = dict(self.index)
        index2["update_time"] = "2026-11-27 10:00:00"
        self.project._write_index(index2, allow_running=True)
        idx = self.root / "Timelines" / "project.json"
        idx_bak = self.root / "Timelines" / "project.json.bak"
        self.assertTrue(idx.is_file())
        self.assertTrue(idx_bak.is_file())
        self.assertEqual(idx.read_bytes(), idx_bak.read_bytes())
        reloaded = json.loads(idx.read_text(encoding="utf-8-sig"))
        self.assertEqual(reloaded["update_time"], index2["update_time"])

    # ---- M-01 硬守卫 ----

    def test_guard_running_warns_not_blocks(self) -> None:
        original = JianyingProject._list_jianying_pids
        JianyingProject._list_jianying_pids = lambda self: ["12345"]
        try:
            guard = self.project._guard_write()  # 进程运行不再阻断，仅提醒
            self.assertTrue(guard["running"])
            self.assertEqual(guard["pids"], ["12345"])
            self.assertIn("12345", guard["note"])
            self.assertIn("仅提醒", guard["note"])
        finally:
            JianyingProject._list_jianying_pids = original

    def test_guard_allow_running_records_pid_and_note(self) -> None:
        original = JianyingProject._list_jianying_pids
        JianyingProject._list_jianying_pids = lambda self: ["12345"]
        try:
            result = self.project.write_content(T1, make_content(T1, [text_mat("n", "新", 1)]),
                                                allow_running=True)
            guard = result["guard"]
            self.assertEqual(guard["pids"], ["12345"])
            self.assertTrue(guard["running"])
            self.assertIn("12345", guard["note"])
            self.assertIn("仅提醒", guard["note"])
            self.assertTrue(guard["timestamp"])
        finally:
            JianyingProject._list_jianying_pids = original

    def test_guard_rejects_locked_draft(self) -> None:
        (self.root / ".locked").touch()
        with self.assertRaises(RuntimeError) as ctx:
            self.project.write_content(T1, make_content(T1, []), allow_running=False)
        self.assertIn(".locked", str(ctx.exception))

    def test_guard_locked_blocks_even_allow_running(self) -> None:
        # .locked 存在一律阻断询问，allow_running=True 也不能放行
        (self.root / ".locked").touch()
        with self.assertRaises(RuntimeError) as ctx:
            self.project.write_content(T1, make_content(T1, []), allow_running=True)
        self.assertIn(".locked", str(ctx.exception))
        self.assertIn("询问用户", str(ctx.exception))

    def test_write_rollback_restores_primary_on_replica_mismatch(self) -> None:
        old = make_content(T1, [text_mat("old", "旧快照", 3)])
        original_decode = self.project.decode

        def fake_decode(path):
            if Path(path) == self.t1_bak:
                return _Decoded({"id": T1, "tampered": True}, "plaintext")
            return original_decode(path)

        self.project.decode = fake_decode
        with self.assertRaises(RuntimeError):
            self.project.write_content(T1, make_content(T1, [text_mat("n", "新", 1)]),
                                       allow_running=True)
        restored = original_decode(self.t1_primary).value
        self.assertEqual(restored, old)

    # ---- A2/A3 备份与还原 ----

    def test_backup_records_missing_and_restores_round_trip(self) -> None:
        new_file = self.root / "Timelines" / T1 / "brand_new.json"
        backup = self.project._make_backup("test", [self.t1_primary, new_file])
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        entries = {e["path"]: e for e in manifest["files"]}
        self.assertTrue(entries["Timelines/%s/draft_content.json" % T1]["existed"])
        self.assertFalse(entries["Timelines/%s/brand_new.json" % T1]["existed"])
        # 改动主文件后还原，sha 应与备份一致。
        self.t1_primary.write_bytes(b'{"tampered": true}')
        self.project._restore_backup(backup)
        self.assertEqual(_file_sha256(self.t1_primary),
                         entries["Timelines/%s/draft_content.json" % T1]["sha256"])
        # 写前不存在的残留文件应被删除。
        self.assertFalse(new_file.exists())


class MetaEncryptionLoopTest(unittest.TestCase):
    """1.3 save(encrypt_meta=True) 完整建稿回环（后端不可用时跳过）。"""

    def test_save_encrypts_meta_and_decrypts_back(self) -> None:
        from jy_wrapper import JyProject  # noqa: E402
        from jianying_project import _CryptoHandle  # noqa: E402

        try:
            handle = _CryptoHandle()
        except RuntimeError:
            self.skipTest("crypto backend unavailable")
        meta_root = tempfile.mkdtemp(prefix="jy_meta_")
        try:
            jy = JyProject("MetaLoop", drafts_root=meta_root, overwrite=True)
            result = jy.save(encrypt_meta=True)
            self.assertTrue(result["saved"])
            self.assertTrue(result["meta"]["meta_encrypted"], result["meta"])
            meta_path = os.path.join(meta_root, "MetaLoop", "draft_meta_info.json")
            raw = open(meta_path, "rb").read()
            self.assertFalse(raw.lstrip(b"\xef\xbb\xbf\r\n\t ").startswith(b"{"))
            decoded = handle.decrypt_json(raw)
            self.assertIsInstance(decoded, dict)
            self.assertIn("draft_id", decoded)
        finally:
            shutil.rmtree(meta_root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
