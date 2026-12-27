"""章级过期产物重算的后台线程。

线程里只跑 :func:`refresh_chapter_artifacts`，不碰任何 Qt 控件；日志、完成、
失败都通过信号回到主线程。每个实例在 :func:`_register_worker` 里做强引用，
内建 ``finished`` 之后才释放，避免 QThread 仍在 run() 时被 GC。
"""
from __future__ import annotations

import asyncio

from PySide6.QtCore import QThread, Signal

from ..common.workers import _register_worker
from ...core.logger import get_logger
from ...core.workflow.chapter_refresh import refresh_chapter_artifacts

logger = get_logger(__name__)

_FALLBACK_FAILURE = "重算失败：发生未预期的错误，请稍后重试。"
_CANCELLED_FAILURE = "重算已取消或中断，请稍后刷新确认。"


def _failure_message(exc: BaseException) -> str:
    """线程级异常转成简短的 UI 文案，不透出异常原文（可能含请求头/密钥）。"""
    if isinstance(exc, asyncio.CancelledError):
        return _CANCELLED_FAILURE
    return _FALLBACK_FAILURE


class ChapterRefreshThread(QThread):
    """后台执行本章过期产物重算，并把每一步日志发回主线程。"""

    log_message = Signal(str)
    refresh_done = Signal(object)  # RefreshOutcome
    refresh_failed = Signal(str)

    def __init__(self, project_dir, project_info, agents, chapter, kinds=None):
        super().__init__()
        self._project_dir = project_dir
        try:
            self._project_info = dict(project_info or {})
        except (TypeError, ValueError):
            self._project_info = project_info
        self._agents = agents
        self._chapter = chapter
        self._kinds = kinds
        self._loop: asyncio.AbstractEventLoop | None = None
        _register_worker(self)

    def _emit_log(self, message: str):
        try:
            self.log_message.emit(str(message))
        except RuntimeError:
            logger.debug("重算日志信号发送失败（窗口可能已关闭）", exc_info=True)

    def run(self):
        loop: asyncio.AbstractEventLoop | None = None
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            outcome = loop.run_until_complete(
                refresh_chapter_artifacts(
                    self._project_dir,
                    self._project_info,
                    self._agents,
                    self._chapter,
                    self._kinds,
                    log=self._emit_log,
                )
            )
        except BaseException as exc:
            # 含 CancelledError / KeyboardInterrupt：一律转成失败信号，不向线程外抛。
            logger.error("章级产物重算线程异常: %s", exc, exc_info=True)
            try:
                self.refresh_failed.emit(_failure_message(exc))
            except RuntimeError:
                logger.debug("重算失败信号发送失败（窗口可能已关闭）", exc_info=True)
        else:
            try:
                self.refresh_done.emit(outcome)
            except RuntimeError:
                logger.debug("重算完成信号发送失败（窗口可能已关闭）", exc_info=True)
        finally:
            self._loop = None
            if loop is not None:
                try:
                    if not loop.is_closed():
                        loop.run_until_complete(loop.shutdown_asyncgens())
                except BaseException:
                    logger.debug("重算事件循环异步收尾失败", exc_info=True)
                try:
                    asyncio.set_event_loop(None)
                except Exception:
                    logger.debug("清除线程事件循环引用失败", exc_info=True)
                try:
                    if not loop.is_closed():
                        loop.close()
                except Exception:
                    logger.debug("关闭重算事件循环失败", exc_info=True)
