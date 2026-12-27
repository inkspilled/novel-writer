"""在测试会话中统一管理 Qt 生命周期，先释放控件再销毁应用。"""
import gc
import os
import importlib.util

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session", autouse=True)
def qt_application_lifetime():
    if importlib.util.find_spec("PySide6") is None:
        yield None
        return
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    # 信号闭包可能延长已关闭窗口的 Python 生命周期；不要让其跨过 Qt 析构。
    for widget in app.topLevelWidgets():
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    gc.collect()
