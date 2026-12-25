"""Read-only desktop viewer for STDF V4 files."""

import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QHeaderView, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QTableView,
    QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .fields import Field
from .index import RecordHeader
from .model import FileWorker, Progress, RecordTable


def _label(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class Viewer(QMainWindow):
    request_fields = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("STDF Viewer")
        self.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.ico"))))
        self.resize(1180, 720)
        self._thread: QThread | None = None
        self._worker: FileWorker | None = None
        self._progress: Progress | None = None
        self._target_row: int | None = None
        self._return_to: tuple[str, int] | None = None
        self._selected: RecordHeader | None = None
        self._items: dict[str, QTreeWidgetItem] = {}

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)
        toolbar = QHBoxLayout()
        self.open_button = QPushButton("Open STDF")
        self.open_button.setShortcut(QKeySequence.StandardKey.Open)
        self.open_button.setToolTip("Open an STDF file (Ctrl+O)")
        self.open_button.clicked.connect(self._choose_file)
        self.file_name = QLineEdit()
        self.file_name.setReadOnly(True)
        self.file_name.setPlaceholderText("Open a file to browse its records")
        self.file_name.setFrame(False)
        self.jump = QLineEdit()
        self.jump.setPlaceholderText("Record #")
        self.jump.setAccessibleName("Record number")
        self.jump.setMaximumWidth(105)
        self.jump.returnPressed.connect(self._go_to)
        self.go = QPushButton("Go")
        self.go.clicked.connect(self._go_to)
        self.addAction("Go to record", QKeySequence("Ctrl+G"), self._focus_jump)
        toolbar.addWidget(self.open_button)
        toolbar.addWidget(self.file_name, 1)
        toolbar.addWidget(_label("Read only"))
        toolbar.addSpacing(18)
        toolbar.addWidget(self.jump)
        toolbar.addWidget(self.go)
        layout.addLayout(toolbar)

        panes = QSplitter()
        self.types = QTreeWidget()
        self.types.setHeaderLabels(["Type", "Count"])
        self.types.setRootIsDecorated(False)
        self.types.setUniformRowHeights(True)
        self.types.setMinimumWidth(160)
        self.types.setColumnWidth(0, 85)
        self.types.currentItemChanged.connect(self._choose_type)
        panes.addWidget(self.types)

        self.model = RecordTable(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.verticalHeader().hide()
        for col, width in enumerate((85, 60, 78, 78, 140, 122, 72)):
            self.table.setColumnWidth(col, width)
        self.table.selectionModel().currentRowChanged.connect(self._show_record)
        self.model.dataChanged.connect(self._show_record)
        panes.addWidget(self.table)

        panel = QWidget()
        details = QVBoxLayout(panel)
        details.setContentsMargins(0, 0, 0, 0)
        self.title = _label("Record details")
        self.title.setStyleSheet("font-size: 15px; font-weight: 600")
        self.offset = _label("Select a record")
        self.context_button = QPushButton("Show in file")
        self.context_button.clicked.connect(self._toggle_context)
        self.fields = QTableWidget(0, 3)
        self.fields.setHorizontalHeaderLabels(["Field", "Type", "Value"])
        self.fields.setColumnWidth(0, 110)
        self.fields.setColumnWidth(1, 58)
        self.fields.verticalHeader().hide()
        self.fields.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.fields.currentCellChanged.connect(self._show_value)
        self.value = QPlainTextEdit()
        self.value.setReadOnly(True)
        self.value.setMaximumHeight(80)
        self.value.setPlaceholderText("Select a field to see or copy its full value")
        self.field_error = _label("")
        self.field_error.setWordWrap(True)
        self.field_error.hide()
        details.addWidget(self.title)
        details.addWidget(self.offset)
        details.addWidget(self.field_error)
        details.addWidget(self.fields)
        details.addWidget(self.value)
        details.addWidget(self.context_button)
        for view in (self.table, self.fields):
            view.setAlternatingRowColors(True)
            view.setShowGrid(False)
            view.setFrameShape(QFrame.Shape.NoFrame)
            view.verticalHeader().setDefaultSectionSize(26)
        self.fields.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        panes.addWidget(panel)
        panes.setSizes([185, 650, 315])
        panes.setStretchFactor(1, 1)
        layout.addWidget(panes, 1)

        footer = QHBoxLayout()
        self.status = _label("Ready")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(150)
        self.cancel = QPushButton("Cancel")
        footer.addWidget(self.status, 1)
        footer.addWidget(self.progress)
        footer.addWidget(self.cancel)
        layout.addLayout(footer)
        self.open_button.setStyleSheet(
            "QPushButton { background: #1756a1; color: white; border-radius: 4px; padding: 7px 14px; }"
            "QPushButton:hover { background: #246cc2; }"
        )
        self._set_busy(False)
        self._set_navigation(False)

    def _set_busy(self, busy: bool) -> None:
        self.cancel.setVisible(busy)
        self.progress.setVisible(busy)

    def _set_navigation(self, available: bool) -> None:
        self.jump.setEnabled(available)
        self.go.setEnabled(available)
        self.context_button.setEnabled(available and bool(self.model.kind or self._return_to))

    @Slot()
    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open STDF", "", "STDF files (*.std *.stdf)")
        if path:
            self.open_path(Path(path))

    def open_path(self, path: Path) -> None:
        self._stop_worker()
        self._progress = None
        self._return_to = None
        self._target_row = None
        self.types.clear()
        self._items.clear()
        self.model.reset_view()
        self._show_record()
        self._set_navigation(False)
        self.context_button.setText("Show in file")
        self.file_name.setText(path.name)
        self.file_name.setCursorPosition(0)
        self.setWindowTitle(f"{path.name} - STDF Viewer")
        self.jump.clear()
        self._set_busy(True)
        self.progress.setValue(0)
        self.status.setText("Opening file...")

        self._thread = QThread(self)
        worker = self._worker = FileWorker(path, self.model.revision)
        worker.moveToThread(self._thread)
        self._thread.started.connect(worker.start)
        self._thread.finished.connect(worker.close)
        self._thread.finished.connect(worker.deleteLater)
        self.cancel.clicked.connect(worker.cancel)
        self.model.request_page.connect(worker.load_page)
        self.model.filter_changed.connect(worker.filter_type)
        self.request_fields.connect(worker.load_fields)
        worker.page_ready.connect(self.model.accept_page)
        worker.fields_ready.connect(self._populate_fields)
        worker.progress.connect(self._update_progress)
        worker.failed.connect(self._failed)
        self._thread.start()

    def _stop_worker(self) -> None:
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
            self._thread.deleteLater()
            self._thread = None
            self._worker = None

    def closeEvent(self, event: QCloseEvent) -> None:
        self._stop_worker()
        super().closeEvent(event)

    @Slot(str)
    def _failed(self, message: str) -> None:
        if self.sender() is not self._worker:
            return
        self._stop_worker()
        self._set_busy(False)
        self._set_navigation(False)
        self.types.clear()
        self.model.reset_view()
        self._show_record()
        self.status.setText(f"Could not read file: {message}")

    @Slot(object)
    def _update_progress(self, update: Progress) -> None:
        if update.revision != self.model.revision:
            return
        self._progress = update
        self._set_busy(not (update.complete or update.cancelled or update.error))
        self.progress.setValue(update.percent)
        self._set_navigation(update.scanned > 0)
        for name, count in {"": update.scanned, **update.counts}.items():
            if name not in self._items:
                item = QTreeWidgetItem([name or "All"])
                item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self._items[name] = item
                self.types.addTopLevelItem(item)
            self._items[name].setText(1, f"{count:,}")
        if not self.types.currentItem():
            self.types.setCurrentItem(self._items[""])
        self.model.append_to(update.visible)
        if self._target_row is not None and self._target_row < update.visible:
            self._select_row(self._target_row)
            self._target_row = None
        elif not self.table.currentIndex().isValid() and update.visible:
            self._select_row(0)

        if update.error:
            state = f"{update.error}. Partial counts"
        elif update.complete:
            state = "Complete"
        elif update.cancelled:
            state = "Cancelled. Partial counts"
        else:
            state = "Indexing"
        if update.filtering:
            state += " | Filtering"
        self.status.setText(f"{state}  |  {update.scanned:,} records  |  {update.visible:,} shown")

    def _select_row(self, row: int) -> None:
        target = self.model.index(row, 0)
        self.table.setCurrentIndex(target)
        self.table.scrollTo(target, QAbstractItemView.ScrollHint.PositionAtCenter)

    @Slot()
    def _focus_jump(self) -> None:
        self.jump.setFocus()
        self.jump.selectAll()

    @Slot()
    def _go_to(self) -> None:
        if not self._progress:
            return
        text = self.jump.text().strip()
        if not text.isdecimal() or len(text) > 10 or not 1 <= int(text) <= self._progress.scanned:
            self.status.setText(f"Enter a record number from 1 to {self._progress.scanned:,}.")
            self._focus_jump()
            return
        row = int(text) - 1
        if self.model.kind:
            self._show_in_file(row)
        else:
            self._select_row(row)
        self.table.setFocus()

    @Slot()
    def _choose_type(self) -> None:
        item = self.types.currentItem()
        if not item:
            return
        kind = "" if item.text(0) == "All" else item.text(0)
        if kind != self.model.kind:
            self._return_to = None
            self._change_view(kind, 0)

    def _change_view(self, kind: str, target: int) -> None:
        self._target_row = target
        self.model.reset_view(kind)
        self.types.setCurrentItem(self._items[kind])
        self.context_button.setText(f"Back to {self._return_to[0]}" if self._return_to else "Show in file")
        self._show_record()

    def _show_in_file(self, row: int) -> None:
        self._return_to = (self.model.kind, max(0, self.table.currentIndex().row()))
        self._change_view("", row)

    @Slot()
    def _toggle_context(self) -> None:
        if self._return_to:
            kind, row = self._return_to
            self._return_to = None
            self._change_view(kind, row)
        elif self._selected:
            self._show_in_file(self._selected.number - 1)

    @Slot()
    def _show_record(self) -> None:
        row = self.model.row_at(self.table.currentIndex().row())
        header = row.header if row else None
        if self._selected == header:
            return
        self._selected = header
        self.fields.setRowCount(0)
        self.value.clear()
        self.field_error.hide()
        if header is None:
            self.title.setText("Record details")
            self.offset.setText("Select a record")
            return
        self.title.setText(f"{header.name}   #{header.number:,}")
        self.offset.setText(f"Byte offset: {header.offset:,}")
        self.request_fields.emit(header)

    @Slot(int, object, str)
    def _populate_fields(self, number: int, fields: list[Field], error: str) -> None:
        header = self._selected
        if self.sender() is not self._worker or header is None or number != header.number:
            return
        self.field_error.setText(error)
        self.field_error.setVisible(bool(error))
        rows = [Field("REC_LEN", "U2", header.rec_len), Field("REC_TYP", "U1", header.rec_typ),
                Field("REC_SUB", "U1", header.rec_sub), *fields]
        self.fields.setRowCount(len(rows))
        for row, field in enumerate(rows):
            for col, value in enumerate((field.name, field.data_type, field.text)):
                item = QTableWidgetItem(value)
                if field.value is None:
                    font = item.font()
                    font.setItalic(True)
                    item.setFont(font)
                self.fields.setItem(row, col, item)
        self.fields.scrollToTop()

    @Slot()
    def _show_value(self) -> None:
        item = self.fields.item(self.fields.currentRow(), 2)
        self.value.setPlainText(item.text() if item else "")


def main() -> int:
    app = QApplication(sys.argv)
    parser = argparse.ArgumentParser(description="Browse STDF records without editing the file.")
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args(app.arguments()[1:])
    window = Viewer()
    window.show()
    if args.file:
        window.open_path(args.file)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
