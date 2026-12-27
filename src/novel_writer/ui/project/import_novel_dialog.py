"""小说导入向导：后台解析、目录和正文预览、人工修订章节边界、确认创建项目。"""
import copy
from pathlib import Path

from PySide6.QtCore import QThread
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QVBoxLayout,
)

from ...core.novel_importer import ImportedChapter, create_imported_project, parse_novel


PREVIEW_LIMIT = 20000


class _ImportWorker(QThread):
    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = ""

    def run(self):
        try:
            self.result = self.operation()
        except Exception as exc:
            self.error = str(exc)


class ImportNovelDialog(QDialog):
    def __init__(self, projects_dir: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入小说 · TXT / EPUB")
        self.resize(780, 620)
        self.projects_dir = projects_dir
        self.project_dir = None
        self.novel = None
        self._original_chapters = None
        self._edited = False
        self._worker = None
        self._source = None
        layout = QVBoxLayout(self)
        hint = QLabel("选择小说 → 核对正文 → 进入短剧 → 原著准备 → 使用现有定妆、剧本与分镜功能")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setReadOnly(True)
        self.choose_button = QPushButton("选择文件…")
        self.choose_button.clicked.connect(self._choose_file)
        row.addWidget(self.path_edit, 1)
        row.addWidget(self.choose_button)
        layout.addLayout(row)
        form = QFormLayout()
        self.title_edit = QLineEdit()
        form.addRow("项目书名", self.title_edit)
        self.encoding = QComboBox()
        for label, codec in [("自动识别", "auto"), ("UTF-8", "utf-8-sig"),
                             ("GBK / GB18030", "gb18030"), ("Big5", "big5"),
                             ("UTF-16", "utf-16"), ("UTF-16 LE", "utf-16-le")]:
            self.encoding.addItem(label, codec)
        self.encoding.currentIndexChanged.connect(self._invalidate)
        form.addRow("TXT 编码", self.encoding)
        self.segment_size = QSpinBox()
        self.segment_size.setRange(500, 30000)
        self.segment_size.setValue(5000)
        self.segment_size.setSingleStep(500)
        self.segment_size.setSuffix(" 字左右（无章节标题时）")
        self.segment_size.valueChanged.connect(self._invalidate)
        form.addRow("自动分段", self.segment_size)
        layout.addLayout(form)
        self.parse_button = QPushButton("解析 / 重新解析")
        self.parse_button.clicked.connect(self._parse)
        layout.addWidget(self.parse_button)
        edit_row = QHBoxLayout()
        edit_row.addWidget(QLabel("修订章节："))
        self.rename_button = QPushButton("重命名当前章…")
        self.rename_button.setToolTip("修改当前选中章节的标题，不改变正文。")
        self.rename_button.clicked.connect(self._rename_current_chapter)
        self.merge_button = QPushButton("与下一章合并")
        self.merge_button.setToolTip("把下一章正文接到当前章末尾并以换行分隔，保留当前章标题。")
        self.merge_button.clicked.connect(self._merge_current_with_next)
        self.split_button = QPushButton("在光标处拆分…")
        self.split_button.setToolTip(
            "在右侧预览的光标位置把当前章拆成两章；超过 20,000 字时改为询问按全文计算的切分位置。")
        self.split_button.clicked.connect(self._split_current_chapter)
        self.restore_button = QPushButton("恢复解析结果")
        self.restore_button.setToolTip("丢弃人工修订，恢复本次解析得到的章节。")
        self.restore_button.clicked.connect(self._restore_parsed)
        edit_row.addWidget(self.rename_button)
        edit_row.addWidget(self.merge_button)
        edit_row.addWidget(self.split_button)
        edit_row.addStretch(1)
        edit_row.addWidget(self.restore_button)
        layout.addLayout(edit_row)
        splitter = QSplitter()
        self.chapters = QListWidget()
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.chapters.currentRowChanged.connect(self._preview)
        self.chapters.currentRowChanged.connect(self._sync_chapter_actions)
        splitter.addWidget(self.chapters)
        splitter.addWidget(self.preview)
        splitter.setSizes([260, 480])
        layout.addWidget(splitter, 1)
        self.status = QLabel("导入会保留原文件；进入短剧后运行「原著准备」，提取人物、场景与道具设定。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create_button = self.buttons.addButton("创建小说项目", QDialogButtonBox.ButtonRole.AcceptRole)
        self.create_button.setEnabled(False)
        self.buttons.accepted.connect(self._create)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._sync_chapter_actions()

    def _invalidate(self, *_):
        self.novel = None
        self._original_chapters = None
        self._edited = False
        self.chapters.clear()
        self.preview.clear()
        self.create_button.setEnabled(False)
        self.status.setText("设置已变化，请重新解析后核对。")
        self._sync_chapter_actions()

    def _choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择小说", "", "小说 (*.txt *.epub)")
        if path:
            self.path_edit.setText(path)
            self.encoding.setEnabled(Path(path).suffix.lower() == ".txt")
            self._parse()

    def _start(self, operation, creating=False):
        self._creating = creating
        for widget in (self.choose_button, self.parse_button, self.encoding,
                       self.segment_size, self.title_edit, self.buttons,
                       self.rename_button, self.merge_button, self.split_button,
                       self.restore_button):
            widget.setEnabled(False)
        self.status.setText("正在创建项目并保存原文件…" if creating else "正在解析小说…")
        self._worker = _ImportWorker(operation, self)
        self._worker.finished.connect(self._finished)
        self._worker.start()

    def _parse(self):
        if not self.path_edit.text():
            self._choose_file()
            return
        self._invalidate()
        self._source = Path(self.path_edit.text())
        codec, size = self.encoding.currentData(), self.segment_size.value()
        self._start(lambda: parse_novel(self._source, codec, size))

    def _finished(self):
        worker = self._worker
        # finished 发出时线程本地清理可能仍未结束，回收对象前等待完整退出。
        worker.wait()
        worker.operation = None
        self._worker = None
        for widget in (self.choose_button, self.parse_button, self.segment_size,
                       self.title_edit, self.buttons):
            widget.setEnabled(True)
        self.encoding.setEnabled(bool(self._source and self._source.suffix.lower() == ".txt"))
        self.create_button.setEnabled(self.novel is not None)
        if worker.error:
            self.status.setText(f"导入失败：{worker.error}")
            QMessageBox.warning(self, "导入失败", worker.error)
        elif self._creating:
            self.project_dir = worker.result
            self.accept()
        else:
            self.novel = worker.result
            self._original_chapters = [copy.copy(chapter) for chapter in self.novel.chapters]
            self._edited = False
            self.title_edit.setText(self.novel.title)
            self._refresh_chapter_views(selected_row=0)
            self.create_button.setEnabled(True)
        self._sync_chapter_actions()
        worker.deleteLater()

    def _preview(self, row):
        if self.novel and 0 <= row < len(self.novel.chapters):
            text = self.novel.chapters[row].content
            suffix = (f"\n（预览仅显示前 {PREVIEW_LIMIT:,} 字，导入保留全文）"
                      if len(text) > PREVIEW_LIMIT else "")
            self.preview.setPlainText(text[:PREVIEW_LIMIT] + suffix)

    # ── 章节边界人工修订：以下 helper 均不弹出模态窗口，便于直接测试 ──

    def _chapter_at(self, row):
        return (self.novel is not None and isinstance(row, int)
                and 0 <= row < len(self.novel.chapters))

    def _default_split_title(self, title):
        return f"{(title or '').strip() or '新章节'}（续）"

    @staticmethod
    def _codepoint_index_from_utf16(text, position):
        """把 Qt 的 UTF-16 码元光标位置换算为 Python 字符串下标；不在字符边界返回 None。"""
        if not isinstance(position, int) or position < 0:
            return None
        units = 0
        for index, char in enumerate(text):
            if units == position:
                return index
            units += 2 if ord(char) > 0xFFFF else 1
            if units > position:
                return None
        return len(text) if units == position else None

    def _sync_chapter_actions(self, *_):
        """编辑按钮只在有解析结果、且没有后台任务时可用。"""
        idle = self._worker is None and self.novel is not None
        row = self.chapters.currentRow()
        valid = idle and self._chapter_at(row)
        chapters = self.novel.chapters if self.novel is not None else []
        self.rename_button.setEnabled(bool(valid))
        self.merge_button.setEnabled(bool(valid) and row + 1 < len(chapters))
        self.split_button.setEnabled(
            bool(valid) and len(self.novel.chapters[row].content) >= 2)
        self.restore_button.setEnabled(
            bool(idle) and self._original_chapters is not None and self._edited)

    def _refresh_chapter_views(self, selected_row=None):
        """按 novel 重建章节列表，保留选中行并同步预览与字数状态。"""
        if selected_row is None:
            selected_row = self.chapters.currentRow()
        if self.novel is None:
            self.chapters.clear()
            self.preview.clear()
            self._sync_chapter_actions()
            return
        chapters = self.novel.chapters
        self.chapters.blockSignals(True)
        try:
            self.chapters.clear()
            for i, chapter in enumerate(chapters, 1):
                self.chapters.addItem(f"{i}. {chapter.title}（{len(chapter.content):,}字）")
            row = min(max(selected_row, 0), len(chapters) - 1) if chapters else -1
            if row >= 0:
                self.chapters.setCurrentRow(row)
        finally:
            self.chapters.blockSignals(False)
        if row >= 0:
            self._preview(row)
        else:
            self.preview.clear()
        self._update_status()
        self._sync_chapter_actions()

    def _update_status(self):
        total = sum(len(chapter.content) for chapter in self.novel.chapters)
        text = f"共 {len(self.novel.chapters)} 章/段，约 {total:,} 字。\n" + "\n".join(self.novel.warnings)
        if self._edited:
            text += "\n章节边界已人工修订，可继续调整；点击「恢复解析结果」可丢弃修订。"
        self.status.setText(text)

    def _rename_chapter(self, row, title):
        """把第 row 章改名为 title；标题为空或行无效时返回 False 且不改数据。"""
        if self._worker is not None or not self._chapter_at(row) or not isinstance(title, str):
            return False
        title = title.strip()
        if not title:
            return False
        chapter = self.novel.chapters[row]
        if title == chapter.title:
            return True
        chapters = list(self.novel.chapters)
        chapters[row] = ImportedChapter(title, chapter.content, chapter.source)
        self.novel.chapters = chapters
        self._edited = True
        self._refresh_chapter_views(selected_row=row)
        return True

    def _merge_with_next(self, row):
        """把第 row 章与下一章合并；没有下一章时返回 False 且不改数据。"""
        if self._worker is not None or not self._chapter_at(row):
            return False
        if row + 1 >= len(self.novel.chapters):
            return False
        first = self.novel.chapters[row]
        following = self.novel.chapters[row + 1]
        merged = ImportedChapter(first.title, first.content + "\n" + following.content, first.source)
        chapters = self.novel.chapters
        self.novel.chapters = [*chapters[:row], merged, *chapters[row + 2:]]
        self._edited = True
        self._refresh_chapter_views(selected_row=row)
        return True

    def _split_chapter(self, row, position, new_title=None):
        """按全文位置 position 把第 row 章拆成两章；位置无效时返回 False 且不改数据。

        position 是全文（不是截断预览）中的字符位置，前段为 content[:position]，
        后段为 content[position:]，两段拼接后与原文完全一致。
        """
        if self._worker is not None or not self._chapter_at(row):
            return False
        chapter = self.novel.chapters[row]
        content = chapter.content
        if not isinstance(position, int) or not 1 <= position < len(content):
            return False
        title = new_title.strip() if isinstance(new_title, str) else ""
        title = title or self._default_split_title(chapter.title)
        first = ImportedChapter(chapter.title, content[:position], chapter.source)
        second = ImportedChapter(title, content[position:], chapter.source)
        chapters = self.novel.chapters
        self.novel.chapters = [*chapters[:row], first, second, *chapters[row + 1:]]
        self._edited = True
        self._refresh_chapter_views(selected_row=row)
        return True

    def _restore_parsed(self):
        """丢弃人工修订，恢复本次解析得到的章节；不弹窗。"""
        if (self._worker is not None or self.novel is None
                or self._original_chapters is None):
            return False
        row = self.chapters.currentRow()
        self.novel.chapters = [copy.copy(chapter) for chapter in self._original_chapters]
        self._edited = False
        self._refresh_chapter_views(selected_row=row)
        return True

    def _rename_current_chapter(self):
        row = self.chapters.currentRow()
        if self._worker is not None or not self._chapter_at(row):
            return
        chapter = self.novel.chapters[row]
        title, ok = QInputDialog.getText(self, "重命名章节", "章节标题：", text=chapter.title)
        if not ok:
            return
        if not self._rename_chapter(row, title):
            QMessageBox.warning(self, "无法重命名", "章节标题不能为空，未修改。")

    def _merge_current_with_next(self):
        row = self.chapters.currentRow()
        if self._worker is not None or not self._chapter_at(row):
            return
        if not self._merge_with_next(row):
            QMessageBox.warning(self, "无法合并", "当前章节没有下一章可合并。")

    def _split_current_chapter(self):
        row = self.chapters.currentRow()
        if self._worker is not None or not self._chapter_at(row):
            return
        chapter = self.novel.chapters[row]
        content = chapter.content
        length = len(content)
        if length < 2:
            QMessageBox.warning(self, "无法拆分", "当前章节不足 2 个字，无法拆分。")
            return
        preview_text = self.preview.toPlainText()
        cursor_position = self.preview.textCursor().position()
        # 预览被截断时，光标位置只属于前 20,000 字的预览；控件改动过换行等字符时同理。
        # 这两种情况都不能把预览位置当作全文位置，改为让用户输入按全文计算的位置。
        if length > PREVIEW_LIMIT or preview_text != content:
            candidate = self._codepoint_index_from_utf16(preview_text, cursor_position)
            if candidate is not None and 1 <= candidate <= PREVIEW_LIMIT and candidate < length:
                default_position = candidate
            else:
                default_position = length // 2
            position, ok = QInputDialog.getInt(
                self, "拆分超长章节",
                f"本章共 {length:,} 字，预览只展示前 {PREVIEW_LIMIT:,} 字，"
                "不能直接把预览光标位置当作全文位置。\n"
                f"请输入按全文计算的切分位置（前段字数，1–{length - 1:,}）：",
                default_position, 1, length - 1,
            )
            if not ok:
                return
        else:
            # QTextCursor 以 UTF-16 码元计数，Python 字符串以码点计数；生僻字/表情会占两个码元。
            position = self._codepoint_index_from_utf16(content, cursor_position)
        if not isinstance(position, int) or not 1 <= position < length:
            QMessageBox.warning(
                self, "无法拆分",
                f"切分位置无效：需在正文第 1–{length - 1:,} 字之间（不能是开头或结尾），未修改章节。",
            )
            return
        default_title = self._default_split_title(chapter.title)
        new_title, ok = QInputDialog.getText(
            self, "拆分章节", "新章节标题（当前章保留原标题）：", text=default_title)
        if not ok:
            return
        if not self._split_chapter(row, position, new_title):
            QMessageBox.warning(self, "无法拆分", "切分位置无效或章节已变化，未修改章节。")

    def _create(self):
        if not self.novel:
            return
        title = self.title_edit.text().strip()
        if not title:
            QMessageBox.warning(self, "书名为空", "请填写项目书名。")
            return
        self._start(lambda: create_imported_project(self.novel, self._source,
                                                    self.projects_dir, title), creating=True)

    def reject(self):
        # 线程持有解析数据，避免关窗时销毁正在运行的 QThread。
        if self._worker is None:
            super().reject()

    def closeEvent(self, event):
        if self._worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)
