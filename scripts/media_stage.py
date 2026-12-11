"""素材暂存最小契约模块（jianying-draft-batch-edit / jianying-packaging 共用）。

契约：``media_stage.stage_local_asset(draft_root, media_path)`` 把本地素材拷入
``<draft>/materials/``（内容 md5 命名、原子替换），返回可直接写进材质 ``path``
的绝对路径。同内容素材幂等复用，不重复拷贝。
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

_SUFFIX = re.compile(r"^\.[A-Za-z0-9]{1,10}$")


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def stage_local_asset(draft_root: str | os.PathLike[str], media_path: str | os.PathLike[str]) -> str:
    source = Path(media_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"media asset does not exist: {source}")
    draft = Path(draft_root).expanduser().resolve()
    if not draft.is_dir():
        raise FileNotFoundError(f"draft root does not exist: {draft}")
    data = source.read_bytes()
    digest = _md5(data)
    suffix = source.suffix if _SUFFIX.match(source.suffix or "") else ".bin"
    materials = draft / "materials"
    materials.mkdir(parents=True, exist_ok=True)
    target = materials / f"{digest}{suffix}"
    if target.is_file() and _md5(target.read_bytes()) == digest:
        return str(target)
    tmp = materials / f"{digest}{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return str(target)
