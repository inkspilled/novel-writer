"""离屏验证后台解析、人工修订章节边界、创建项目与重新解析保护。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox

from src.novel_writer.ui.project.import_novel_dialog import ImportNovelDialog, PREVIEW_LIMIT
from src.novel_writer.models.project import Project


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def finish_worker(dialog):
    loop = QEventLoop()
    dialog._worker.finished.connect(loop.quit)
    QTimer.singleShot(10000, loop.quit)
    loop.exec()
    assert dialog._worker is None, "导入后台任务未按时结束"


def parse_into(dialog, source):
    dialog.path_edit.setText(str(source))
    dialog._parse()
    finish_worker(dialog)


def chapter_state(dialog):
    return [(chapter.title, chapter.content, chapter.source) for chapter in dialog.novel.chapters]


def chapter_list_texts(dialog):
    return [dialog.chapters.item(i).text() for i in range(dialog.chapters.count())]


def test_preview_reparse_and_create(tmp_path, qapp):
    source = tmp_path / "书.txt"
    source.write_text("第一章 开始\n他推开门。\n第二章 转折\n她笑了。", encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        dialog.path_edit.setText(str(source))
        dialog._parse()
        assert not dialog.create_button.isEnabled()
        dialog.reject()  # 后台线程运行时不能销毁窗口。
        assert dialog._worker is not None
        finish_worker(dialog)
        assert dialog.chapters.count() == 2
        assert "推开门" in dialog.preview.toPlainText()
        dialog.chapters.setCurrentRow(1)
        assert "她笑了" in dialog.preview.toPlainText()
        dialog.encoding.setCurrentIndex(1)
        assert not dialog.create_button.isEnabled()
        assert dialog.novel is None
        dialog._parse()
        finish_worker(dialog)
        dialog.title_edit.setText("自定义书名")
        dialog._create()
        finish_worker(dialog)
        assert dialog.result() == QDialog.DialogCode.Accepted
        loaded = Project.load(dialog.project_dir)
        assert loaded.title == "自定义书名"
        assert len(loaded.chapters) == 2
    finally:
        dialog.close()


def test_rename_current_chapter_via_dialog(tmp_path, monkeypatch, qapp):
    source = tmp_path / "书.txt"
    source.write_text("第一章 开始\n甲。\n第二章 转折\n乙。", encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        original_content = dialog.novel.chapters[0].content
        original_preview = dialog.preview.toPlainText()
        prompts = []

        def fake_get_text(parent, title, label, *args, **kwargs):
            prompts.append((title, kwargs.get("text")))
            return "  序章 · 新的开始  ", True

        monkeypatch.setattr(QInputDialog, "getText", fake_get_text)
        dialog.chapters.setCurrentRow(0)
        dialog.rename_button.click()

        assert prompts == [("重命名章节", "第一章 开始")]
        assert dialog.novel.chapters[0].title == "序章 · 新的开始"
        assert dialog.novel.chapters[0].content == original_content
        assert dialog.chapters.item(0).text() == (
            f"1. 序章 · 新的开始（{len(original_content):,}字）")
        assert dialog.chapters.item(1).text().startswith("2. 第二章 转折（")
        assert dialog.chapters.currentRow() == 0
        assert dialog.preview.toPlainText() == original_preview
        assert "人工修订" in dialog.status.text()
        assert dialog.create_button.isEnabled()
        assert dialog.restore_button.isEnabled()

        # 取消或空标题：不修改数据，也不丢弃已有修订。
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("取消标题", False))
        dialog.rename_button.click()
        assert dialog.novel.chapters[0].title == "序章 · 新的开始"
        warnings = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("   ", True))
        dialog.rename_button.click()
        assert dialog.novel.chapters[0].title == "序章 · 新的开始"
        assert warnings == [("无法重命名", "章节标题不能为空，未修改。")]
        assert dialog.create_button.isEnabled()
    finally:
        dialog.close()


def test_merge_current_with_next_updates_chapter_views(tmp_path, qapp):
    source = tmp_path / "书.txt"
    source.write_text(
        "第一章 启程\n甲甲。\n第二章 转折\n乙乙。\n第三章 终局\n丙丙。", encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        first, second, third = dialog.novel.chapters
        second.source = "second.xhtml"
        third.source = "third.xhtml"
        merged_content = second.content + "\n" + third.content
        expected_total = len(first.content) + len(merged_content)

        dialog.chapters.setCurrentRow(1)
        dialog.merge_button.click()

        assert chapter_state(dialog) == [
            (first.title, first.content, first.source),
            (second.title, merged_content, "second.xhtml"),
        ]
        assert dialog.chapters.count() == 2
        assert dialog.chapters.item(0).text() == f"1. {first.title}（{len(first.content):,}字）"
        assert dialog.chapters.item(1).text() == f"2. {second.title}（{len(merged_content):,}字）"
        assert dialog.chapters.currentRow() == 1
        assert dialog.preview.toPlainText() == merged_content
        assert f"共 2 章/段，约 {expected_total:,} 字。" in dialog.status.text()
        assert dialog.create_button.isEnabled()
        assert dialog.restore_button.isEnabled()
        assert not dialog.merge_button.isEnabled()  # 合并后的当前章已是最后一章。

        before = chapter_state(dialog)
        assert dialog._merge_with_next(1) is False
        assert chapter_state(dialog) == before
    finally:
        dialog.close()


def test_split_chapter_at_preview_cursor_updates_views(tmp_path, monkeypatch, qapp):
    source = tmp_path / "书.txt"
    source.write_text(
        "第一章 开端\n他推开门，看见雨。\n她笑了。\n风停了。", encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        chapter = dialog.novel.chapters[0]
        chapter.source = "chapter.xhtml"
        content = chapter.content
        position = content.index("她笑了")
        cursor = dialog.preview.textCursor()
        cursor.setPosition(position)
        dialog.preview.setTextCursor(cursor)
        prompts = []

        def fake_get_text(parent, title, label, *args, **kwargs):
            prompts.append((title, kwargs.get("text")))
            return "第一章 风雨之后", True

        monkeypatch.setattr(QInputDialog, "getText", fake_get_text)
        dialog.split_button.click()

        assert prompts == [("拆分章节", "第一章 开端（续）")]
        assert len(dialog.novel.chapters) == 2
        left, right = dialog.novel.chapters
        assert left.title == "第一章 开端"
        assert right.title == "第一章 风雨之后"
        assert left.content == content[:position]
        assert right.content == content[position:]
        assert left.content + right.content == content
        assert left.source == right.source == "chapter.xhtml"
        assert dialog.chapters.count() == 2
        assert dialog.chapters.item(0).text() == f"1. 第一章 开端（{len(left.content):,}字）"
        assert dialog.chapters.item(1).text() == f"2. 第一章 风雨之后（{len(right.content):,}字）"
        assert dialog.chapters.currentRow() == 0
        assert dialog.preview.toPlainText() == left.content
        assert f"共 2 章/段，约 {len(content):,} 字。" in dialog.status.text()
        assert dialog.create_button.isEnabled()
        assert dialog.restore_button.isEnabled()

        dialog.chapters.setCurrentRow(1)
        assert dialog.preview.toPlainText() == right.content
    finally:
        dialog.close()


def test_split_cursor_with_non_bmp_characters_uses_character_index(
        tmp_path, monkeypatch, qapp):
    source = tmp_path / "表情.txt"
    source.write_text("第一章 表情\n前😀后𠀀尾。", encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        content = dialog.novel.chapters[0].content
        # Qt 光标按 UTF-16 码元计数，😀 与 𠀀 各占两个码元，不能直接当 Python 下标。
        python_index = content.index("后")
        utf16_index = len(content[:python_index].encode("utf-16-le")) // 2
        assert utf16_index != python_index
        cursor = dialog.preview.textCursor()
        cursor.setPosition(utf16_index)
        dialog.preview.setTextCursor(cursor)
        assert dialog.preview.textCursor().position() == utf16_index

        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("后半", True))
        dialog.split_button.click()

        assert len(dialog.novel.chapters) == 2
        left, right = dialog.novel.chapters
        assert left.content == content[:python_index]
        assert right.content == content[python_index:]
        assert left.content + right.content == content
        assert right.title == "后半"
    finally:
        dialog.close()


def test_split_long_chapter_asks_for_full_text_position(tmp_path, monkeypatch, qapp):
    body = "甲" * (PREVIEW_LIMIT + 1500) + "乙" * 3500
    source = tmp_path / "长章.txt"
    source.write_text("第一章 长章\n" + body, encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        content = dialog.novel.chapters[0].content
        assert len(content) > PREVIEW_LIMIT
        preview_text = dialog.preview.toPlainText()
        assert preview_text.startswith(content[:PREVIEW_LIMIT])
        assert preview_text != content
        assert "20,000" in preview_text  # 预览带截断提示，不能把其中的光标位置当全文位置。
        cursor = dialog.preview.textCursor()
        cursor.setPosition(len(preview_text))
        dialog.preview.setTextCursor(cursor)
        target = PREVIEW_LIMIT + 1200
        int_requests = []
        title_prompts = []

        def fake_get_int(parent, title, label, value=0, minValue=0, maxValue=0,
                         *args, **kwargs):
            int_requests.append({"title": title, "label": label, "value": value,
                                 "min": minValue, "max": maxValue})
            return target, True

        def fake_get_text(parent, title, label, *args, **kwargs):
            title_prompts.append(kwargs.get("text"))
            return "", True  # 留空时采用默认标题。

        monkeypatch.setattr(QInputDialog, "getInt", fake_get_int)
        monkeypatch.setattr(QInputDialog, "getText", fake_get_text)
        dialog.split_button.click()

        assert len(int_requests) == 1
        assert int_requests[0]["min"] == 1
        assert int_requests[0]["max"] == len(content) - 1
        assert int_requests[0]["value"] == len(content) // 2
        assert "全文" in int_requests[0]["label"]
        assert title_prompts == ["第一章 长章（续）"]
        assert len(dialog.novel.chapters) == 2
        left, right = dialog.novel.chapters
        assert left.content == content[:target]
        assert right.content == content[target:]
        assert left.content + right.content == content
        assert left.title == "第一章 长章"
        assert right.title == "第一章 长章（续）"
        assert f"共 2 章/段，约 {len(content):,} 字。" in dialog.status.text()
        assert dialog.preview.toPlainText().startswith(content[:PREVIEW_LIMIT])
        assert dialog.create_button.isEnabled()

        dialog.chapters.setCurrentRow(1)
        assert dialog.preview.toPlainText() == right.content
    finally:
        dialog.close()


def test_invalid_cursor_split_warns_and_keeps_data(tmp_path, monkeypatch, qapp):
    source = tmp_path / "书.txt"
    source.write_text("第一章 孤章\n这段正文会被保留，不能因无效切分丢失。", encoding="utf-8")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    monkeypatch.setattr(
        QInputDialog, "getText",
        lambda *a, **k: pytest.fail("无效切分位置不应询问新章节标题"))
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        before_state = chapter_state(dialog)
        before_list = chapter_list_texts(dialog)
        before_status = dialog.status.text()
        before_preview = dialog.preview.toPlainText()
        length = len(dialog.novel.chapters[0].content)

        for bad_position in (0, length):
            cursor = dialog.preview.textCursor()
            cursor.setPosition(bad_position)
            dialog.preview.setTextCursor(cursor)
            dialog.split_button.click()

        assert len(warnings) == 2
        assert all(warning[0] == "无法拆分" for warning in warnings)
        assert dialog._split_chapter(0, 0) is False
        assert dialog._split_chapter(0, length) is False
        assert dialog._split_chapter(0, -1) is False
        assert chapter_state(dialog) == before_state
        assert chapter_list_texts(dialog) == before_list
        assert dialog.chapters.count() == 1
        assert dialog.chapters.currentRow() == 0
        assert dialog.status.text() == before_status
        assert dialog.preview.toPlainText() == before_preview
        assert not dialog._edited
        assert dialog.create_button.isEnabled()
    finally:
        dialog.close()


def test_invalid_full_text_position_for_long_chapter_is_rejected(
        tmp_path, monkeypatch, qapp):
    source = tmp_path / "长章.txt"
    source.write_text("第一章 长章\n" + "甲" * (PREVIEW_LIMIT + 100), encoding="utf-8")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1:]))
    monkeypatch.setattr(QInputDialog, "getInt", lambda *a, **k: (0, True))
    monkeypatch.setattr(
        QInputDialog, "getText",
        lambda *a, **k: pytest.fail("无效切分位置不应询问新章节标题"))
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        before = chapter_state(dialog)
        dialog.split_button.click()
        assert warnings and warnings[0][0] == "无法拆分"
        assert chapter_state(dialog) == before
        assert dialog.chapters.count() == 1
        assert not dialog._edited
        assert dialog.create_button.isEnabled()
    finally:
        dialog.close()


def test_restore_parsed_discards_edits_and_invalidation_clears_them(
        tmp_path, qapp):
    source = tmp_path / "书.txt"
    source.write_text(
        "第一章 启程\n甲甲。\n第二章 转折\n乙乙。\n第三章 终局\n丙丙。", encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)
        original_state = chapter_state(dialog)
        original_list = chapter_list_texts(dialog)
        original_status = dialog.status.text()
        assert not dialog.restore_button.isEnabled()

        dialog.chapters.setCurrentRow(1)
        assert dialog._rename_chapter(1, "人工标题") is True
        assert dialog._merge_with_next(1) is True
        assert dialog.restore_button.isEnabled()
        assert dialog.create_button.isEnabled()

        dialog.restore_button.click()
        assert chapter_state(dialog) == original_state
        assert chapter_list_texts(dialog) == original_list
        assert dialog.status.text() == original_status
        assert dialog.chapters.currentRow() == 1
        assert dialog.preview.toPlainText() == dialog.novel.chapters[1].content
        assert not dialog.restore_button.isEnabled()
        assert dialog.create_button.isEnabled()

        # 修改解析设置仍按既有行为立即失效，并把修订和恢复快照一并丢弃。
        assert dialog._rename_chapter(0, "再次修改") is True
        assert dialog.restore_button.isEnabled()
        dialog.encoding.setCurrentIndex(1)
        assert dialog.novel is None
        assert dialog._original_chapters is None
        assert dialog.chapters.count() == 0
        assert dialog.preview.toPlainText() == ""
        assert not dialog.create_button.isEnabled()
        assert not dialog.restore_button.isEnabled()
    finally:
        dialog.close()


def test_created_project_persists_revised_chapters(tmp_path, monkeypatch, qapp):
    source = tmp_path / "修订.txt"
    source.write_text(
        "第一章启程\n他推开门。\n第二章转折\n她笑了。\n第三章终局\n风停了。", encoding="utf-8")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        parse_into(dialog, source)

        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("开端", True))
        dialog.chapters.setCurrentRow(0)
        dialog.rename_button.click()

        dialog.chapters.setCurrentRow(1)
        chapter_two = dialog.novel.chapters[1]
        split_at = chapter_two.content.index("她笑了")
        cursor = dialog.preview.textCursor()
        cursor.setPosition(split_at)
        dialog.preview.setTextCursor(cursor)
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("转折之后", True))
        dialog.split_button.click()

        dialog.chapters.setCurrentRow(0)
        dialog.merge_button.click()
        assert [chapter.title for chapter in dialog.novel.chapters] == [
            "开端", "转折之后", "第三章终局"]
        expected = chapter_state(dialog)
        assert len(expected) == len(dialog.novel.chapters) == 3
        assert expected[0][1] == "第一章启程\n他推开门。\n第二章转折\n"
        assert dialog.chapters.currentRow() == 0
        assert dialog.create_button.isEnabled()

        dialog.title_edit.setText("修订后的书")
        dialog._create()
        finish_worker(dialog)
        assert dialog.result() == QDialog.DialogCode.Accepted

        loaded = Project.load(dialog.project_dir)
        assert loaded.title == "修订后的书"
        assert len(loaded.chapters) == len(expected) == 3
        for number, (chapter, (title, content, _source)) in enumerate(
                zip(loaded.chapters, expected), 1):
            assert chapter.number == number
            assert chapter.title == title
            assert chapter.content == content
    finally:
        dialog.close()


def test_parse_error_does_not_allow_creation(tmp_path, monkeypatch, qapp):
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    source = tmp_path / "空.txt"
    source.write_bytes(b"")
    dialog = ImportNovelDialog(tmp_path / "projects")
    try:
        dialog.path_edit.setText(str(source))
        dialog._parse()
        finish_worker(dialog)
        assert "失败" in dialog.status.text()
        assert not dialog.create_button.isEnabled()
        assert not (tmp_path / "projects").exists()
    finally:
        dialog.close()
