"""字数缓存回归：编辑正文不再逐键重扫全书，各刷新路径的字数口径保持一致。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.novel_writer.models.chapter import Chapter  # noqa: E402
from src.novel_writer.models.project import Project  # noqa: E402


def _expected(text: str) -> int:
    """旧实现口径：只去掉半角空格和换行；\\r、\\t 等照常计入。"""
    return len(text.replace(" ", "").replace("\n", ""))


def _make_project(tmp_path: Path, texts: list[str]) -> Project:
    project = Project(title="字数缓存测试")
    project.set_project_dir(tmp_path)
    for i, text in enumerate(texts, 1):
        chapter = project.add_chapter(f"测试章节{i}")
        chapter.content = text
    project.save()
    return project


class _CountingText(str):
    """统计 replace 调用次数，用来证明缓存命中时没有重新扫描正文。"""

    def __new__(cls, value: str):
        obj = super().__new__(cls, value)
        obj.replace_calls = 0
        return obj

    def replace(self, old: str, new: str, count: int = -1) -> str:
        self.replace_calls += 1
        return super().replace(old, new, count)


@pytest.mark.parametrize(
    "text",
    [
        "",
        " \n \n  ",
        "你好 世界\n第二行",
        "😀𠀀 非BMP😀\n",
        "第一行\r\n第二行\t空格 保留\r",
    ],
)
def test_word_count_matches_legacy_formula(text):
    chapter = Chapter(number=1, title="测试")
    chapter._content_cache = text
    expected = _expected(text)

    assert chapter.word_count() == expected  # 首次计算
    assert chapter.word_count() == expected  # 缓存命中结果不变


def test_non_bmp_counts_as_single_code_point():
    text = "😀𠀀"
    chapter = Chapter(number=1, title="测试")
    chapter._content_cache = text

    assert chapter.word_count() == 2
    assert chapter.word_count() == _expected(text)


def test_edit_cache_then_flush_updates_chapter_and_project_totals(tmp_path):
    texts = ["第一章 正文\n", "第二章 有 😀 和 𠀀\n", ""]
    project = _make_project(tmp_path, texts)
    expected = [_expected(t) for t in texts]
    assert [ch.word_count() for ch in project.chapters] == expected
    assert project.total_words() == sum(expected)

    chapter = project.chapters[1]
    typed = "编辑中的正文 含空格\n😀𠀀"
    typed_count = _expected(typed)

    # _on_content_changed 在防抖窗口内只写内存缓存；这里直接走同一条赋值路径
    chapter._content_cache = typed
    assert chapter.word_count() == typed_count
    assert project.total_words() == expected[0] + typed_count + expected[2]

    # 防抖到期 _flush_content_save 走 content setter 落盘，缓存仍保持一致
    chapter.content = typed
    assert chapter.word_count() == typed_count
    assert project.total_words() == expected[0] + typed_count + expected[2]
    assert Path(chapter._content_path).read_text(encoding="utf-8") == typed

    reloaded = Project.load(tmp_path)
    assert [ch.word_count() for ch in reloaded.chapters] == [expected[0], typed_count, expected[2]]
    assert reloaded.total_words() == expected[0] + typed_count + expected[2]


def test_clearing_content_cache_reloads_word_count_from_disk(tmp_path):
    project = _make_project(tmp_path, ["第一章 旧正文\n", "第二章 正文\n"])
    chapter = project.chapters[0]
    assert chapter.word_count() == _expected("第一章 旧正文\n")

    external = "外部改写的新正文 有空格\n😀"
    Path(chapter._content_path).write_text(external, encoding="utf-8")
    chapter._content_cache = None  # 与 _refresh_chapters 的失效方式一致

    assert chapter.word_count() == _expected(external)
    assert project.total_words() == _expected(external) + _expected("第二章 正文\n")


def test_repeated_changes_only_rescan_the_edited_chapter():
    first_text = "第一章 正文\n🙂"
    second_text = "第二章 正文\n有 空格"
    first = _CountingText(first_text)
    second = _CountingText(second_text)
    third = _CountingText("")
    project = Project(title="缓存验证")
    for i, text in enumerate((first, second, third), 1):
        chapter = Chapter(number=i, title=f"第{i}章")
        chapter._content_cache = text
        project.chapters.append(chapter)

    expected_total = _expected(first_text) + _expected(second_text)
    assert project.total_words() == expected_total
    calls = (first.replace_calls, second.replace_calls, third.replace_calls)
    assert calls == (1, 1, 1)  # 每章只在首次求字数时扫描一次

    # 同一内容重复取字数/汇总：全部命中缓存，不再扫描任何章节
    for _ in range(5):
        assert project.chapters[0].word_count() == _expected(first_text)
        assert project.total_words() == expected_total
    assert (first.replace_calls, second.replace_calls, third.replace_calls) == calls

    # 模拟连续击键：只有被编辑章重新计算，其余章保持 O(1) 缓存
    for i in range(1, 4):
        updated_text = "改过 " * i + "\n😀𠀀"
        updated = _CountingText(updated_text)
        project.chapters[0]._content_cache = updated
        assert updated.replace_calls == 0
        assert project.total_words() == _expected(updated_text) + _expected(second_text)
        assert updated.replace_calls == 1
        assert (second.replace_calls, third.replace_calls) == (1, 1)
    assert first.replace_calls == 1


def test_external_workflow_write_then_refresh_chapters(tmp_path):
    pytest.importorskip("PySide6")
    from src.novel_writer.ui.app_shell.project_mixin import ProjectMixin

    class SidebarStub:
        def __init__(self):
            self.chapters = None
            self.stats = None

        def load_chapters(self, chapters):
            self.chapters = chapters

        def update_stats(self, total_words, target_words, chapter_count):
            self.stats = (total_words, target_words, chapter_count)

    class EditorStub:
        _current_chapter = object()  # 有当前章时 _refresh_chapters 不自动选中

    class Harness(ProjectMixin):
        def __init__(self, project):
            self.project = project
            self.editor = EditorStub()
            self.sidebar = SidebarStub()

    texts = ["一 二\n", "旧的三 四\n", "五\n六"]
    project = _make_project(tmp_path, texts)
    assert project.total_words() == sum(_expected(t) for t in texts)

    target = project.chapters[1]
    external = "工作流写盘 新正文\n😀\n无空格"
    Path(target._content_path).write_text(external, encoding="utf-8")
    # 未刷新前仍是旧缓存（与既有正文缓存语义一致）
    assert target.word_count() == _expected(texts[1])

    harness = Harness(project)
    harness._refresh_chapters()

    expected_total = _expected(texts[0]) + _expected(external) + _expected(texts[2])
    assert project.chapters[1] is target
    assert target.word_count() == _expected(external)
    assert project.total_words() == expected_total
    assert harness.sidebar.stats == (expected_total, project.target_words, 3)


def test_editor_keystrokes_update_sidebar_without_rereading_other_chapters(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from src.novel_writer.ui.main_window import MainWindow

    assert QApplication.instance() is not None  # conftest 已创建会话级 QApplication

    texts = ["旧章一 正文\n", "旧章二 正文\n", "旧章三 正文\n"]
    project = _make_project(tmp_path, texts)
    old_total = sum(_expected(t) for t in texts)
    assert project.total_words() == old_total  # 预热各章字数缓存

    window = MainWindow()
    try:
        window.project = project
        window.sidebar.load_chapters(project.chapters)
        window.editor.load_chapter(project.chapters[0])

        # 击键期间若回读其他章，会立刻暴露为断言失败
        def fail_read(_path_str):
            raise AssertionError("击键不应回读其他章节正文")

        for other in project.chapters[1:]:
            other._read_file = fail_read

        typed = "新正文 有空格\n第二行 😀𠀀"
        typed_count = _expected(typed)
        expected_total = typed_count + _expected(texts[1]) + _expected(texts[2])
        window.editor.content_edit.setPlainText(typed)

        assert project.chapters[0].word_count() == typed_count
        assert project.total_words() == expected_total
        assert window._pending_chapter is project.chapters[0]
        assert window.sidebar.stats_label.text() == f"3章  {expected_total:,}字"
        # 防抖窗口内还没有写盘
        assert Path(project.chapters[0]._content_path).read_text(encoding="utf-8") == texts[0]

        # 切章会先 _flush_content_save 落盘，再装载下一章；数字保持一致
        window._on_chapter_selected(1)
        assert window._pending_chapter is None
        assert window.editor._current_chapter is project.chapters[1]
        assert Path(project.chapters[0]._content_path).read_text(encoding="utf-8") == typed
        assert project.chapters[0].word_count() == typed_count
        assert project.total_words() == expected_total
        assert window.sidebar.stats_label.text() == f"3章  {expected_total:,}字"
    finally:
        window._content_save_timer.stop()
        window._pending_chapter = None
        window.project = Project()  # 关闭时不再回写测试项目
        window.close()
