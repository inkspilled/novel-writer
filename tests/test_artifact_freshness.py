"""章级派生产物新鲜度检测与写作台过期提示的回归测试。"""
from __future__ import annotations

import hashlib
import json
import os

import pytest

from src.novel_writer.core import project_io
from src.novel_writer.core.workflow.freshness import (
    MTIME_TOLERANCE_SECONDS,
    chapter_artifacts_stale,
)

BASE_TIME = 1_700_000_000.0
BODY_TIME = BASE_TIME + 100.0
TITLE = "起点"
BODY = "# 第1章 起点\n\n正文一。"
EDITED_BODY = "# 第1章 起点\n\n正文二，改过了。"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write(path, text, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _chapter(tmp_path, number=1, title=TITLE, content=BODY, mtime=BODY_TIME):
    return _write(tmp_path / "chapters" / f"{number}_{title}.txt", content, mtime)


def _summary(tmp_path, mtime=None, number=1, title=TITLE):
    return _write(
        tmp_path / "chapters" / f"{number}_{title}.summary.md",
        "# 概要\n\n正文一讲了起点。",
        mtime,
    )


def _digest(tmp_path, payload, mtime=None, number=1):
    path = tmp_path / "digest" / f"{number}.json"
    _write(path, json.dumps(payload, ensure_ascii=False), mtime)
    return path


def _by_kind(items):
    return {item["kind"]: item for item in items}


def test_no_artifacts_and_bad_chapter_inputs_are_not_stale(tmp_path):
    _chapter(tmp_path)
    assert chapter_artifacts_stale(tmp_path, 1) == []
    assert chapter_artifacts_stale(tmp_path, 99) == []
    assert chapter_artifacts_stale(tmp_path / "missing-project", 1) == []
    assert chapter_artifacts_stale(tmp_path, 0) == []
    assert chapter_artifacts_stale(tmp_path, "不是章号") == []
    assert chapter_artifacts_stale(tmp_path, {"number": 1, "content_path": None}) == []
    assert chapter_artifacts_stale(None, 1) == []


def test_digest_hash_mismatch_is_stale_even_when_digest_is_newer(tmp_path):
    body = _chapter(tmp_path)
    digest_file = _digest(
        tmp_path,
        {"summary": "旧", "_content_hash": _sha(BODY)},
        BODY_TIME + 50,
    )

    _chapter(tmp_path, content=EDITED_BODY, mtime=BODY_TIME)
    items = chapter_artifacts_stale(tmp_path, 1)
    assert [item["kind"] for item in items] == ["digest"]
    item = items[0]
    assert item == {
        "kind": "digest",
        "label": "章后抽取",
        "path": str(digest_file),
        "reason": "hash",
    }
    assert isinstance(item["path"], str)

    # 指纹对上后，即使 digest 的 mtime 远早于正文，也不该报过期
    _digest(
        tmp_path,
        {"summary": "新", "_content_hash": _sha(EDITED_BODY)},
        BODY_TIME - 100,
    )
    assert chapter_artifacts_stale(tmp_path, 1) == []
    assert body.exists()


def test_digest_without_usable_hash_falls_back_to_mtime(tmp_path):
    _chapter(tmp_path)
    digest_file = _digest(tmp_path, {"summary": "旧格式，没有指纹"}, BODY_TIME - 10)
    items = chapter_artifacts_stale(tmp_path, 1)
    assert [(i["kind"], i["reason"], i["path"]) for i in items] == [
        ("digest", "mtime", str(digest_file))
    ]

    # 空串 / null / 非字符串指纹都退回到 mtime，而不是拿它当字符串比较
    for payload in ({"_content_hash": ""}, {"_content_hash": None}, {"_content_hash": 123}):
        _digest(tmp_path, payload, BODY_TIME - 20)
        assert [i["reason"] for i in chapter_artifacts_stale(tmp_path, 1)] == ["mtime"]

    # 正好落在 1 秒容差边界内不算；与正文同刻 / 比正文新也不算
    _digest(tmp_path, {"summary": "旧格式"}, BODY_TIME - MTIME_TOLERANCE_SECONDS)
    assert chapter_artifacts_stale(tmp_path, 1) == []
    os.utime(digest_file, (BODY_TIME, BODY_TIME))
    assert chapter_artifacts_stale(tmp_path, 1) == []
    os.utime(digest_file, (BODY_TIME + 10, BODY_TIME + 10))
    assert chapter_artifacts_stale(tmp_path, 1) == []


def test_corrupt_or_non_dict_digest_is_ignored(tmp_path):
    _chapter(tmp_path)
    digest_file = tmp_path / "digest" / "1.json"
    _write(digest_file, "{坏掉的 JSON", BODY_TIME - 100)
    assert chapter_artifacts_stale(tmp_path, 1) == []

    _write(digest_file, "[]", BODY_TIME - 100)
    assert chapter_artifacts_stale(tmp_path, 1) == []

    digest_file.write_bytes(b"\xff\xfe\x00")
    os.utime(digest_file, (BODY_TIME - 100, BODY_TIME - 100))
    assert chapter_artifacts_stale(tmp_path, 1) == []

    # 损坏的 digest 只被忽略，其它产物仍能正常检测
    _summary(tmp_path, BODY_TIME - 100)
    assert [i["kind"] for i in chapter_artifacts_stale(tmp_path, 1)] == ["summary"]


@pytest.mark.parametrize(
    ("offset", "is_stale"),
    [
        (-MTIME_TOLERANCE_SECONDS - 5.0, True),
        (-MTIME_TOLERANCE_SECONDS - 0.01, True),
        (-MTIME_TOLERANCE_SECONDS, False),
        (-0.5, False),
        (0.0, False),
        (5.0, False),
    ],
)
def test_summary_uses_mtime_with_one_second_tolerance(tmp_path, offset, is_stale):
    _chapter(tmp_path)
    summary_file = _summary(tmp_path, BODY_TIME + offset)
    items = chapter_artifacts_stale(tmp_path, 1)
    if not is_stale:
        assert items == []
        return
    assert items == [
        {
            "kind": "summary",
            "label": "概要",
            "path": str(summary_file),
            "reason": "mtime",
        }
    ]


def test_missing_artifact_is_not_stale(tmp_path):
    _chapter(tmp_path)
    _summary(tmp_path, BODY_TIME + 10)
    # 概要存在但更新；细纲/质量检查/校对报告/digest 都不存在
    assert chapter_artifacts_stale(tmp_path, 1) == []


def test_all_kinds_are_reported_in_stable_order(tmp_path):
    _chapter(tmp_path)
    _summary(tmp_path, BODY_TIME - 10)
    _write(tmp_path / "chapters" / f"1_{TITLE}.outline.md", "# 细纲\n", BODY_TIME - 10)
    _write(tmp_path / "review" / "质量检查_第1章.md", "# 质量\n", BODY_TIME - 10)
    _write(tmp_path / "review" / "校对报告_第1章.md", "# 校对\n", BODY_TIME - 10)
    _digest(tmp_path, {"_content_hash": _sha("旧正文")}, BODY_TIME - 10)

    expected_kinds = ["digest", "summary", "outline", "quality_check", "proofread"]
    expected_labels = ["章后抽取", "概要", "细纲", "质量检查", "校对报告"]
    expected_reasons = ["hash", "mtime", "mtime", "mtime", "mtime"]

    first = chapter_artifacts_stale(tmp_path, 1)
    assert [item["kind"] for item in first] == expected_kinds
    assert [item["label"] for item in first] == expected_labels
    assert [item["reason"] for item in first] == expected_reasons
    assert chapter_artifacts_stale(tmp_path, 1) == first

    # 传入 scan_chapters 的章节条目与传章号等价
    info = project_io.scan_chapters(tmp_path)[0]
    assert chapter_artifacts_stale(tmp_path, info) == first


def test_sealed_chapter_compares_against_latest_revision(tmp_path):
    original = _chapter(tmp_path, content=BODY, mtime=BODY_TIME)
    versions = tmp_path / "chapters" / "versions"
    versions.mkdir(parents=True)
    latest = _write(versions / "1_1_abcd.txt", EDITED_BODY, BODY_TIME + 100)
    _write(versions / "index.json", json.dumps({"1": "1_1_abcd.txt"}))
    # 概要比原件新，但早于最新修订 10 秒 → 仍应判可能过期
    _summary(tmp_path, BODY_TIME + 50)
    # digest 指纹是对旧原件算的，与最新修订不一致
    _digest(tmp_path, {"_content_hash": _sha(BODY)}, BODY_TIME + 150)

    items = _by_kind(chapter_artifacts_stale(tmp_path, 1))
    assert items["digest"]["reason"] == "hash"
    assert items["summary"]["reason"] == "mtime"

    # 按最新修订重算后，两条都消除
    _digest(tmp_path, {"_content_hash": _sha(EDITED_BODY)}, BODY_TIME + 150)
    _summary(tmp_path, BODY_TIME + 150)
    assert chapter_artifacts_stale(tmp_path, 1) == []
    assert original.exists() and latest.exists()


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_freshness_warning_text_helper():
    pytest.importorskip("PySide6")
    from src.novel_writer.ui.editor.assist_page import chapter_freshness_warning

    assert chapter_freshness_warning([]) == ""
    text = chapter_freshness_warning([
        {"kind": "summary", "label": "概要"},
        {"kind": "quality_check", "label": "质量检查"},
        {"kind": "summary", "label": "概要"},
    ])
    assert "⚠" in text
    assert "概要、质量检查" in text
    assert "可能已过期" in text
    assert "请重跑章后步骤" in text


def test_assist_page_warning_follows_current_chapter_and_refresh(qapp, tmp_path):
    pytest.importorskip("PySide6")
    from src.novel_writer.ui.editor.assist_page import AssistPage

    _chapter(tmp_path)
    summary_file = _summary(tmp_path, BODY_TIME - 10)
    quality_file = _write(
        tmp_path / "review" / "质量检查_第1章.md", "# 质量\n\n旧报告", BODY_TIME - 10
    )
    # 第 2 章有正文但没有任何派生产物
    _chapter(
        tmp_path,
        number=2,
        title="新章",
        content="# 第2章 新章\n\n还没有派生内容。",
        mtime=BODY_TIME,
    )

    page = AssistPage()
    try:
        page.set_project_dir(tmp_path)
        qapp.processEvents()
        assert not page.freshness_warning.isVisibleTo(page)
        assert page.freshness_warning.text() == ""

        page.set_chapter(1, TITLE)
        qapp.processEvents()
        assert page.freshness_warning.isVisibleTo(page)
        warning = page.freshness_warning.text()
        assert "概要" in warning and "质量检查" in warning
        assert "可能已过期" in warning and "请重跑章后步骤" in warning

        # 原有资料展示逻辑不受影响，提示条保持可见
        page.select_key("summary")
        qapp.processEvents()
        assert "正文一讲了起点" in page.browser.toPlainText()
        assert page.freshness_warning.isVisibleTo(page)

        # 重跑产物（mtime 更新到正文之后）→ reload 后提示消失
        for path in (summary_file, quality_file):
            os.utime(path, (BODY_TIME + 20, BODY_TIME + 20))
        page.reload()
        qapp.processEvents()
        assert page.freshness_warning.text() == ""
        assert not page.freshness_warning.isVisibleTo(page)

        # 停留在「全书」子页时切章也要重算；第 2 章无产物 → 隐藏
        os.utime(summary_file, (BODY_TIME - 10, BODY_TIME - 10))
        page.select_key("memory")
        qapp.processEvents()
        assert page.freshness_warning.isVisibleTo(page)
        page.set_chapter(2, "新章")
        qapp.processEvents()
        assert page.freshness_warning.text() == ""
        assert not page.freshness_warning.isVisibleTo(page)

        # 切回第 1 章立即重新出现
        page.set_chapter(1, TITLE)
        qapp.processEvents()
        assert page.freshness_warning.isVisibleTo(page)

        # 换项目 / 清空项目后隐藏
        other = tmp_path / "other-project"
        other.mkdir()
        page.set_project_dir(other)
        qapp.processEvents()
        assert page.freshness_warning.text() == ""
        assert not page.freshness_warning.isVisibleTo(page)

        page.set_project_dir(tmp_path)
        page.set_chapter(1, TITLE)
        qapp.processEvents()
        assert page.freshness_warning.isVisibleTo(page)
        page.set_project_dir(None)
        qapp.processEvents()
        assert page.freshness_warning.text() == ""
        assert not page.freshness_warning.isVisibleTo(page)
    finally:
        page.close()
