"""封印后修订版本链（canon/revisions）。

封印章节的编辑不覆写原件：写入 chapters/versions/ 并更新索引 + 正典事件。
此前零直测——这是用户数据安全路径，索引丢失时的 mtime 兜底尤其值得锁住。
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from src.novel_writer.core.canon.events import CanonLog
from src.novel_writer.core.canon.revisions import (
    latest_revision,
    load_revision_index,
    write_revision,
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_write_revision_creates_file_index_and_canon_event(tmp_path):
    path = write_revision(tmp_path, 3, "修订后的正文", reason="润色修正")

    assert path.exists() and _read(path) == "修订后的正文"
    assert path.parent == tmp_path / "chapters" / "versions"
    # 文件名含内容 sha256 前 8 位，同内容同名不冲突
    digest = hashlib.sha256("修订后的正文".encode("utf-8")).hexdigest()
    assert path.name.startswith("3_") and f"_{digest[:8]}" in path.name

    index = load_revision_index(tmp_path)
    assert index == {"3": path.name}

    events = [e for e in CanonLog(tmp_path).for_chapter(3) if e.type == "chapter_revision"]
    assert len(events) == 1
    payload = events[0].payload
    assert payload["digest"] == digest
    assert payload["reason"] == "润色修正"
    assert payload["filename"] == path.name


def test_latest_revision_returns_indexed_newest(tmp_path):
    first = write_revision(tmp_path, 5, "第一版修订")
    second = write_revision(tmp_path, 5, "第二版修订")

    assert _read(first) == "第一版修订"
    latest = latest_revision(tmp_path, 5)
    assert latest is not None
    assert _read(latest) == "第二版修订"  # 索引指向最后一次
    assert load_revision_index(tmp_path)["5"] == second.name


def test_latest_revision_falls_back_to_mtime_when_index_lost(tmp_path):
    write_revision(tmp_path, 7, "旧版内容")
    write_revision(tmp_path, 7, "新版内容")

    index_path = tmp_path / "chapters" / "versions" / "index.json"
    index_path.unlink()

    latest = latest_revision(tmp_path, 7)
    assert latest is not None and _read(latest) == "新版内容"


def test_latest_revision_none_when_nothing_exists(tmp_path):
    assert latest_revision(tmp_path, 9) is None


def test_same_mtime_uses_creation_stamp_when_index_is_lost(tmp_path, monkeypatch):
    from types import SimpleNamespace
    stamps = iter((1796434533000000000, 1796434533000000001))
    monkeypatch.setattr("src.novel_writer.core.canon.revisions.time", SimpleNamespace(time_ns=lambda: next(stamps)))
    first = write_revision(tmp_path, 7, "旧版")
    second = write_revision(tmp_path, 7, "新版")
    for path in (first, second):
        os.utime(path, ns=(1700000000000000000, 1700000000000000000))
    (tmp_path / "chapters" / "versions" / "index.json").unlink()
    assert latest_revision(tmp_path, 7) == second


def test_explicit_index_with_missing_file_falls_back(tmp_path):
    """调用方传入的索引指向已删文件时，退回 mtime 兜底而不是返回坏路径。"""
    only = write_revision(tmp_path, 2, "唯一版本")
    # 手工构造指向不存在文件的索引
    stale = latest_revision(tmp_path, 2, index={"2": "2_9999999999999_deadbeef.txt"})
    assert stale is not None and stale.name == only.name
