"""原著准备后原文再被修改时，旧概要/人物/素材应被标记为可能过期。"""
import asyncio
import json

import pytest

from src.novel_writer.core.novel_drama import prepare_novel, stale_prepared_chapters
from tests.test_novel_drama import FakeAnalysis, RAW, seed


def _records_dir(project_dir):
    return project_dir / "drama" / "novel_prep" / "chapters"


def test_unchanged_chapters_after_preparation_are_not_stale(tmp_path):
    store, chapters = seed(tmp_path)
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    assert stale_prepared_chapters(tmp_path, chapters) == []


def test_edited_chapter_is_reported_as_stale(tmp_path):
    store, chapters = seed(tmp_path)
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    chapters[0]["text"] = RAW + "玄德收剑入鞘。"
    assert stale_prepared_chapters(tmp_path, chapters) == [1]


def test_unprepared_chapters_are_never_stale(tmp_path):
    store, chapters = seed(tmp_path)
    chapters.append({"number": 2, "title": "第二回", "text": RAW + "第二回原文。"})
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis(), selected_numbers=[1]))
    chapters[1]["text"] += "修改尚未准备的章节。"
    chapters.append({"number": 3, "title": "第三回", "text": "从未准备过的新章。"})
    assert stale_prepared_chapters(tmp_path, chapters) == []


def test_corrupt_or_missing_records_are_ignored(tmp_path):
    store, chapters = seed(tmp_path)
    chapters.append({"number": 2, "title": "第二回", "text": RAW})
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    folder = _records_dir(tmp_path)
    chapters[0]["text"] += "修改一。"
    chapters[1]["text"] += "修改二。"

    (folder / "00001.json").write_text("{坏掉的 JSON", encoding="utf-8")
    (folder / "00002.json").write_text("[]", encoding="utf-8")
    assert stale_prepared_chapters(tmp_path, chapters) == []

    (folder / "00002.json").write_text(json.dumps({"number": 2}), encoding="utf-8")
    assert stale_prepared_chapters(tmp_path, chapters) == []

    (folder / "00002.json").write_text(
        json.dumps({"number": 2, "source_hash": "old-hash"}), encoding="utf-8",
    )
    assert stale_prepared_chapters(tmp_path, chapters) == [2]

    (folder / "00002.json").unlink()
    assert stale_prepared_chapters(tmp_path, chapters) == []
    assert stale_prepared_chapters(tmp_path / "missing-project", chapters) == []


def test_stale_numbers_are_sorted_and_deduplicated(tmp_path):
    store, chapters = seed(tmp_path)
    chapters.extend([
        {"number": 10, "title": "第十回", "text": RAW},
        {"number": 2, "title": "第二回", "text": RAW},
    ])
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    for chapter in chapters:
        chapter["text"] += "修改。"
    # 原顺序为 1、10、2，并故意重复第 2 章
    assert stale_prepared_chapters(tmp_path, [chapters[0], chapters[1], chapters[2], chapters[2]]) == [1, 2, 10]


def test_repreparing_after_edit_clears_staleness(tmp_path):
    store, chapters = seed(tmp_path)
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    chapters[0]["text"] = RAW + "玄德收剑入鞘。"
    assert stale_prepared_chapters(tmp_path, chapters) == [1]
    logs = []
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis(), log=logs.append))
    assert stale_prepared_chapters(tmp_path, chapters) == []
    assert not any("仍可能过期" in line for line in logs)


def test_partial_reprepare_logs_remaining_stale_chapters(tmp_path):
    store, chapters = seed(tmp_path)
    chapters.append({"number": 2, "title": "第二回", "text": RAW})
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))
    chapters[1]["text"] += "新增后文。"
    logs = []
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis(), selected_numbers=[1], log=logs.append))
    assert stale_prepared_chapters(tmp_path, chapters) == [2]
    assert any("第2章" in line and "过期" in line for line in logs)


def test_ui_warning_helper_mentions_stale_chapters():
    pytest.importorskip("PySide6")
    from src.novel_writer.ui.drama.drama_workspace import novel_prep_staleness_warning

    warning = novel_prep_staleness_warning([3, 1])
    assert "第 1、3 章" in warning
    assert "过期" in warning
    assert "原著准备" in warning
    assert novel_prep_staleness_warning([]) == ""


def test_preparation_dialog_shows_stale_warning_only_when_stale(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QDialog, QLabel
    from src.novel_writer.core.drama import DramaStore
    from src.novel_writer.models.project import Project
    from src.novel_writer.ui.drama.drama_workspace import DramaWorkspace

    project = Project(title="原著")
    project.set_project_dir(tmp_path)
    chapter = project.add_chapter("第一回")
    chapter.content = RAW
    project.save()
    store = DramaStore(tmp_path)
    store.ensure({"title": "原著"})
    chapters = [{"number": 1, "title": "第一回", "text": RAW}]
    asyncio.run(prepare_novel(store, chapters, FakeAnalysis()))

    seen = []

    def show_without_blocking(dialog):
        banner = dialog.findChild(QLabel, "novelPrepStaleWarning")
        seen.append(banner.text() if banner is not None else "")
        dialog.close()
        return 0

    monkeypatch.setattr(QDialog, "exec", show_without_blocking)
    workspace = DramaWorkspace()
    workspace.set_project(project)
    page = workspace.assets_page

    page._show_novel_preparation()
    assert seen[-1] == ""

    chapter.content = RAW + "玄德收剑入鞘。"
    page._show_novel_preparation()
    assert "第 1 章" in seen[-1] and "过期" in seen[-1]

    asyncio.run(prepare_novel(
        store, [{"number": 1, "title": "第一回", "text": chapter.content}], FakeAnalysis(),
    ))
    page._show_novel_preparation()
    assert seen[-1] == ""
    workspace.close()
