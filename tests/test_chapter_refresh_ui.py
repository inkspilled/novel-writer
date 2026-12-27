"""写作台过期产物一键重算的离屏回归测试（不联网、不调用真实 LLM）。"""
from __future__ import annotations

import asyncio
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from src.novel_writer.core.workflow.chapter_refresh import RefreshOutcome  # noqa: E402
from src.novel_writer.models.project import Project  # noqa: E402

BASE_TIME = 1_700_000_000.0
BODY_TIME = BASE_TIME + 100.0
TITLE = "起点"
BODY = "# 第1章 起点\n\n正文一。"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _write(path, text, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _make_project(root, kinds=("quality_check",)):
    """正文比指定旧产物新，只生成需要的 kind（不碰 digest，避免任何模型调用）。"""
    _write(root / "chapters" / f"1_{TITLE}.txt", BODY, BODY_TIME)
    artifacts = {
        "summary": (
            root / "chapters" / f"1_{TITLE}.summary.md",
            "# 旧概要\n\n旧概要内容。\n",
        ),
        "outline": (
            root / "chapters" / f"1_{TITLE}.outline.md",
            "# 旧细纲\n\n旧细纲内容。\n",
        ),
        "quality_check": (
            root / "review" / "质量检查_第1章.md",
            "# 旧质量检查\n\n旧报告内容。\n",
        ),
        "proofread": (
            root / "review" / "校对报告_第1章.md",
            "# 旧校对报告\n\n旧校对内容。\n",
        ),
    }
    for kind in kinds:
        path, text = artifacts[kind]
        _write(path, text, BASE_TIME)
    return root


def _wait_until(qapp, predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def _run_thread(qapp, thread, timeout_ms=5000):
    loop = QEventLoop()
    finished: list[bool] = []
    timed_out: list[bool] = []
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: (timed_out.append(True), loop.quit()))
    thread.finished.connect(lambda: finished.append(True))
    thread.finished.connect(loop.quit)
    timer.start(timeout_ms)
    thread.start()
    if not finished:
        loop.exec()
    timer.stop()
    if not finished:
        qapp.processEvents()
    qapp.processEvents()
    assert finished and not timed_out, "后台线程未在超时内结束"


# ── AssistPage：提示条 / 按钮 / 进行中状态 ─────────────────────────────


def test_assist_page_refresh_button_and_busy_state(qapp, tmp_path):
    from src.novel_writer.ui.editor.assist_page import AssistPage

    _make_project(tmp_path, kinds=("quality_check", "summary"))
    page = AssistPage()
    emitted: list[int] = []
    page.refresh_stale_requested.connect(emitted.append)
    try:
        page.set_project_dir(tmp_path)
        page.set_chapter(1, TITLE)
        qapp.processEvents()

        assert page.freshness_bar.isVisibleTo(page)
        assert page.freshness_warning.isVisibleTo(page)
        warning = page.freshness_warning.text()
        assert "质量检查" in warning and "概要" in warning
        assert page.freshness_bar.isAncestorOf(page.refresh_stale_btn)
        assert page.refresh_stale_btn.isVisibleTo(page)
        assert page.refresh_stale_btn.isEnabled()
        assert "重算" in page.refresh_stale_btn.text()

        page.refresh_stale_btn.click()
        qapp.processEvents()
        assert emitted == [1]

        page.set_refresh_in_progress(True)
        qapp.processEvents()
        assert not page.refresh_stale_btn.isEnabled()
        assert page.refresh_stale_btn.text() == "正在重算…"
        assert page.freshness_warning.isVisibleTo(page)
        page.refresh_stale_btn.click()
        qapp.processEvents()
        assert emitted == [1]

        page.set_refresh_in_progress(False)
        qapp.processEvents()
        assert page.refresh_stale_btn.isEnabled()
        assert page.refresh_stale_btn.text() == "重算过期产物"

        # 产物更新到正文之后：整条 bar / label / button 都隐藏。
        for path in (
            tmp_path / "review" / "质量检查_第1章.md",
            tmp_path / "chapters" / f"1_{TITLE}.summary.md",
        ):
            os.utime(path, (BODY_TIME + 30, BODY_TIME + 30))
        page.reload()
        qapp.processEvents()
        assert page.freshness_warning.text() == ""
        assert not page.freshness_warning.isVisibleTo(page)
        assert not page.freshness_bar.isVisibleTo(page)
        assert not page.refresh_stale_btn.isVisibleTo(page)
    finally:
        page.close()


def test_assist_page_outline_only_keeps_warning_but_disables_refresh(qapp, tmp_path):
    from src.novel_writer.ui.editor.assist_page import AssistPage

    _make_project(tmp_path, kinds=("outline",))
    page = AssistPage()
    emitted: list[int] = []
    page.refresh_stale_requested.connect(emitted.append)
    try:
        page.set_project_dir(tmp_path)
        page.set_chapter(1, TITLE)
        qapp.processEvents()

        assert page.freshness_warning.isVisibleTo(page)
        assert "细纲" in page.freshness_warning.text()
        assert page.refresh_stale_btn.isVisibleTo(page)
        assert not page.refresh_stale_btn.isEnabled()
        assert "细纲" in page.refresh_stale_btn.toolTip()
        page.refresh_stale_btn.click()
        qapp.processEvents()
        assert emitted == []
    finally:
        page.close()


def test_assist_page_ignores_refresh_without_project_or_chapter(qapp, tmp_path):
    from src.novel_writer.ui.editor.assist_page import AssistPage

    _make_project(tmp_path, kinds=("quality_check",))
    page = AssistPage()
    emitted: list[int] = []
    page.refresh_stale_requested.connect(emitted.append)
    try:
        page._on_refresh_stale_clicked()
        assert emitted == []
        page.set_project_dir(tmp_path)  # 还没有选择章节
        page._on_refresh_stale_clicked()
        assert emitted == []
        page.set_chapter(0)
        page._on_refresh_stale_clicked()
        assert emitted == []
    finally:
        page.close()


def test_editor_panel_forwards_chapter_refresh_request(qapp, tmp_path):
    from src.novel_writer.ui.editor.editor_panel import EditorPanel

    _make_project(tmp_path, kinds=("summary",))
    panel = EditorPanel()
    requested: list[int] = []
    panel.chapter_refresh_requested.connect(requested.append)
    try:
        panel.assist_page.set_project_dir(tmp_path)
        panel.assist_page.set_chapter(1, TITLE)
        qapp.processEvents()
        panel.assist_page.refresh_stale_btn.click()
        qapp.processEvents()
        assert requested == [1]
    finally:
        panel.close()


def test_refresh_outcome_summary_uses_counts_skips_and_errors():
    from src.novel_writer.ui.app_shell.workflow_mixin import WorkflowMixin

    outcome = RefreshOutcome(
        chapter=2,
        requested=["digest", "outline"],
        refreshed=[],
        skipped=["outline"],
        errors={"digest": "第2章章后抽取重算失败：模拟模型错误"},
        remaining=["digest"],
    )
    status, lines, error_lines = WorkflowMixin._format_refresh_outcome(outcome)
    assert "第2章重算完成：成功 0 项、失败 1 项、跳过 1 项" in status
    assert any("已跳过：细纲" in line and "不自动重算" in line for line in lines)
    assert error_lines == ["第2章章后抽取重算失败：模拟模型错误"]

    mixed = RefreshOutcome(
        chapter=1,
        refreshed=["quality_check", "summary"],
        skipped=[],
        errors={},
        remaining=[],
    )
    status, lines, error_lines = WorkflowMixin._format_refresh_outcome(mixed)
    assert "成功 2 项、失败 0 项" in status
    summary = "\n".join(lines)
    assert "已重算：" in summary
    assert "质量检查" in summary and "概要" in summary
    assert error_lines == []


# ── ChapterRefreshThread：独立事件循环、成功/失败信号 ─────────────────────


def test_chapter_refresh_thread_emits_log_and_done(qapp, tmp_path, monkeypatch):
    from src.novel_writer.ui.workflow import refresh_thread as refresh_thread_module

    calls: dict = {}
    loops: list[asyncio.AbstractEventLoop] = []
    logs: list[str] = []
    done: list[RefreshOutcome] = []
    failed: list[str] = []

    async def fake_refresh(project_dir, project_info, agents, chapter, kinds=None, *, log=None):
        loops.append(asyncio.get_running_loop())
        calls.update(
            project_dir=project_dir,
            project_info=dict(project_info),
            agents=agents,
            chapter=chapter,
            kinds=kinds,
        )
        if log:
            log("开始重算质量检查")
            log("质量检查已重算，新鲜度校验通过")
        await asyncio.sleep(0)
        return RefreshOutcome(
            chapter=chapter,
            requested=["quality_check"],
            refreshed=["quality_check"],
            notes=["质量检查已重算，新鲜度校验通过"],
        )

    monkeypatch.setattr(refresh_thread_module, "refresh_chapter_artifacts", fake_refresh)
    agents = {"writer": object()}
    info = {"title": "测试书", "fast_model": ""}
    thread = refresh_thread_module.ChapterRefreshThread(
        tmp_path, info, agents, 1, kinds=["quality_check"]
    )
    thread.log_message.connect(logs.append)
    thread.refresh_done.connect(done.append)
    thread.refresh_failed.connect(failed.append)

    _run_thread(qapp, thread)

    assert calls["project_dir"] == tmp_path
    assert calls["project_info"] == info
    assert calls["agents"] is agents
    assert calls["chapter"] == 1
    assert calls["kinds"] == ["quality_check"]
    assert logs == ["开始重算质量检查", "质量检查已重算，新鲜度校验通过"]
    assert len(done) == 1
    assert isinstance(done[0], RefreshOutcome)
    assert done[0].ok is True
    assert done[0].refreshed == ["quality_check"]
    assert failed == []
    assert len(loops) == 1 and loops[0].is_closed()


@pytest.mark.parametrize(
    "error_factory",
    [lambda: RuntimeError("Authorization: sk-secret-token"), asyncio.CancelledError],
    ids=["exception", "cancelled"],
)
def test_chapter_refresh_thread_emits_safe_failed_signal(
    qapp, tmp_path, monkeypatch, error_factory
):
    from src.novel_writer.ui.workflow import refresh_thread as refresh_thread_module

    loops: list[asyncio.AbstractEventLoop] = []
    logs: list[str] = []
    done: list[object] = []
    failed: list[str] = []

    async def fake_boom(project_dir, project_info, agents, chapter, kinds=None, *, log=None):
        loops.append(asyncio.get_running_loop())
        if log:
            log("开始重算")
        await asyncio.sleep(0)
        raise error_factory()

    monkeypatch.setattr(refresh_thread_module, "refresh_chapter_artifacts", fake_boom)
    thread = refresh_thread_module.ChapterRefreshThread(tmp_path, {}, {}, 1)
    thread.log_message.connect(logs.append)
    thread.refresh_done.connect(done.append)
    thread.refresh_failed.connect(failed.append)

    _run_thread(qapp, thread)

    assert logs == ["开始重算"]
    assert done == []
    assert len(failed) == 1
    assert "重算" in failed[0]
    assert "\n" not in failed[0]
    assert "Traceback" not in failed[0]
    assert "sk-secret-token" not in failed[0]
    assert len(loops) == 1 and loops[0].is_closed()


# ── MainWindow：真实 quality_check-only 闭环 + 忙/取消保护 ───────────────


def _set_window_project(window, root):
    window.project = Project(
        title="测试书",
        genre="玄幻",
        style="平实",
        narrative_voice="平实",
        meme_level="少",
        theme="成长",
        target_chapters=10,
    )
    window.project.set_project_dir(root)
    window.agents = {}
    page = window.editor.assist_page
    page.set_project_dir(root)
    page.set_chapter(1, TITLE)


def test_main_window_refresh_flow_with_real_quality_check(qapp, tmp_path, monkeypatch):
    from src.novel_writer.ui.main_window import MainWindow

    _make_project(tmp_path, kinds=("quality_check",))
    report = tmp_path / "review" / "质量检查_第1章.md"
    old_report = report.read_text(encoding="utf-8")
    question_texts: list[str] = []

    def fake_question(parent, title, text, *args, **kwargs):
        question_texts.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(fake_question))
    window = MainWindow()
    try:
        _set_window_project(window, tmp_path)
        page = window.editor.assist_page
        qapp.processEvents()
        assert page.refresh_stale_btn.isEnabled()

        page.refresh_stale_btn.click()
        thread = window._refresh_thread
        assert thread is not None, "按钮信号应经 EditorPanel 接到 MainWindow 并启动线程"
        assert page._refresh_in_progress is True
        assert not page.refresh_stale_btn.isEnabled()

        assert _wait_until(
            qapp, lambda: window._refresh_thread is None, timeout=10.0
        ), "重算线程未在超时内收尾"
        qapp.processEvents()

        assert len(question_texts) == 1
        assert "质量检查" in question_texts[0]
        assert "备份" in question_texts[0] and "回滚" in question_texts[0]
        new_report = report.read_text(encoding="utf-8")
        assert new_report != old_report
        assert "质量检查报告" in new_report

        assert page._refresh_in_progress is False
        assert page.freshness_warning.text() == ""
        assert not page.freshness_bar.isVisibleTo(page)
        assert "重算过期产物" == page.refresh_stale_btn.text()

        log_text = window.agent_panel.workflow_bar._log_area.toPlainText()
        assert "重算完成" in log_text
        assert "成功 1 项" in log_text and "失败 0 项" in log_text
        assert "质量检查" in log_text
        assert "重算完成" in window.statusBar().currentMessage()
        assert not (tmp_path / "workflow.json").exists()
    finally:
        window.close()


def test_refresh_handler_cancel_busy_and_empty_guards(qapp, tmp_path, monkeypatch):
    from src.novel_writer.ui.main_window import MainWindow

    _make_project(tmp_path, kinds=("summary",))
    summary_path = tmp_path / "chapters" / f"1_{TITLE}.summary.md"
    old_summary = summary_path.read_bytes()
    prompts: list[str] = []

    def fake_question(parent, title, text, *args, **kwargs):
        prompts.append(text)
        return QMessageBox.StandardButton.No

    class RunningThread:
        def isRunning(self):
            return True

    monkeypatch.setattr(QMessageBox, "question", staticmethod(fake_question))
    window = MainWindow()
    try:
        _set_window_project(window, tmp_path)
        page = window.editor.assist_page
        qapp.processEvents()

        # 用户取消：不启动线程、不改旧文件；确认文案说明模型/token/备份/回滚。
        page.refresh_stale_btn.click()
        qapp.processEvents()
        assert window._refresh_thread is None
        assert len(prompts) == 1
        assert "概要" in prompts[0]
        assert "token" in prompts[0]
        assert "备份" in prompts[0] and "回滚" in prompts[0]
        assert summary_path.read_bytes() == old_summary

        # 主工作流在跑：不弹确认、不启动重算。
        window._wf_thread = RunningThread()
        window._refresh_stale_chapter(1)
        assert len(prompts) == 1
        assert window._refresh_thread is None
        assert "工作流正在运行" in window.statusBar().currentMessage()
        window._wf_thread = None

        # 已有重算线程在跑：不弹确认、不启动第二个。
        window._refresh_thread = RunningThread()
        window._refresh_stale_chapter(1)
        assert len(prompts) == 1
        assert "正在重算" in window.statusBar().currentMessage()

        # 重算进行中不允许启动主工作流（顶部忙保护）。
        window._workflow_start()
        assert "正在重算" in window.statusBar().currentMessage()
        window._refresh_thread = None

        # 重新确认后发现不再过期：不弹确认，刷新写作台后返回。
        os.utime(summary_path, (BODY_TIME + 60, BODY_TIME + 60))
        window._refresh_stale_chapter(1)
        assert len(prompts) == 1
        assert window._refresh_thread is None
        assert "没有过期" in window.statusBar().currentMessage()

        # 只有细纲过期：核心不会自动重算，不启动线程、不弹确认。
        outline_root = tmp_path / "outline-project"
        _make_project(outline_root, kinds=("outline",))
        window.project.set_project_dir(outline_root)
        page.set_project_dir(outline_root)
        page.set_chapter(1, TITLE)
        qapp.processEvents()
        assert not page.refresh_stale_btn.isEnabled()
        window._refresh_stale_chapter(1)
        assert len(prompts) == 1
        assert window._refresh_thread is None
        assert "细纲" in window.statusBar().currentMessage()
    finally:
        window.close()
