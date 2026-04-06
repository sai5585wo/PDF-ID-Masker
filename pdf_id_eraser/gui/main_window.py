#!/usr/bin/env python3
"""
PDF身份证号码擦除工具 - PyQt6图形界面
"""

import sys
import os
import logging
import subprocess
import platform
from pathlib import Path
from typing import Optional, List

project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QFileDialog, QProgressBar, QTextEdit,
    QGroupBox, QMessageBox,
    QTableWidget, QTableWidgetItem, QHeaderView,
    QFrame, QListWidget, QAbstractItemView
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QObject
from PyQt6.QtGui import QFont, QColor, QDragEnterEvent, QDropEvent, QTextCharFormat

from pdf_id_eraser.core.pdf_processor import PDFProcessor
from pdf_id_eraser.utils.logger import setup_logger


# ---------------------------------------------------------------------------
# 实时日志桥接：将 logging 输出转发到 Qt 信号
# ---------------------------------------------------------------------------

class _LogSignalBridge(QObject):
    message = pyqtSignal(str, str)  # (text, level)


class GUILogHandler(logging.Handler):
    """logging.Handler → Qt signal，线程安全。"""

    def __init__(self, bridge: _LogSignalBridge):
        super().__init__()
        self._bridge = bridge
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))

    def emit(self, record: logging.LogRecord):
        try:
            msg = self.format(record)
            self._bridge.message.emit(msg, record.levelname)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 工作线程：逐文件处理
# ---------------------------------------------------------------------------

class MultiFileWorkerThread(QThread):
    """逐个处理多个 PDF 文件的工作线程。"""
    file_started = pyqtSignal(int, str)          # (index, filepath)
    file_finished = pyqtSignal(int, str, dict)   # (index, filepath, result)
    all_finished = pyqtSignal(list)               # [result, ...]
    error = pyqtSignal(str)

    def __init__(self, processor: PDFProcessor, file_paths: List[str], parent=None):
        super().__init__(parent)
        self.processor = processor
        self.file_paths = file_paths

    def run(self):
        results: List[dict] = []
        for idx, fpath in enumerate(self.file_paths):
            self.file_started.emit(idx, fpath)
            try:
                result = self.processor.process_file(
                    input_path=fpath, output_path=None, mask=True
                )
                results.append(result)
                self.file_finished.emit(idx, fpath, result)
            except Exception as e:
                err_result = {
                    'success': False, 'input_path': fpath,
                    'error': str(e), 'output_path': None
                }
                results.append(err_result)
                self.file_finished.emit(idx, fpath, err_result)
        self.all_finished.emit(results)


class DirWorkerThread(QThread):
    """处理整个目录的工作线程。"""
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, processor: PDFProcessor, input_dir: str, parent=None):
        super().__init__(parent)
        self.processor = processor
        self.input_dir = input_dir

    def run(self):
        try:
            result = self.processor.process_directory(
                input_dir=self.input_dir, output_dir=None,
                recursive=False, mask=True
            )
            self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------

class PDFIDEraserGUI(QMainWindow):
    """PDF身份证号码擦除工具主窗口"""

    def __init__(self):
        super().__init__()
        self.processor = None
        self.current_result = None
        self._last_output_path: Optional[str] = None
        self._selected_files: List[str] = []
        self._is_dir_mode = False
        self._log_bridge = _LogSignalBridge()
        self._log_bridge.message.connect(self._append_log)
        self.init_ui()

    # ======================================================================
    # UI 构建
    # ======================================================================

    def init_ui(self):
        self.setWindowTitle("PDF身份证号码擦除工具")
        self.setMinimumSize(900, 750)
        self.setAcceptDrops(True)

        font = QFont("PingFang SC", 10)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(12)

        # ========== 标题 ==========
        title_label = QLabel("PDF身份证号码擦除工具")
        title_label.setFont(QFont("PingFang SC", 16, QFont.Weight.Bold))
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        subtitle_label = QLabel("自动检测并脱敏PDF文件中的中国身份证号码")
        subtitle_label.setFont(font)
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle_label.setStyleSheet("color: #888;")

        main_layout.addWidget(title_label)
        main_layout.addWidget(subtitle_label)
        main_layout.addSpacing(4)

        # ========== 文件列表区域 ==========
        file_group = QGroupBox("待处理文件（支持拖放PDF文件或文件夹）")
        file_group_layout = QVBoxLayout()

        self.file_list_widget = QListWidget()
        self.file_list_widget.setFont(font)
        self.file_list_widget.setMinimumHeight(100)
        self.file_list_widget.setMaximumHeight(160)
        self.file_list_widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_list_widget.setStyleSheet("""
            QListWidget {
                border: 1px solid #ccc;
                border-radius: 4px;
                padding: 4px;
            }
            QListWidget::item { padding: 3px 6px; }
            QListWidget::item:selected { background-color: #cce5ff; color: #000; }
        """)
        file_group_layout.addWidget(self.file_list_widget)

        # 按钮行
        file_btn_layout = QHBoxLayout()

        self.add_files_btn = QPushButton("添加文件")
        self.add_files_btn.setFont(font)
        self.add_files_btn.setStyleSheet(self._flat_btn_style("#2196F3", "#1976D2"))
        self.add_files_btn.clicked.connect(self._add_files)

        self.add_dir_btn = QPushButton("添加目录")
        self.add_dir_btn.setFont(font)
        self.add_dir_btn.setStyleSheet(self._flat_btn_style("#FF9800", "#F57C00"))
        self.add_dir_btn.clicked.connect(self._add_directory)

        self.remove_selected_btn = QPushButton("移除选中")
        self.remove_selected_btn.setFont(font)
        self.remove_selected_btn.setStyleSheet(self._flat_btn_style("#757575", "#616161"))
        self.remove_selected_btn.clicked.connect(self._remove_selected)

        self.clear_list_btn = QPushButton("清空列表")
        self.clear_list_btn.setFont(font)
        self.clear_list_btn.setStyleSheet(self._flat_btn_style("#757575", "#616161"))
        self.clear_list_btn.clicked.connect(self._clear_file_list)

        self.file_count_label = QLabel("共 0 个文件")
        self.file_count_label.setFont(font)
        self.file_count_label.setStyleSheet("color: #666;")

        file_btn_layout.addWidget(self.add_files_btn)
        file_btn_layout.addWidget(self.add_dir_btn)
        file_btn_layout.addWidget(self.remove_selected_btn)
        file_btn_layout.addWidget(self.clear_list_btn)
        file_btn_layout.addStretch()
        file_btn_layout.addWidget(self.file_count_label)
        file_group_layout.addLayout(file_btn_layout)

        file_group.setLayout(file_group_layout)
        main_layout.addWidget(file_group)

        # ========== 操作按钮 ==========
        button_layout = QHBoxLayout()

        self.process_btn = QPushButton("开始处理")
        self.process_btn.setFont(QFont("PingFang SC", 11, QFont.Weight.Bold))
        self.process_btn.setMinimumHeight(45)
        self.process_btn.setStyleSheet("""
            QPushButton {
                background-color: #4CAF50; color: white;
                border-radius: 5px; padding: 10px 25px;
            }
            QPushButton:hover { background-color: #45a049; }
            QPushButton:disabled { background-color: #cccccc; }
        """)
        self.process_btn.clicked.connect(self._start_process)

        self.open_output_btn = QPushButton("输出目录")
        self.open_output_btn.setFont(QFont("PingFang SC", 11))
        self.open_output_btn.setMinimumHeight(45)
        self.open_output_btn.setStyleSheet("""
            QPushButton {
                background-color: #2196F3; color: white;
                border-radius: 5px; padding: 10px 25px;
            }
            QPushButton:hover { background-color: #1976D2; }
            QPushButton:disabled { background-color: #cccccc; color: #999; }
        """)
        self.open_output_btn.setEnabled(False)
        self.open_output_btn.clicked.connect(self._open_output_dir)

        self.clear_btn = QPushButton("清除结果")
        self.clear_btn.setFont(QFont("PingFang SC", 10))
        self.clear_btn.setMinimumHeight(45)
        self.clear_btn.setStyleSheet("""
            QPushButton {
                background-color: #757575; color: white;
                border-radius: 5px; padding: 10px 18px;
            }
            QPushButton:hover { background-color: #616161; }
        """)
        self.clear_btn.clicked.connect(self._clear_results)

        button_layout.addWidget(self.process_btn, 2)
        button_layout.addWidget(self.open_output_btn, 1)
        button_layout.addWidget(self.clear_btn, 1)
        main_layout.addLayout(button_layout)

        # ========== 进度条 ==========
        self.progress_bar = QProgressBar()
        self.progress_bar.setMinimumHeight(22)
        self.progress_bar.setVisible(False)
        self.progress_bar.setStyleSheet("""
            QProgressBar {
                border: 1px solid #ccc; border-radius: 4px;
                text-align: center; font-size: 12px;
            }
            QProgressBar::chunk {
                background-color: #4CAF50; border-radius: 3px;
            }
        """)
        main_layout.addWidget(self.progress_bar)

        # ========== 结果区域 ==========
        results_group = QGroupBox("处理结果")
        results_layout = QVBoxLayout()

        stats_layout = QHBoxLayout()
        self.stats_label = QLabel("等待处理...")
        self.stats_label.setFont(font)
        stats_layout.addWidget(self.stats_label)
        stats_layout.addStretch()
        results_layout.addLayout(stats_layout)

        self.results_table = QTableWidget()
        self.results_table.setFont(font)
        self.results_table.setColumnCount(4)
        self.results_table.setHorizontalHeaderLabels(["文件名", "检测数量", "处理状态", "输出文件"])
        self.results_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.results_table.setAlternatingRowColors(True)
        self.results_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.results_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        results_layout.addWidget(self.results_table)

        results_group.setLayout(results_layout)
        main_layout.addWidget(results_group)

        # ========== 处理日志（黑底终端风格） ==========
        log_label = QLabel("处理日志")
        log_label.setFont(font)
        main_layout.addWidget(log_label)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Menlo", 10))
        self.log_text.setMinimumHeight(170)
        self.log_text.setStyleSheet("""
            QTextEdit {
                background-color: #1e1e1e; color: #d4d4d4;
                border: 1px solid #333; border-radius: 4px; padding: 6px;
                selection-background-color: #264f78;
            }
        """)
        main_layout.addWidget(self.log_text)

        # ========== 状态栏 ==========
        self.statusBar().showMessage("就绪")

    @staticmethod
    def _flat_btn_style(bg: str, hover: str) -> str:
        return (
            f"QPushButton {{ background-color: {bg}; color: white; "
            f"border-radius: 4px; padding: 5px 14px; }}"
            f"QPushButton:hover {{ background-color: {hover}; }}"
        )

    # ======================================================================
    # 文件列表管理
    # ======================================================================

    def _add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择PDF文件（可多选）", "", "PDF文件 (*.pdf)"
        )
        if paths:
            self._append_file_paths(paths)

    def _add_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, "选择包含PDF的目录")
        if not dir_path:
            return
        pdfs = sorted(
            str(p) for p in Path(dir_path).glob("*.pdf")
        )
        if not pdfs:
            QMessageBox.information(self, "提示", f"该目录下没有找到PDF文件:\n{dir_path}")
            return
        self._append_file_paths(pdfs)

    def _append_file_paths(self, paths: List[str]):
        existing = set(self._selected_files)
        added = 0
        for p in paths:
            if p not in existing:
                self._selected_files.append(p)
                self.file_list_widget.addItem(os.path.basename(p) + "    " + p)
                existing.add(p)
                added += 1
        self._update_file_count()
        if added:
            self._log(f"已添加 {added} 个文件，当前共 {len(self._selected_files)} 个")

    def _remove_selected(self):
        rows = sorted(
            {idx.row() for idx in self.file_list_widget.selectedIndexes()},
            reverse=True
        )
        for r in rows:
            self.file_list_widget.takeItem(r)
            if r < len(self._selected_files):
                self._selected_files.pop(r)
        self._update_file_count()

    def _clear_file_list(self):
        self._selected_files.clear()
        self.file_list_widget.clear()
        self._update_file_count()

    def _update_file_count(self):
        n = len(self._selected_files)
        self.file_count_label.setText(f"共 {n} 个文件")

    # ======================================================================
    # 日志
    # ======================================================================

    def _append_log(self, text: str, level: str = "INFO"):
        color_map = {
            "DEBUG": "#888888", "INFO": "#d4d4d4",
            "WARNING": "#dcdcaa", "ERROR": "#f44747", "CRITICAL": "#f44747",
        }
        color = color_map.get(level, "#d4d4d4")
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        cursor = self.log_text.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(text + "\n", fmt)
        self.log_text.setTextCursor(cursor)
        self.log_text.verticalScrollBar().setValue(
            self.log_text.verticalScrollBar().maximum()
        )

    def _log(self, msg: str, level: str = "INFO"):
        self._append_log(msg, level)

    # ======================================================================
    # 拖放
    # ======================================================================

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        urls = event.mimeData().urls()
        if not urls:
            return
        pdf_files: List[str] = []
        for u in urls:
            path = u.toLocalFile()
            if os.path.isfile(path) and path.lower().endswith('.pdf'):
                pdf_files.append(path)
            elif os.path.isdir(path):
                pdf_files.extend(
                    sorted(str(p) for p in Path(path).glob("*.pdf"))
                )
        if pdf_files:
            self._append_file_paths(pdf_files)
        else:
            self._log("未找到PDF文件，请拖放PDF文件或含PDF的文件夹", "WARNING")

    # ======================================================================
    # 输出目录
    # ======================================================================

    def _open_output_dir(self):
        path = self._last_output_path
        if not path:
            QMessageBox.information(self, "提示", "尚无输出文件，请先处理。")
            return
        folder = os.path.dirname(path) if os.path.isfile(path) else path
        if not os.path.isdir(folder):
            QMessageBox.warning(self, "提示", f"目录不存在: {folder}")
            return
        system = platform.system()
        if system == "Darwin":
            subprocess.Popen(["open", folder])
        elif system == "Windows":
            os.startfile(folder)
        else:
            subprocess.Popen(["xdg-open", folder])

    # ======================================================================
    # 处理流程
    # ======================================================================

    def _start_process(self):
        if not self._selected_files:
            QMessageBox.warning(self, "警告", "请先添加PDF文件")
            return

        logger = setup_logger("gui", log_level="DEBUG")
        gui_handler = GUILogHandler(self._log_bridge)
        logger.addHandler(gui_handler)

        self.processor = PDFProcessor(config={}, logger=logger)

        self.results_table.setRowCount(0)
        self.log_text.clear()
        self.open_output_btn.setEnabled(False)
        self._last_output_path = None
        self.process_btn.setEnabled(False)
        self.add_files_btn.setEnabled(False)
        self.add_dir_btn.setEnabled(False)

        total = len(self._selected_files)
        self._log(f"开始批量处理，共 {total} 个文件")
        self._log("=" * 50)

        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat(f"0 / {total}")
        self.statusBar().showMessage(f"批量处理中 (0/{total})...")

        self.worker = MultiFileWorkerThread(
            self.processor, list(self._selected_files), self
        )
        self.worker.file_started.connect(self._on_file_started)
        self.worker.file_finished.connect(self._on_file_finished)
        self.worker.all_finished.connect(self._on_all_finished)
        self.worker.start()

    def _on_file_started(self, idx: int, filepath: str):
        total = len(self._selected_files)
        name = os.path.basename(filepath)
        self._log(f"[{idx + 1}/{total}] 处理中: {name}")
        self.statusBar().showMessage(f"处理中 ({idx + 1}/{total}): {name}")

        # 高亮文件列表中正在处理的项
        if idx < self.file_list_widget.count():
            self.file_list_widget.setCurrentRow(idx)

    def _on_file_finished(self, idx: int, filepath: str, result: dict):
        total = len(self._selected_files)
        name = os.path.basename(filepath)

        self.progress_bar.setValue(idx + 1)
        self.progress_bar.setFormat(f"{idx + 1} / {total}")

        self._add_result_row(result)

        if result.get('success'):
            det = result.get('detection_result', {})
            id_count = det.get('total_ids', 0)
            self._log(f"[{idx + 1}/{total}] 完成: {name} — 检测到 {id_count} 个身份证号")
            out = result.get('output_path')
            if out:
                self._last_output_path = out
        else:
            self._log(f"[{idx + 1}/{total}] 失败: {name} — {result.get('error', '未知错误')}", "ERROR")

    def _on_all_finished(self, results: list):
        self.progress_bar.setVisible(False)
        self.process_btn.setEnabled(True)
        self.add_files_btn.setEnabled(True)
        self.add_dir_btn.setEnabled(True)

        if self._last_output_path:
            self.open_output_btn.setEnabled(True)

        total = len(results)
        success = sum(1 for r in results if r.get('success'))
        total_ids = sum(
            r.get('detection_result', {}).get('total_ids', 0) for r in results
        )

        self.stats_label.setText(
            f"批量完成: {total} 个文件, {success} 个成功, 共检测到 {total_ids} 个身份证号码"
        )
        self.statusBar().showMessage("处理完成")

        self._log("=" * 50)
        self._log(f"全部完成: {success}/{total} 成功, 共 {total_ids} 个身份证号")
        if total - success > 0:
            self._log(f"  {total - success} 个文件处理失败", "WARNING")

    # ======================================================================
    # 结果表格
    # ======================================================================

    def _add_result_row(self, result: dict):
        row = self.results_table.rowCount()
        self.results_table.insertRow(row)

        input_path = result.get('input_path') or result.get('file_path', 'N/A')
        filename = os.path.basename(input_path)

        if 'detection_result' in result:
            id_count = result['detection_result'].get('total_ids', 0)
        else:
            id_count = 0

        status = "成功" if result.get('success', False) else "失败"
        output_path = result.get('output_path')

        self.results_table.setItem(row, 0, QTableWidgetItem(filename))
        self.results_table.setItem(row, 1, QTableWidgetItem(str(id_count)))
        self.results_table.setItem(row, 2, QTableWidgetItem(status))
        self.results_table.setItem(row, 3, QTableWidgetItem(str(output_path) if output_path else "-"))

        status_item = self.results_table.item(row, 2)
        if status == "成功":
            status_item.setForeground(QColor("#4CAF50"))
        else:
            status_item.setForeground(QColor("#f44747"))

        self.results_table.scrollToBottom()

    # ======================================================================
    # 其他
    # ======================================================================

    def _on_process_error(self, error_message: str):
        self.progress_bar.setVisible(False)
        self.process_btn.setEnabled(True)
        self.add_files_btn.setEnabled(True)
        self.add_dir_btn.setEnabled(True)
        self.statusBar().showMessage("处理出错")
        self._log(f"错误: {error_message}", "ERROR")
        QMessageBox.critical(self, "错误", f"处理过程中出错:\n{error_message}")

    def _clear_results(self):
        self.results_table.setRowCount(0)
        self.log_text.clear()
        self.stats_label.setText("等待处理...")
        self.progress_bar.setVisible(False)
        self.current_result = None
        self._last_output_path = None
        self.open_output_btn.setEnabled(False)
        self.statusBar().showMessage("就绪")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main():
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setApplicationName("PDF身份证号码擦除工具")

    window = PDFIDEraserGUI()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
