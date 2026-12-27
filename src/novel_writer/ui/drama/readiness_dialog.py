"""制作环境检查与设置入口：默认离线检查，可显式触发只读的实际连接探测。"""
import copy

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView,
)
from ...core.app_config import load_config
from ...core.production_readiness import (
    DEFAULT_PROBE_TIMEOUT, ReadinessCheck, check_readiness, probe_readiness,
)


# 强引用运行中的探测线程，finished 后再释放，避免 QThread 被 GC 析构时仍在运行。
_ALIVE_PROBE_WORKERS: list[QThread] = []


def _register_probe_worker(worker: QThread) -> None:
    _ALIVE_PROBE_WORKERS.append(worker)

    def _release():
        try:
            _ALIVE_PROBE_WORKERS.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    worker.finished.connect(_release)


class _ProbeWorker(QThread):
    """后台执行实际连接探测，避免短超时网络请求卡住界面。"""

    completed = Signal(object)

    def __init__(self, config, timeout=DEFAULT_PROBE_TIMEOUT):
        super().__init__()
        self.config = config
        self.timeout = timeout
        _register_probe_worker(self)

    def run(self):
        try:
            results = probe_readiness(self.config, timeout=self.timeout)
        except Exception:
            # 不把异常文本（可能含请求细节或密钥）交给界面。
            results = [ReadinessCheck("probe_error", "实际连接测试", False,
                                      "实际连接测试异常中止；请检查服务配置、网络后重试。")]
        self.completed.emit(results)


class ReadinessDialog(QDialog):
    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        self._probe_worker = None
        self._probe_token = 0
        self._running_token = None
        self.setWindowTitle("制作环境检查")
        self.resize(860, 480)
        layout = QVBoxLayout(self)
        hint = QLabel(
            "默认只检查模型、图片、视频和后期工具的本地配置，不联网、不提交生成任务。"
            "点击「实际连接测试」才会以短超时只读探测服务（GET /models 或 /system_stats），"
            "不显示密钥，也不会提交生成任务。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["项目", "状态", "说明"])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(True)
        layout.addWidget(self.table, 1)
        self.probe_status = QLabel("尚未进行实际连接测试。")
        self.probe_status.setWordWrap(True)
        layout.addWidget(self.probe_status)
        buttons = QHBoxLayout()
        for text, method in (("模型设置", "_open_model_settings"), ("图片设置", "_open_image_settings"), ("视频设置", "_open_video_settings")):
            button = QPushButton(text)
            button.setEnabled(callable(getattr(host, method, None)))
            button.clicked.connect(lambda checked=False, name=method: self._settings(name))
            buttons.addWidget(button)
        buttons.addStretch()
        self.probe_button = QPushButton("实际连接测试")
        self.probe_button.clicked.connect(self._start_probe)
        buttons.addWidget(self.probe_button)
        refresh = QPushButton("重新检查")
        refresh.clicked.connect(self.refresh)
        buttons.addWidget(refresh)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.refresh()

    def _offline_checks(self):
        config = getattr(self.host, "config", None)
        return check_readiness(
            config if isinstance(config, dict) else load_config(),
            llm_ready=getattr(self.host, "llm", None) is not None,
        )

    def done(self, result):
        # 关闭窗口时不等待网络探测；断开界面回调，线程结束后由注册表释放。
        worker = self._probe_worker
        if worker is not None:
            try:
                worker.completed.disconnect(self._on_probe_finished)
            except (RuntimeError, TypeError):
                pass
        super().done(result)

    def _show_checks(self, checks):
        self.table.setRowCount(len(checks))
        for row, item in enumerate(checks):
            if item.ready:
                status = "通过"
            elif item.key.startswith("probe_"):
                status = "失败"
            else:
                status = "待配置"
            for col, value in enumerate((item.label, status, item.detail)):
                self.table.setItem(row, col, QTableWidgetItem(value))
        self.table.resizeRowsToContents()

    def _settings(self, name):
        getattr(self.host, name)()
        self.refresh()

    def refresh(self):
        # 配置可能已变更：让在途探测结果作废，并清掉旧的探测行。
        self._probe_token += 1
        self._show_checks(self._offline_checks())
        self.probe_status.setText("尚未进行实际连接测试。")

    def _start_probe(self):
        if self._probe_worker is not None:
            return
        config = getattr(self.host, "config", None)
        if not isinstance(config, dict):
            config = load_config()
        try:
            snapshot = copy.deepcopy(config)
        except Exception:
            snapshot = dict(config)
        self._probe_token += 1
        self._running_token = self._probe_token
        self._probe_worker = _ProbeWorker(snapshot, timeout=DEFAULT_PROBE_TIMEOUT)
        self._probe_worker.completed.connect(self._on_probe_finished)
        self.probe_button.setEnabled(False)
        self.probe_button.setText("正在测试…")
        self.probe_status.setText("正在实际连接测试：仅 GET /models 或 /system_stats，不提交生成任务……")
        self._probe_worker.start()

    def _on_probe_finished(self, results):
        self._probe_worker = None
        token = self._running_token
        self._running_token = None
        self.probe_button.setEnabled(True)
        self.probe_button.setText("实际连接测试")
        if token != self._probe_token:
            self.probe_status.setText("配置已刷新，旧的实际连接测试结果已忽略；请重新测试。")
            return
        checks = list(results) if isinstance(results, (list, tuple)) else []
        self._show_checks(self._offline_checks() + checks)
        if checks:
            passed = sum(1 for item in checks if item.ready)
            failed = len(checks) - passed
            self.probe_status.setText(
                f"实际连接测试完成：{passed} 项通过，{failed} 项失败。"
                "仅覆盖已配置的模型、OpenAI 兼容图片 API 与 ComfyUI（Seedance、Codex 未探测）；"
                "只验证连通性，未提交生成任务，也未验证模型能力。"
            )
        else:
            self.probe_status.setText(
                "没有可实际探测的服务：请先通过本地配置检查；Seedance、Codex 等不适用 HTTP 探测。"
            )
