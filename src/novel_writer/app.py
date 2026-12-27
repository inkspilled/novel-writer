"""Novel Writer 应用入口。"""

import os
import sys
from pathlib import Path

# 禁用 shiboken 特性检查
os.environ['SHIBOKEN_DISABLE_FEATURE_IMPORT_CHECK'] = '1'

# PySide6 导入前：预导入 openai，避免 shiboken 拦截
# 这些导入用于预加载依赖，需保留；noqa 仅抑制未使用导入告警。
try:
    import anyio  # noqa: F401
    import httpx  # noqa: F401
    import openai  # noqa: F401
except ImportError:
    pass

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFont, QIcon

# PySide6 导入后：彻底禁用 shiboken 特性检查
try:
    import shibokensupport.feature as _feat
    _feat._mod_uses_pyside = lambda module: False
except (ImportError, AttributeError):
    pass

# 禁用 signature.loader 中的特性检查
try:
    import shibokensupport.signature.loader as _loader
    _loader.feature_imported = lambda *args, **kwargs: None
except (ImportError, AttributeError):
    pass

# monkey-patch inspect，防止任何残余的 getsource 调用卡死
import inspect as _inspect
_orig_gs = _inspect.getsource
def _safe_gs(obj):
    try:
        return _orig_gs(obj)
    except Exception:
        return ""
_inspect.getsource = _safe_gs

_orig_gsl = _inspect.getsourcelines
def _safe_gsl(obj):
    try:
        return _orig_gsl(obj)
    except Exception:
        return ([""], 0)
_inspect.getsourcelines = _safe_gsl

# 支持直接运行和模块导入两种方式
if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "novel_writer"

from novel_writer.core.logger import get_logger
from novel_writer.ui.shell.splash import SplashScreen, STARTUP_STAGES
from novel_writer.ui.main_window import MainWindow

logger = get_logger(__name__)

def main():
    logger.info("Novel Writer 启动中...")

    # Windows 任务栏图标必须设置 AppUserModelID，否则系统用默认图标
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Novel.Writer.App")
            logger.debug("已设置 Windows AppUserModelID")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName("Novel Writer")
    app.setOrganizationName("NovelWriter")

    # 全局：下拉框/数值框不响应滚轮（防止悬停误改值，学 smt-intelligent）
    from novel_writer.ui.common.filters import install_no_wheel_combo_filter
    install_no_wheel_combo_filter(app)

    # 应用图标（dock + 窗口标题栏 + Windows 任务栏）：
    # 统一走 app_config.LOGO_PATH（开发 = 项目根，打包 = _internal/）
    from novel_writer.core.app_config import LOGO_PATH
    icon_path = LOGO_PATH
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
        logger.debug("应用图标已加载: %s", icon_path)
    else:
        logger.warning("应用图标未找到: %s", icon_path)

    _font_name = "Microsoft YaHei" if sys.platform == "win32" else "PingFang SC"
    font = QFont(_font_name, 14)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    app.setFont(font)

    # 启动画面
    splash = SplashScreen()
    splash.show()
    splash.set_stage(STARTUP_STAGES[0][0], STARTUP_STAGES[0][1])
    app.processEvents()

    window = MainWindow()

    # 逐阶段推进进度条
    for text, frac in STARTUP_STAGES[1:]:
        splash.set_stage(text, frac)
        app.processEvents()

    splash.finish(window)
    logger.info("Novel Writer 已启动")

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
