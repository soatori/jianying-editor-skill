"""jianying-editor-skill 事务读写最小契约模块（jianying-packaging / jianying-draft-batch-edit 共用）。

布局权威依据：jianying-decrypt 的 references/draft-formats.md。
- hybrid：``<draft>/Timelines/project.json``（明文索引）+ ``Timelines/<id>/draft_content.json``
- legacy_single：``<draft>/draft_content.json``
内容文件可以是明文 JSON 或加密容器；加密容器依赖 jianying-decrypt 的
jy_draft_crypto 后端（可选，缺少时解密直接报错）。

公开 API（缺失即视为契约违反）：
- 模块级 validate_content(value, expected_id=None)
- JianyingProject(draft_root)：root / project_index_path / crypto（可选，含 jianying_version）
  resolve_timeline / timeline_entries / content_path / decode / replica_paths /
  validate / write_content / clone_timeline / assert_editor_closed
  写入口（write_content / _write_index / clone_timeline）带硬守卫：草稿 ``.locked``
  存在一律阻断（需询问用户关闭草稿后重试）；剪映进程运行仅提醒不阻断，
  PID/时间/风险写入返回 ``guard`` 记录。keyword-only ``allow_running`` 仅历史兼容，不再影响行为。
- 旧私有名（_write_content / _assert_editor_closed）仅在本模块内部维护，供旧调用方兼容。

CLI（stdout 恒输出含 ok/errors/warnings/replica_manifest 的 JSON）：
    python jianying_project.py probe <draft>
    python jianying_project.py inspect <draft> --timeline <t>
    python jianying_project.py validate <draft> --timeline <t>
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

_BOM = b"\xef\xbb\xbf"
_BACKUP_DIR = ".jianying-editor-backups"
_LOCK_FILE = ".locked"
_JIANYING_PROCESS = "JianyingPro.exe"


def _looks_encrypted(data: bytes) -> bool:
    return not data.lstrip(_BOM + b"\r\n\t ").startswith(b"{")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _replace_strings(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {key: _replace_strings(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_strings(item, replacements) for item in value]
    if isinstance(value, str):
        return replacements.get(value, value)
    return value


def _validate_text_material_range(mat: dict[str, Any], errors: list[str]) -> None:
    """校验文本材质内层 JSON 的样式区间上界覆盖整段文本。

    口径：标题（含 ``\\n``）range = ``[0, len(text)]``，``\\n`` 计入长度；
    字幕无 ``\\n`` 时二者一致。只检查 ``styles`` 列表直下每个样式的 ``range``，
    不再递归误检样式内嵌 dict（如 ``fill.range``）的同名键。
    下界 ≥ 0、上界超长、整段覆盖等校验语义留待后续清单决定。
    """
    material_id = mat.get("id", "<no-id>")
    content = mat.get("content")
    if content is None:
        return
    if not isinstance(content, str):
        errors.append(f"text material {material_id!r} content is not a JSON string")
        return
    try:
        inner = json.loads(content)
    except (TypeError, ValueError) as exc:
        errors.append(f"text material {material_id!r} content is not valid JSON: {exc}")
        return
    if not isinstance(inner, dict):
        errors.append(f"text material {material_id!r} content is not a JSON object")
        return
    text = inner.get("text", "")
    if not isinstance(text, str):
        text = str(text)
    expected = len(text)

    styles = inner.get("styles")
    if not isinstance(styles, list):
        return
    for style in styles:
        if not isinstance(style, dict):
            continue
        rng = style.get("range")
        if not isinstance(rng, list) or len(rng) < 2:
            continue
        end = rng[1]
        if isinstance(end, bool) or not isinstance(end, int) or end < expected:
            errors.append(
                f"text material {material_id!r} style range upper bound {end!r} "
                f"is below text length {expected} (text={text!r})"
            )


def validate_content(value: Any, expected_id: str | None = None) -> dict[str, Any]:
    """结构校验：id 匹配、轨道/段结构、材质引用闭包、文本样式区间。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(value, dict):
        return {"ok": False, "errors": ["draft content must be a JSON object"], "warnings": warnings}
    if expected_id is not None and value.get("id") != expected_id:
        errors.append(f"content id {value.get('id')!r} does not match expected timeline id {expected_id!r}")

    materials: dict[str, Any] = {}
    blocks = value.get("materials")
    if blocks is not None and not isinstance(blocks, dict):
        errors.append("draft materials must be an object")
        blocks = {}
    for _bucket, items in (blocks or {}).items():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                if item["id"] in materials:
                    errors.append(f"duplicate material id {item['id']!r}")
                materials[item["id"]] = item

    texts_bucket = (blocks or {}).get("texts")
    if isinstance(texts_bucket, list):
        for item in texts_bucket:
            if isinstance(item, dict):
                _validate_text_material_range(item, errors)

    tracks = value.get("tracks")
    if not isinstance(tracks, list):
        errors.append("draft tracks must be a list")
        tracks = []
    for track in tracks:
        if not isinstance(track, dict):
            errors.append("track entry must be an object")
            continue
        segments = track.get("segments")
        if segments is None:
            continue
        if not isinstance(segments, list):
            errors.append(f"track {track.get('id')!r} segments must be a list")
            continue
        for segment in segments:
            if not isinstance(segment, dict):
                errors.append("segment entry must be an object")
                continue
            segment_id = segment.get("id")
            if not isinstance(segment.get("target_timerange"), dict):
                errors.append(f"segment {segment_id!r} has no target_timerange")
            if segment.get("material_id") not in materials:
                errors.append(f"segment {segment_id!r} references missing material {segment.get('material_id')!r}")
            refs = segment.get("extra_material_refs")
            if refs is not None and not isinstance(refs, list):
                errors.append(f"segment {segment_id!r} extra_material_refs must be a list")
                continue
            for ref in refs or []:
                if ref not in materials:
                    errors.append(f"segment {segment_id!r} references missing extra material {ref!r}")
    return {"ok": not errors, "errors": errors, "warnings": warnings}


# ----------------------------------------------------------------- 加密后端（可选）


def _import_crypto_module() -> Any | None:
    import importlib.util

    candidates: list[Path] = []
    env = os.environ.get("JIANYING_DECRYPT_SCRIPTS", "").strip()
    if env:
        candidates.append(Path(env))
    candidates.append(Path(__file__).resolve().parents[2] / "jianying-decrypt" / "scripts")
    for scripts in candidates:
        source = scripts / "jy_draft_crypto.py"
        if source.is_file():
            spec = importlib.util.spec_from_file_location("jy_draft_crypto", source)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


class _CryptoHandle:
    """可选解密句柄：封装 jianying-decrypt 的 jy_draft_crypto。"""

    def __init__(self) -> None:
        self._module = _import_crypto_module()
        if self._module is None:
            raise RuntimeError("jy_draft_crypto backend not found (jianying-decrypt skill)")
        self.jianying_version = self._detect_version()
        self._backend = None

    def _detect_version(self) -> str | None:
        try:
            dll = str(self._module.find_dll())
        except (RuntimeError, OSError):
            return None
        match = re.search(r"(\d+\.\d+\.\d+)", dll)
        return match.group(1) if match else None

    def _crypto(self) -> Any:
        if self._backend is None:
            self._backend = self._module.JianYingCrypto()
        return self._backend

    def decrypt_json(self, data: bytes) -> dict[str, Any]:
        return self._crypto().decrypt_json(data)

    def encrypt(self, plain: bytes) -> bytes:
        return self._crypto().encrypt(plain)


class _Decoded:
    def __init__(self, value: dict[str, Any], encoding: str) -> None:
        self.value = value
        self.encoding = encoding


# ----------------------------------------------------------------- 项目对象


class JianyingProject:
    def __init__(self, draft_root: str | os.PathLike[str]) -> None:
        self.root = Path(draft_root).expanduser().resolve()
        if not self.root.is_dir():
            raise FileNotFoundError(f"draft root does not exist: {self.root}")
        self.project_index_path = self._locate_index()
        try:
            self.crypto: _CryptoHandle | None = _CryptoHandle()
        except (RuntimeError, OSError, ImportError):
            self.crypto = None

    # ---- 布局与索引

    def _locate_index(self) -> Path:
        hybrid = self.root / "Timelines" / "project.json"
        if hybrid.is_file():
            return hybrid
        legacy = self.root / "draft_content.json"
        if legacy.is_file():
            meta = self.root / "draft_meta_info.json"
            return meta if meta.is_file() else legacy
        raise FileNotFoundError(f"no draft content index under: {self.root}")

    @property
    def _is_hybrid(self) -> bool:
        return (self.root / "Timelines" / "project.json").is_file()

    def _read_index(self) -> dict[str, Any]:
        if not self._is_hybrid:
            raise RuntimeError("hybrid layout (Timelines/project.json) is required for timeline index operations")
        return json.loads(self.project_index_path.read_text(encoding="utf-8-sig"))

    def _index_backup_path(self) -> Path:
        return self.project_index_path.with_name(self.project_index_path.name + ".bak")

    def _write_index(self, index: dict[str, Any], *, allow_running: bool = False) -> dict[str, Any]:
        """双文件事务化写索引：project.json 与 project.json.bak 同内容明文落盘。

        两步写任一失败都从写前备份整体回滚；写后逐字节复核两份均等于 payload。
        """
        guard = self._guard_write(allow_running=allow_running)
        payload = json.dumps(index, ensure_ascii=False).encode("utf-8")
        backup_path = self._index_backup_path()
        backup = self._make_backup("index", [self.project_index_path, backup_path])
        try:
            self._atomic_write(self.project_index_path, payload)
            self._atomic_write(backup_path, payload)
            for written in (self.project_index_path, backup_path):
                if written.read_bytes() != payload:
                    raise RuntimeError(f"index write verification failed: {written}")
        except Exception as exc:
            try:
                self._restore_backup(backup)
            except Exception as restore_exc:
                raise RuntimeError(
                    f"index write failed and backup restore also failed: {restore_exc}"
                ) from exc
            raise
        return {"backup": str(backup), "guard": guard}

    def timeline_entries(self) -> list[dict[str, str]]:
        if not self._is_hybrid:
            value = self.decode(self.content_path_of_legacy()).value
            return [{"id": str(value.get("id", "")), "name": self.root.name}]
        index = self._read_index()
        entries = []
        for item in index.get("timelines") or []:
            if not isinstance(item, dict) or item.get("is_marked_delete") is True:
                continue
            entries.append({"id": str(item.get("id", "")), "name": str(item.get("name", ""))})
        return entries

    def content_path_of_legacy(self) -> Path:
        return self.root / "draft_content.json"

    def content_path(self, timeline_id: str) -> Path:
        if self._is_hybrid:
            return self.root / "Timelines" / str(timeline_id) / "draft_content.json"
        return self.root / "draft_content.json"

    def resolve_timeline(self, selector: str) -> dict[str, str]:
        selector = str(selector)
        matches = [entry for entry in self.timeline_entries() if selector in {entry["id"], entry["name"]}]
        if len(matches) != 1:
            raise ValueError(f"timeline selector {selector!r} matched {len(matches)} entries")
        return matches[0]

    def _active_timeline_id(self) -> str | None:
        if not self._is_hybrid:
            return self.timeline_entries()[0]["id"]
        index = self._read_index()
        main_id = str(index.get("main_timeline_id", "") or "")
        if not main_id:
            return None
        for item in index.get("timelines") or []:
            if isinstance(item, dict) and str(item.get("id", "")) == main_id and item.get("is_marked_delete") is not True:
                return main_id
        return None

    # ---- 读取

    def decode(self, path: str | os.PathLike[str]) -> _Decoded:
        content_path = Path(path)
        data = content_path.read_bytes()
        if _looks_encrypted(data):
            if self.crypto is None:
                raise RuntimeError(
                    f"encrypted draft content requires the jy_draft_crypto backend: {content_path}"
                )
            return _Decoded(self.crypto.decrypt_json(data), "encrypted")
        value = json.loads(data.decode("utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError(f"decoded content is not a JSON object: {content_path}")
        return _Decoded(value, "plaintext")

    def replica_paths(self, timeline_id: str) -> list[str]:
        primary = self.content_path(timeline_id)
        paths = [primary]
        for candidate in self._replica_candidates(timeline_id):
            if candidate.is_file():
                paths.append(candidate)
        return [str(path) for path in paths]

    def _replica_candidates(self, timeline_id: str) -> list[Path]:
        primary = self.content_path(timeline_id)
        candidates = [
            primary.with_name(primary.name + ".bak"),
            primary.with_name("template-2.tmp"),
        ]
        # 方案 A：仅当目标线就是活动线（main_timeline_id）时，根镜像对
        # （草稿根 draft_content.json 及其 .bak）才纳入同步范围；
        # 目标线不是活动线时根镜像保持保护、不写。
        if self._is_hybrid and self._active_timeline_id() == str(timeline_id):
            candidates.append(self.root / "draft_content.json")
            candidates.append(self.root / "draft_content.json.bak")
        return candidates

    # ---- 校验

    def validate(self, selector: str) -> dict[str, Any]:
        entry = self.resolve_timeline(selector)
        timeline_id = entry["id"]
        errors: list[str] = []
        warnings: list[str] = []
        primary_path = self.content_path(timeline_id)
        try:
            primary = self.decode(primary_path)
        except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
            manifest = self._replica_manifest(timeline_id, [])
            return {
                "ok": False,
                "errors": [f"primary content is unreadable: {exc}"],
                "warnings": warnings,
                "replica_manifest": manifest,
                "replicas_checked": 0,
            }
        report = validate_content(primary.value, expected_id=timeline_id)
        errors.extend(report["errors"])
        warnings.extend(report["warnings"])

        primary_sha = _file_sha256(primary_path)
        primary_encrypted = _looks_encrypted(primary_path.read_bytes())
        replicas: list[dict[str, Any]] = [
            {"path": str(primary_path), "role": "primary", "primary": True,
             "associated": True, "sha256": primary_sha}
        ]
        checked = 1
        for candidate in self._replica_candidates(timeline_id):
            if not candidate.is_file():
                continue
            role = self._replica_role(candidate)
            try:
                decoded = self.decode(candidate)
            except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
                errors.append(f"replica candidate is unreadable: {candidate} ({exc})")
                continue
            associated = decoded.value.get("id") == timeline_id
            replica_sha = _file_sha256(candidate)
            replicas.append(
                {"path": str(candidate), "role": role, "primary": False,
                 "associated": associated, "sha256": replica_sha}
            )
            checked += 1
            if not associated:
                errors.append(f"Unassociated content candidate: {candidate}")
                errors.append(f"Replica differs from primary: {candidate}")
                continue
            if _canonical(decoded.value) != _canonical(primary.value):
                message = f"Replica differs from primary: {candidate}"
                if self._role_is_error(role):
                    errors.append(message)
                else:
                    warnings.append(message)
                continue
            replica_encrypted = _looks_encrypted(candidate.read_bytes())
            if replica_encrypted != primary_encrypted:
                # 混合明文/密文形态：字节 sha 不可比，至少记 warning 提示。
                warnings.append(
                    f"Replica encoding differs from primary: {candidate} "
                    f"(plaintext/encrypted mix; semantic compare only)"
                )
                continue
            # 副本 sha256 一致性检查：编码形态一致时，副本原始字节应与主文件相同。
            if replica_sha != primary_sha:
                sha_message = f"Replica sha256 differs from primary: {candidate}"
                if self._role_is_error(role):
                    errors.append(sha_message)
                else:
                    warnings.append(sha_message)
        manifest = self._replica_manifest(timeline_id, replicas)
        return {
            "ok": not errors,
            "errors": errors,
            "warnings": warnings,
            "replica_manifest": manifest,
            "replicas_checked": checked,
        }

    def _replica_role(self, path: Path) -> str:
        if path == self.root / "draft_content.json":
            return "root-mirror"
        if path.name == "draft_content.json.bak":
            return "root-mirror-backup"
        name = path.name
        if name.endswith(".bak"):
            return "writable-backup"
        if name.startswith("template"):
            return "writable-template"
        return "writable-backup"

    @staticmethod
    def _role_is_error(role: str) -> bool:
        """error 级角色：根镜像主文件、模板副本、未知副本；备份类角色为 warning 级。"""
        return role not in {"writable-backup", "root-mirror-backup"}

    def _replica_manifest(self, timeline_id: str, replicas: list[dict[str, Any]]) -> dict[str, Any]:
        primary = str(self.content_path(timeline_id))
        return {
            "timeline_id": timeline_id,
            "primary": primary,
            "replicas": replicas,
            "errors": [],
            "count": len(replicas),
        }

    # ---- 关闭检查与写盘硬守卫（公开名必选；旧私有名仅在模块内部维护）

    def _list_jianying_pids(self) -> list[str]:
        """返回本机 JianyingPro.exe 的 PID 列表（Windows tasklist CSV；非 Windows 为空）。"""
        if os.name != "nt":
            return []
        try:
            completed = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {_JIANYING_PROCESS}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
        except OSError as exc:
            raise RuntimeError(f"cannot verify Jianying is closed: {exc}") from exc
        pids: list[str] = []
        for line in (completed.stdout or "").splitlines():
            line = line.strip()
            if not line or _JIANYING_PROCESS not in line:
                continue
            parts = next(csv.reader([line]), [])
            if len(parts) >= 2 and parts[0].strip().strip('"') == _JIANYING_PROCESS:
                pids.append(parts[1].strip())
        return pids

    def _guard_write(self, *, allow_running: bool = False) -> dict[str, Any]:
        """写盘前硬守卫：.locked 存在一律阻断询问；JianyingPro.exe 进程运行仅提醒。

        - 草稿 ``.locked`` 存在（草稿正被剪映打开）→ 抛 RuntimeError 阻断写入，
          须询问用户（在剪映中关闭该草稿后重试）；``allow_running`` 不能放行此项；
        - 进程在运行但无 ``.locked`` → 不阻断，提醒（PID、内存旧态覆盖风险）写入
          返回记录的 ``note``，供调用方写进结果与报告；
        - 未占用 → ``note`` 为 None；
        - ``allow_running`` 仅历史兼容参数：进程运行不再拦截，传与不传效果相同。
        """
        locked = (self.root / _LOCK_FILE).exists()
        pids = self._list_jianying_pids()
        running = bool(pids)
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        note: str | None = None
        if locked:
            raise RuntimeError(
                f"Jianying holds this draft ({_LOCK_FILE} present)：草稿正被剪映打开，已阻断写入。"
                "须先询问用户：请在剪映中关闭该草稿（或退出剪映）后重试；"
                "未经用户确认不得绕过该锁写入（allow_running 亦不能放行）。"
            )
        if running:
            note = (
                f"{_JIANYING_PROCESS} 正在运行 (PID: {', '.join(pids)})，仅提醒不阻断写入；"
                "风险：旧会话保存/退出时可能覆盖本次写入，建议写前彻底退出剪映、"
                "写后重开草稿核对，并在报告中告知用户。"
            )
        return {
            "allow_running": allow_running,
            "locked": locked,
            "pids": pids,
            "running": running,
            "timestamp": timestamp,
            "note": note,
        }

    def _assert_editor_closed(self) -> str | None:
        try:
            guard = self._guard_write(allow_running=False)
        except RuntimeError as exc:
            return str(exc)
        return guard["note"]

    def assert_editor_closed(self) -> str | None:
        return self._assert_editor_closed()

    def check_write_guard(self, *, allow_running: bool = False) -> dict[str, Any]:
        """公开写盘守卫：.locked 抛 RuntimeError 阻断；进程运行仅返回 note 不阻断。"""
        return self._guard_write(allow_running=allow_running)

    # ---- 备份与原子写

    def _atomic_write(self, path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp-{uuid.uuid4().hex}")
        try:
            tmp.write_bytes(payload)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()

    def _make_backup(self, purpose: str, files: list[Path]) -> Path:
        backup_root = self.root / _BACKUP_DIR
        backup = backup_root / f"{purpose}-{uuid.uuid4().hex}"
        entries = []
        for path in files:
            relative = path.resolve().relative_to(self.root)
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError(f"backup file escapes the draft root: {path}")
            if not path.is_file():
                # 记录“写前不存在”：回滚时据此删除新建残留，而不是还原空文件。
                entries.append({"path": relative.as_posix(), "existed": False})
                continue
            target = backup / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
            entries.append({
                "path": relative.as_posix(),
                "existed": True,
                "sha256": _file_sha256(target),
            })
        manifest = {"root": str(self.root), "files": entries}
        backup.mkdir(parents=True, exist_ok=True)
        (backup / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return backup

    def _restore_backup(self, backup: Path) -> None:
        manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
        restore_errors: list[str] = []
        for item in manifest.get("files", []):
            target = (self.root / item["path"]).resolve()
            target.relative_to(self.root)
            if not item.get("existed"):
                # 写前不存在：删除本次新建的残留文件并确认已移除。
                if target.exists():
                    target.unlink()
                continue
            source = (backup / item["path"]).resolve()
            source.relative_to(backup.resolve())
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            # A3：还原后逐项 sha 复核，不一致记入恢复错误清单。
            expected_sha = item.get("sha256")
            if expected_sha and _file_sha256(target) != expected_sha:
                restore_errors.append(f"restored sha256 mismatch: {item['path']}")
        if restore_errors:
            raise RuntimeError("backup restore verification failed: " + "; ".join(restore_errors))

    # ---- 事务写回（公开名必选；旧私有名仅在模块内部维护）

    def _pre_write_baseline(self, files: list[Path]) -> dict[str, dict[str, Any]]:
        """写前记录每个目标文件的存在性、mtime_ns 与 sha256 基线。"""
        baseline: dict[str, dict[str, Any]] = {}
        for path in files:
            rel = path.resolve().relative_to(self.root).as_posix()
            if path.is_file():
                stat = path.stat()
                baseline[rel] = {
                    "existed": True,
                    "mtime_ns": stat.st_mtime_ns,
                    "sha256": _file_sha256(path),
                }
            else:
                baseline[rel] = {"existed": False, "mtime_ns": None, "sha256": None}
        return baseline

    def write_content(
        self,
        timeline_id: str,
        value: dict[str, Any],
        *,
        allow_running: bool = False,
    ) -> dict[str, Any]:
        guard = self._guard_write(allow_running=allow_running)
        entry = self.resolve_timeline(timeline_id)
        target_id = entry["id"]
        path = self.content_path(target_id)
        plain_payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        was_encrypted = path.is_file() and _looks_encrypted(path.read_bytes())
        if was_encrypted:
            if self.crypto is None:
                raise RuntimeError(
                    "encrypted draft content requires the jy_draft_crypto backend for write-back"
                )
            payload = self.crypto.encrypt(plain_payload)
        else:
            payload = plain_payload
        replica_candidates = self._replica_candidates(target_id)
        targets = [path, *replica_candidates]
        baseline = self._pre_write_baseline(targets)
        backup = self._make_backup("write", targets)
        written: list[Path] = [path]
        try:
            self._atomic_write(path, payload)
            readback = self.decode(path).value
            if _canonical(readback) != _canonical(value):
                raise RuntimeError("editor read-back differs from the written value; pre-write backup restored")
            # 主文件写成功后，对已存在的副本逐个写同一份密文（同目录 tmp + os.replace），
            # 随后各副本解密回读做语义比对；任一副本回读不一致则整体回滚备份。
            for candidate in replica_candidates:
                if not candidate.is_file():
                    continue
                self._atomic_write(candidate, payload)
                replica_value = self.decode(candidate).value
                if _canonical(replica_value) != _canonical(value):
                    raise RuntimeError(
                        f"replica read-back differs from the written value: {candidate}; "
                        "pre-write backup restored"
                    )
                written.append(candidate)
            # 写后复核：目标文件均存在且可解密回读（回读比对已在上方完成）。
            for target in written:
                if not target.is_file():
                    raise RuntimeError(f"post-write check: target missing after write: {target}")
        except Exception as exc:
            try:
                self._restore_backup(backup)
            except Exception as restore_exc:
                raise RuntimeError(
                    f"write failed and backup restore also failed: {restore_exc}"
                ) from exc
            raise
        return {
            "backup": str(backup),
            "files_written": [p.resolve().relative_to(self.root).as_posix() for p in written],
            "guard": guard,
            "pre_write_baseline": baseline,
            "warnings": [],
        }

    def _write_content(self, timeline_id: str, value: dict[str, Any], *,
                       allow_running: bool = False) -> dict[str, Any]:
        return self.write_content(timeline_id, value, allow_running=allow_running)

    # ---- 克隆

    def clone_timeline(
        self,
        src: str,
        name: str,
        activate: bool = False,
        *,
        allow_running: bool = False,
    ) -> dict[str, Any]:
        warnings: list[str] = []
        guard = self._guard_write(allow_running=allow_running)
        entry = self.resolve_timeline(src)
        source_id = entry["id"]
        index = self._read_index()
        for item in index.get("timelines") or []:
            if isinstance(item, dict) and item.get("is_marked_delete") is not True and str(item.get("name", "")) == str(name):
                return {"ok": False, "error": f"timeline name already exists: {name}", "warnings": warnings}
        source_path = self.content_path(source_id)
        source_value = self.decode(source_path).value
        target_id = str(uuid.uuid4()).upper()
        clone_value = _replace_strings(source_value, {source_id: target_id})
        target_path = self.root / "Timelines" / target_id / "draft_content.json"
        payload = json.dumps(clone_value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if source_path.is_file() and _looks_encrypted(source_path.read_bytes()):
            if self.crypto is None:
                raise RuntimeError(
                    "encrypted draft content requires the jy_draft_crypto backend for clone"
                )
            payload = self.crypto.encrypt(payload)

        backup = self._make_backup(
            "clone", [self.project_index_path, self._index_backup_path(), source_path]
        )
        try:
            self._atomic_write(target_path, payload)
            index.setdefault("timelines", []).append({
                "id": target_id,
                "name": str(name),
                "is_marked_delete": False,
            })
            if activate:
                index["main_timeline_id"] = target_id
            self._write_index(index, allow_running=allow_running)
            readback = self.decode(target_path).value
            if _canonical(readback) != _canonical(clone_value):
                raise RuntimeError("clone read-back differs from the planned clone value")
        except Exception as exc:
            try:
                self._restore_backup(backup)
            except Exception as restore_exc:
                raise RuntimeError(
                    f"clone failed and backup restore also failed: {restore_exc}"
                ) from exc
            self._remove_timeline_files(target_id)
            raise
        return {"ok": True, "timeline_id": target_id, "backup": str(backup),
                "guard": guard, "warnings": warnings}

    def _remove_timeline_files(self, timeline_id: str) -> None:
        directory = self.root / "Timelines" / str(timeline_id)
        if directory.is_dir():
            for path in sorted(directory.iterdir()):
                if path.is_file():
                    path.unlink()
            directory.rmdir()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="jianying-editor read-only draft CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    probe = sub.add_parser("probe")
    probe.add_argument("draft")
    for name in ("inspect", "validate"):
        item = sub.add_parser(name)
        item.add_argument("draft")
        item.add_argument("--timeline", required=True)
    return parser


def _combined_manifest(project: JianyingProject) -> dict[str, Any]:
    replicas: list[dict[str, Any]] = []
    for entry in project.timeline_entries():
        replicas.append({
            "path": str(project.content_path(entry["id"])),
            "role": "primary",
            "primary": True,
            "associated": True,
        })
    return {
        "timeline_id": None,
        "primary": None,
        "replicas": replicas,
        "errors": [],
        "count": len(replicas),
    }


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        project = JianyingProject(args.draft)
        if args.command == "probe":
            entries = project.timeline_entries()
            report = {
                "ok": True,
                "errors": [],
                "warnings": [],
                "replica_manifest": _combined_manifest(project),
                "draft": str(project.root),
                "layout": "hybrid" if project._is_hybrid else "legacy_single",
                "timelines": entries,
            }
        elif args.command == "inspect":
            entry = project.resolve_timeline(args.timeline)
            report = {
                "ok": True,
                "errors": [],
                "warnings": [],
                "replica_manifest": project._replica_manifest(entry["id"], []),
                "timeline": entry,
            }
        else:
            report = project.validate(args.timeline)
    except Exception as exc:  # CLI 恒输出 JSON，失败也结构化
        report = {
            "ok": False,
            "errors": [str(exc)],
            "warnings": [],
            "replica_manifest": None,
        }
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
