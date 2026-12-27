"""章级派生产物新鲜度检测（只读）。

正文修改后，旧的章后数据可能已经和当前正文对不上。这里只读取磁盘上的
正文与章级产物并给出提示，不做任何重算、不写盘、不依赖 Qt。

判定口径：

- ``digest/{n}.json``：是合法 JSON 对象且带非空字符串 ``_content_hash`` 时，
  与当前正文的 sha256 比较（和 ``digest.save_digest`` 同口径）；不一致即
  stale（reason=``hash``），一致即新鲜（不看 mtime）。没有可用指纹的旧缓存
  退回 mtime 规则。
- 概要 / 细纲 / 质量检查 / 校对报告：文件存在且 mtime 早于当前正文超过
  ``MTIME_TOLERANCE_SECONDS`` 秒时视为「可能过期」（reason=``mtime``）。
  相等、更新或文件不存在都不算。
- 当前正文以 ``project_io.scan_chapters`` 给出的 ``content_path`` 为准
  （封印章节即 versions 里的最新修订）；章节缺失、文件不可读或 JSON 损坏
  都只是少一条提示，不会抛异常。

结果按固定顺序返回：章后抽取 → 概要 → 细纲 → 质量检查 → 校对报告。
每项为 ``{"kind", "label", "path", "reason"}``，``path`` 是字符串。
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .. import project_io
from ..logger import get_logger
from .digest import digest_path

logger = get_logger(__name__)

# Windows 文件时间分辨率 + 同一次写盘里正文/产物落盘间隔可能不足 1 秒。
MTIME_TOLERANCE_SECONDS = 1.0

_REASON_HASH = "hash"
_REASON_MTIME = "mtime"


def _artifact(kind: str, label: str, path: Path, reason: str) -> dict:
    return {"kind": kind, "label": label, "path": str(path), "reason": reason}


def _as_chapter_number(value: Any) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _resolve_chapter(
    project_dir: Path, chapter: int | Mapping[str, Any]
) -> dict[str, Any] | None:
    """把章号或 scan_chapters 的条目解析成带 content_path 的章节信息。"""
    if isinstance(chapter, Mapping):
        number = _as_chapter_number(chapter.get("number"))
        content_path = chapter.get("content_path")
        if number and content_path:
            try:
                outline = chapter.get("outline_path")
                return {
                    "number": number,
                    "title": str(chapter.get("title") or ""),
                    "content_path": Path(content_path),
                    "outline_path": Path(outline) if outline else None,
                }
            except (TypeError, ValueError):
                pass  # 条目字段异常时退回按章号扫描
    else:
        number = _as_chapter_number(chapter)
    if not number:
        return None
    try:
        chapters = project_io.scan_chapters(project_dir)
    except Exception as e:  # 目录不可读等异常不应影响写作台其它内容
        logger.debug("新鲜度检测扫描章节失败: %s", e)
        return None
    for item in chapters:
        if item.get("number") == number:
            return item
    return None


def _file_mtime(path: Path) -> float | None:
    try:
        if not path.is_file():
            return None
        return path.stat().st_mtime
    except (OSError, ValueError):
        return None


def _load_digest_json(path: Path) -> dict[str, Any] | None:
    """读取原始 digest；缺失、损坏或不是 JSON 对象都返回 None。"""
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _sha256_text_file(path: Path) -> str | None:
    """按 digest 落盘时的口径（UTF-8 文本）计算正文指纹；读不到返回 None。"""
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def chapter_artifacts_stale(
    project_dir: Path | str | None,
    chapter: int | Mapping[str, Any],
) -> list[dict]:
    """返回本章可能过期的派生产物（固定顺序；没有则空列表）。

    ``chapter`` 可以是章号，也可以是 ``project_io.scan_chapters`` 的条目。
    只读，不抛异常给调用方。
    """
    if not project_dir:
        return []
    try:
        root = Path(project_dir)
    except (TypeError, ValueError):
        return []
    info = _resolve_chapter(root, chapter)
    if not info:
        return []

    number = int(info["number"])
    content_path = Path(info.get("content_path") or "")
    content_mtime = _file_mtime(content_path)
    if content_mtime is None:
        return []
    title = str(info.get("title") or "")

    stale: list[dict] = []

    # 1) digest：有指纹按指纹判定，没有可用指纹（或指纹暂时无法核验）退回 mtime。
    digest_file = digest_path(root, number)
    digest = _load_digest_json(digest_file)
    if digest is not None:
        fingerprint = digest.get("_content_hash")
        has_usable_hash = isinstance(fingerprint, str) and bool(fingerprint.strip())
        verified = False
        if has_usable_hash:
            current_hash = _sha256_text_file(content_path)
            if current_hash is not None:
                verified = True
                if fingerprint != current_hash:
                    stale.append(_artifact("digest", "章后抽取", digest_file, _REASON_HASH))
        if not verified:
            digest_mtime = _file_mtime(digest_file)
            if (
                digest_mtime is not None
                and content_mtime - digest_mtime > MTIME_TOLERANCE_SECONDS
            ):
                stale.append(_artifact("digest", "章后抽取", digest_file, _REASON_MTIME))

    # 2) 其它章级产物：只按 mtime（明确早于正文超过容差才算）。
    outline_path = info.get("outline_path") or project_io.chapter_outline_path(
        root, number, title
    )
    candidates = (
        ("summary", "概要", project_io.chapter_summary_path(root, number, title)),
        ("outline", "细纲", Path(outline_path)),
        ("quality_check", "质量检查", root / "review" / f"质量检查_第{number}章.md"),
        ("proofread", "校对报告", root / "review" / f"校对报告_第{number}章.md"),
    )
    for kind, label, path in candidates:
        artifact_mtime = _file_mtime(path)
        if artifact_mtime is None:
            continue
        if content_mtime - artifact_mtime > MTIME_TOLERANCE_SECONDS:
            stale.append(_artifact(kind, label, path, _REASON_MTIME))

    return stale
