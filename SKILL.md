---
name: jianying-editor-skill
description: 剪映 Pro（Windows）统一底层草稿读写与工具引擎：加密/明文草稿探测、解码、克隆、方案 A 根镜像事务写盘、守卫检查、媒体暂存、段构造、裁剪重排（keep-blocks）、转场挂载、音效审计、进刀起点探测与无字封面抽取。供上层视频生产技能调用，不直接决定具体视频类型的业务剪辑与包装规范。
---

# JianYing Editor Skill（统一底层引擎）

本 Skill 是所有剪映 Pro 草稿操作的**唯一底层引擎**，负责加密兼容（依赖 `jianying-decrypt`）、安全事务写盘、基础段构造与只读审计工具。具体视频业务流程由 `jianying-cut` 等上层技能路由调用本引擎。

## 0. 全局工程铁律

1. **编码与单位**：运行 Python 一律设 `PYTHONUTF8=1`；草稿时间单位全为**微秒（µs）**（`1s = 1_000_000`）。
2. **写盘守卫口径（全链路统一）**：
   - 草稿根存在 `.locked`（剪映正打开该草稿）→ **一律阻断写入并询问用户**关闭草稿后重试（`allow_running=True` 也不能放行）。
   - 仅 `JianyingPro.exe` 进程在运行（无 `.locked`）→ **不阻断**（软件运行时不一定打开该草稿），`check_write_guard()` 返回警告 `note` 记录到结果/报告并继续，**交付时固定提示用户：写盘后必须重开剪映刷新，重开前勿在旧会话保存**。
3. **写盘流程**：**dry-run / 只读探测 → 校验通过 (`validate_content` `ok=True` 且 `errors=[]`) → 事务落盘（单条时间线写回用 `write_content`，批量/多时间线改写用 `write_with_snapshot`） → 独立重新 `decode` 磁盘复核**。严禁绕过 `JianyingProject` 直接 `open().write()` 写草稿。
4. **新建/克隆草稿收尾检查**：`draft_meta_info.json` 须为密文（`JyProject.save(encrypt_meta=True)` 默认开启）；`hybrid` 布局下 `Timelines/project.json.bak` 与 `project.json` 字节一致；草稿根无 `.locked`。

---

## 1. 核心脚本清单（全部位于 `scripts/`）

| 脚本 | 职责 | 关键接口 / CLI |
|---|---|---|
| `jianying_project.py` | 唯一草稿事务 I/O（兼容 `hybrid` 多时间线与 `legacy_single`）、方案 A 根镜像同步、写前备份与回滚 | `JianyingProject` (`probe`/`inspect`/`validate` CLI；`timeline_entries`, `resolve_timeline`, `decode`, `clone_timeline`, `write_content`, `check_write_guard`, `validate_content`) |
| `media_stage.py` | 本地素材 MD5 原子暂存到 `<draft>/materials/` | `stage_local_asset(draft_root, src) -> str` |
| `jy_ops.py` | 通用段构造、标题跨轨克隆、样式区间同步、转场挂载、裁剪重排、静音检测、快照双保险与无字封面抽帧 | `probe` / `silence` / `cover` / `keep-blocks` CLI；Python API 见 §2 |
| `sfx_audit.py` | 只读音效审计（同屏重合、预设超次、相邻同声 / A-B-A、音量与材质完整度） | `python scripts/sfx_audit.py --draft "<草稿目录>"` 或 `--input cues.json` |
| `find_cut_start.py` | 加工/成品素材早中晚抽帧拼对照图与运动量曲线，辅助人工定 `source_timerange.start` | `python scripts/find_cut_start.py "<视频>" --out "<输出目录>" [--motion-curve]` |
| `jy_wrapper.py` | 基于 `pyJianYingDraft` 从零新建草稿的便捷封装（不用于改写已存在加密多时间线） | `JyProject`, `check`, `list-drafts`, `list-assets`, `create`, `export-srt` |

---

## 2. 常用 Python API 速查

### 2.1 读取与守卫 (`jianying_project.py`)

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path.home() / ".agents" / "skills" / "jianying-editor-skill" / "scripts"))

import jianying_project as jp
import jy_ops
import media_stage

p = jp.JianyingProject(r"<草稿根>\<草稿名>")
guard = p.check_write_guard()          # .locked 直接抛 RuntimeError；进程运行返回 guard["note"]
entries = p.timeline_entries()         # [{"id", "name", ...}]
v = p.decode(p.content_path(entries[0]["id"])).value
```

### 2.2 高频结构操作 (`jy_ops.py`)

- **裁剪重排**：`new_v = jy_ops.apply_keep_blocks(v, [(start_us, end_us), ...])`
  - 按保留区间切片主视频轨（及起止一致的主音频轨），按各自 `speed` 重算 `source_timerange`，将 `target_timerange` 从 `0` 连续重排并更新 `duration`。
  - 对应 CLI：`PYTHONUTF8=1 python scripts/jy_ops.py keep-blocks --draft "<草稿>" --timeline "<时间线>" --blocks "0:2000000,5000000:8000000" [--apply]`（默认 dry-run）。
- **干净段构造与材质暂存**：`build_video_segment`、`build_audio_segment`（默认 `type="music"`，严禁写 `"audio"`/`"local"`）、`build_text_segment`、`leading_silence_us`。
- **复刻参考标题样式**：`clone_text_track_from_reference(ref_v, target_v, text)`（四类 UUID 全换、样式区间同步为 `[0, len(text)]`、时长按目标时间线自身 `duration`）。
- **改文本同步样式区间**：`set_text_material_text(material, text)`（同时同步 `content` JSON 内层和顶层 `styles[].range` 为 `[0, len(text)]`，`\n` 计入长度）。
- **挂载转场**：`attach_transition(v, seg, effect_id="...", name="叠化", duration_us=500000, is_overlap=True)`。
- **快照双保险写回**：`jy_ops.write_with_snapshot(p, draft_root, [(tid, value), ...])`（先全量 `validate_content`，再整草稿快照 `<draft>_bak_<ts>`，逐条 `_write_content` + `verify_on_disk` SHA-256 复核）。
- **抽无字封面**：`estimate_main_end_us` + `pick_cover`（默认跳过带平台标签的顶层搬运片、按 `render_index` 优先底层素材轨）+ `rotation_to_cv2` + `safe_imwrite`（用 `cv2.imencode` 避开中文路径静默失败）。

---

## 3. 参考资料与单元测试

- 段结构与辅助材质 stub 模板：[references/material-structures.md](references/material-structures.md)
- `pyJianYingDraft` 可用资产枚举与接口参考：[references/AVAILABLE_ASSETS.md](references/AVAILABLE_ASSETS.md)
- 运行全量单元测试：
  ```powershell
  $env:PYTHONUTF8="1"; python -m pytest C:\Users\Admin\.agents\skills\jianying-editor-skill\tests -v
  ```
