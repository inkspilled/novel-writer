"""主窗口离屏冒烟——把「静态扫描 + 启动验证」双重约定固化进测试套件。

背景：2026-10 与 2026-11 的两轮 UI 重构都靠「拉取后离屏实例化 MainWindow」
才暴露 import 断裂/卡片被 hide() 的问题（项目约定记忆）。这里把它变成
每次全量 pytest 都跑的常规检查，并锁住 UI 设计红线：智能体卡片/动画
（AgentPanel.office / OfficeScene）启动后不得被隐藏（b4eda66 回归）。
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_main_window_instantiates_offscreen(qapp):
    """MainWindow 无参实例化 + show() 不炸——UI 重构后的启动底线。"""
    from src.novel_writer.ui.main_window import MainWindow

    w = MainWindow()
    try:
        w.show()
        assert not w.isHidden()
    finally:
        w.close()


def test_agent_cards_not_hidden(qapp):
    """UI 设计红线：智能体卡片/动画（OfficeScene）启动后必须可见，禁止 hide()。"""
    from src.novel_writer.ui.agent.agent_dock import AgentDock
    from src.novel_writer.ui.agent.office_scene import OfficeScene
    from src.novel_writer.ui.main_window import MainWindow

    w = MainWindow()
    try:
        assert isinstance(w.agent_panel, AgentDock)
        assert isinstance(w.agent_panel.office, OfficeScene)
        w.show()
        assert not w.agent_panel.isHidden(), "智能体面板被隐藏（红线）"
        assert not w.agent_panel.office.isHidden(), "智能体卡片/动画被隐藏（红线）"
    finally:
        w.close()
