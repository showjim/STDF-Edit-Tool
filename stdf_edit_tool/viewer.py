"""Desktop viewer and text editor for STDF V4 files."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from threading import Event

from PySide6.QtCore import QMimeData, QModelIndex, QThread, Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QFileDialog, QHeaderView, QHBoxLayout,
    QLineEdit, QMainWindow, QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QTableView,
    QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from . import __version__
from .csv_dialog import CsvDialog
from .editor import EditBar
from .fields import Field, RecordRow
from .index import FILE_FILTER, RecordHeader
from .model import FileWorker, Progress, RecordTable
from .search import DUT_RECORDS, DutAttempt, Query
from .summary import FailureSummaryDialog
from .widgets import ReadOnlyTable, plain_label, style_table


_WINDOW_TITLE = f"STDF Viewer v{__version__}"

_RECORD_DESCRIPTIONS = {
    "FAR": "File Attributes Record\nIdentifies the CPU type and STDF version used to decode the file.",
    "ATR": "Audit Trail Record\nLogs when and how the file was modified.",
    "VUR": "Version Update Record\nLists the extensions to STDF V4 used in the file.",
    "MIR": "Master Information Record\nIdentifies the lot, tester and test program for the run.",
    "MRR": "Master Results Record\nRecords the finish time and final disposition of the run.",
    "PCR": "Part Count Record\nSummarizes part counts for one site or all sites.",
    "HBR": "Hardware Bin Record\nCounts parts sorted into a physical bin.",
    "SBR": "Software Bin Record\nCounts parts assigned to a logical bin.",
    "PMR": "Pin Map Record\nMaps a tester channel to physical and logical pin names.",
    "PGR": "Pin Group Record\nGroups a set of pins under one name.",
    "PLR": "Pin List Record\nDefines the operating mode and display radix for pins or pin groups.",
    "RDR": "Retest Data Record\nIdentifies the hardware bins selected for retest.",
    "SDR": "Site Description Record\nDescribes the test sites and equipment connected to a test head.",
    "PSR": "Pattern Sequence Record\nLists the pattern files and cycle ranges for a scan test.",
    "NMR": "Name Map Record\nMaps pin map indexes to ATPG signal names.",
    "CNR": "Scan Cell Name Record\nMaps a scan chain and bit position to a cell name.",
    "SSR": "Scan Structure Record\nLists the chains that make up a scan structure.",
    "CDR": "Chain Description Record\nDescribes a scan chain's length, pins and clocks.",
    "WIR": "Wafer Information Record\nMarks the start of testing for a wafer.",
    "WRR": "Wafer Results Record\nSummarizes part counts and results for a wafer.",
    "WCR": "Wafer Configuration Record\nDefines wafer dimensions, orientation and die coordinates.",
    "PIR": "Part Information Record\nMarks the start of testing for a part at a site.",
    "PRR": "Part Results Record\nRecords a part's test outcome, bin assignments and test time.",
    "TSR": "Test Synopsis Record\nSummarizes execution counts, failures and statistics for one test.",
    "PTR": "Parametric Test Record\nStores one measurement from a parametric test on a part.",
    "MPR": "Multiple-Result Parametric Record\nStores multiple measurements from one parametric test.",
    "FTR": "Functional Test Record\nReports the outcome and failure details of a functional test.",
    "STR": "Scan Test Record\nReports scan test results, including failing cycles and pins.",
    "BPS": "Begin Program Section Record\nMarks the start of a test program section.",
    "EPS": "End Program Section Record\nMarks the end of the current test program section.",
    "GDR": "Generic Data Record\nStores typed data that does not fit another record type.",
    "DTR": "Datalog Text Record\nStores a text message for the datalog.",
}


def _type_tooltip(name: str) -> str:
    if "/" in name:
        rec_typ, rec_sub = name.split("/")
        return f"Unrecognized record type\nREC_TYP: {rec_typ}, REC_SUB: {rec_sub}"
    return f"{name} \u2014 {_RECORD_DESCRIPTIONS[name]}"


def _record_table(model: RecordTable) -> QTableView:
    table = ReadOnlyTable()
    table.setModel(model)
    for col, width in enumerate((85, 60, 78, 78, 140, 122, 72)):
        table.setColumnWidth(col, width)
    table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
    return table


class DutDialog(QDialog):
    _COPY_LIMIT = 10_000
    lookup_requested = Signal(object, int)
    rows_requested = Signal(object, object, object)
    jump_requested = Signal(int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Show DUT")
        self.resize(840, 540)
        self._cancel = Event()
        self._numbers: Sequence[int] = ()
        layout = QVBoxLayout(self)
        self.summary = plain_label()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.model = RecordTable(self)
        self.model.request_page.connect(self._request_page)
        self.table = _record_table(self.model)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.doubleClicked.connect(self._jump)
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.status = plain_label()
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.copy_button = QPushButton("Copy rows")
        self.copy_button.clicked.connect(self._copy_rows)
        copy_action = self.addAction("Copy rows", self._copy_rows)
        copy_action.setShortcuts(QKeySequence.StandardKey.Copy)
        self.file_button = QPushButton("Show in file")
        self.file_button.clicked.connect(lambda: self._jump(self.table.currentIndex()))
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        for button in (self.copy_button, self.file_button, self.close_button):
            button.setAutoDefault(False)
            footer.addWidget(button)
        layout.addLayout(footer)
        self.finished.connect(self._clear)

    def bind(self, worker: FileWorker) -> None:
        self.lookup_requested.connect(worker.locate_dut)
        self.rows_requested.connect(worker.load_dut_rows)
        worker.dut_found.connect(self._found)
        worker.dut_page_ready.connect(self._page_ready)
        worker.dut_copy_ready.connect(self._copied)
        worker.dut_error.connect(self._failed)

    def inspect(self, number: int) -> None:
        self._cancel = Event()
        self.summary.setText(f"Finding the attempt containing record #{number:,}...")
        self.status.clear()
        self.copy_button.setEnabled(False)
        self.file_button.setEnabled(False)
        self.close_button.setText("Cancel")
        self.open()
        self.lookup_requested.emit(self._cancel, number)

    @Slot()
    def _clear(self) -> None:
        self._cancel.set()
        self._numbers = ()
        self.model.reset_view()

    @Slot(object, object)
    def _found(self, cancel: Event, attempt: DutAttempt) -> None:
        if cancel is not self._cancel or cancel.is_set():
            return
        self._numbers = attempt.numbers
        prr = attempt.result
        xy = ""
        if attempt.coordinates:
            x, y = attempt.coordinates
            xy = f"  |  X/Y: {x}, {y}"
        count = len(self._numbers) - 2
        logged = f"Test records: {count:,}" if count else "No test records logged"
        self.summary.setText(
            f"PIR #{self._numbers[0]:,} to PRR #{self._numbers[-1]:,}  |  Head/Site: {prr.head_site}"
            f"  |  PART_ID: {prr.description or 'Not stored'}{xy}\n"
            f"PRR: {prr.status or 'Unknown'}  |  {prr.result or 'Bins: Not stored'}  |  {logged}"
        )
        self.model.append_to(len(self._numbers))
        target = self.model.index(attempt.selected_row, 0)
        self.table.setCurrentIndex(target)
        self.table.scrollTo(target, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.table.setFocus()
        self.status.setText(attempt.warning or "Copy selected rows with Ctrl+C or Ctrl+Insert.")
        self.copy_button.setEnabled(True)
        self.file_button.setEnabled(True)
        self.close_button.setText("Close")

    @Slot(int, int, int)
    def _request_page(self, revision: int, start: int, count: int) -> None:
        if revision == self.model.revision:
            self.rows_requested.emit(self._cancel, start, self._numbers[start:start + count])

    @Slot(object, int, object)
    def _page_ready(self, cancel: Event, start: int, rows: list[RecordRow]) -> None:
        if cancel is self._cancel and not cancel.is_set():
            self.model.accept_page(self.model.revision, start, rows)

    @Slot()
    def _copy_rows(self) -> None:
        if not self.copy_button.isEnabled():
            return
        selection = self.table.selectionModel().selection()
        if not selection:
            self.status.setText("Select rows to copy.")
            return
        if sum(span.height() for span in selection) > self._COPY_LIMIT:
            self.status.setText(f"Select at most {self._COPY_LIMIT:,} rows. Nothing copied.")
            return
        numbers = sorted(self._numbers[row] for span in selection for row in range(span.top(), span.bottom() + 1))
        self.copy_button.setEnabled(False)
        self.status.setText("Copying selected rows...")
        self.rows_requested.emit(self._cancel, None, numbers)

    @Slot(object, str, str, int)
    def _copied(self, cancel: Event, text: str, table: str, count: int) -> None:
        if cancel is self._cancel and not cancel.is_set():
            data = QMimeData()
            data.setText(text)
            data.setHtml(table)
            QApplication.clipboard().setMimeData(data)
            self.status.setText(f"Copied {count:,} row{'s' if count != 1 else ''}.")
            self.copy_button.setEnabled(True)

    @Slot(object, str)
    def _failed(self, cancel: Event, message: str) -> None:
        if cancel is self._cancel and not cancel.is_set():
            self._clear()
            self.summary.setText(f"Cannot show DUT: {message}")
            self.status.clear()
            self.copy_button.setEnabled(False)
            self.file_button.setEnabled(False)
            self.close_button.setText("Close")

    @Slot(QModelIndex)
    def _jump(self, index: QModelIndex) -> None:
        if index.isValid():
            number = self._numbers[index.row()]
            self.accept()
            self.jump_requested.emit(number)


class SearchBar(QWidget):
    apply = Signal()
    clear = Signal()
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        def box(label: str, width: int = 0) -> QLineEdit:
            edit = QLineEdit()
            edit.setAccessibleName(label)
            edit.setPlaceholderText(label)
            edit.setToolTip(label)
            if width:
                edit.setFixedWidth(width)
            edit.returnPressed.connect(self.apply)
            edit.textChanged.connect(self.changed)
            layout.addWidget(edit)
            return edit

        self.text = box("Search values (Ctrl+F)")
        self.text.setClearButtonEnabled(True)
        self.include_names = QCheckBox("Include field names")
        self.include_names.toggled.connect(self.changed)
        layout.addWidget(self.include_names)
        self.test = box("Test #", 100)
        self.head = box("Head", 55)
        self.site = box("Site", 55)
        self.part = box("Part ID", 115)
        self.hard_bin = box("Hard bin", 73)
        self.soft_bin = box("Soft bin", 73)
        self.failures = QCheckBox("Failures only")
        self.failures.toggled.connect(self.changed)
        layout.addWidget(self.failures)
        find = QPushButton("Find")
        find.clicked.connect(self.apply)
        layout.addWidget(find)
        clear = QPushButton("Clear")
        clear.clicked.connect(self.clear)
        layout.addWidget(clear)

    def query(self, kind: str, *, focus_errors: bool = True) -> Query:
        def number(edit: QLineEdit, maximum: int) -> int | None:
            text = edit.text().strip()
            if not text:
                return None
            if not text.isdecimal() or len(text) > 10 or int(text) > maximum:
                if focus_errors:
                    edit.setFocus()
                    edit.selectAll()
                raise ValueError(f"Enter {edit.placeholderText()} from 0 to {maximum}.")
            return int(text)

        return Query(
            kind=kind, text=self.text.text().strip(), test=number(self.test, 4294967295),
            head=number(self.head, 255), site=number(self.site, 255),
            part_id=self.part.text().strip(), hard_bin=number(self.hard_bin, 65534),
            soft_bin=number(self.soft_bin, 65534), failures=self.failures.isChecked(),
            include_names=self.include_names.isChecked() and bool(self.text.text().strip()),
        )

    def matches(self, query: Query) -> bool:
        try:
            return self.query(query.kind, focus_errors=False) == query
        except ValueError:
            return False

    def display(self, query: Query) -> None:
        self.text.setText(query.text)
        self.include_names.setChecked(query.include_names)
        self.part.setText(query.part_id)
        self.failures.setChecked(query.failures)
        for edit, number in ((self.test, query.test), (self.head, query.head), (self.site, query.site),
                             (self.hard_bin, query.hard_bin), (self.soft_bin, query.soft_bin)):
            edit.setText("" if number is None else str(number))


class Viewer(QMainWindow):
    request_fields = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(_WINDOW_TITLE)
        self.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.ico"))))
        self.resize(1180, 720)
        self._thread: QThread | None = None
        self._worker: FileWorker | None = None
        self._progress: Progress | None = None
        self._target_row: int | None = None
        self._return_to: tuple[Query, int] | None = None
        self._summary_origin: tuple[Query, int] | None = None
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
        self.summary_button = QPushButton("Failure Summary")
        self.summary_button.setToolTip("Analyze the whole original file after a complete, verified scan.")
        self.summary_button.clicked.connect(self._open_summary)
        toolbar.addWidget(self.summary_button)
        self.export_dialog = CsvDialog(self)
        self.export_button = QPushButton("Export CSV...")
        self.export_button.setToolTip("Export all matches after applying a filter and completing the search.")
        self.export_button.clicked.connect(self._export_csv)
        toolbar.addWidget(self.export_button)
        self.editor = EditBar()
        self.editor.busy_changed.connect(self._edit_busy)
        toolbar.addWidget(self.editor.mode)
        toolbar.addSpacing(18)
        toolbar.addWidget(self.jump)
        toolbar.addWidget(self.go)
        layout.addLayout(toolbar)

        self.recovery_warning = plain_label()
        self.recovery_warning.setWordWrap(True)
        self.recovery_warning.setStyleSheet("background: #fff2c2; color: #603900; padding: 6px;")
        self.recovery_warning.hide()
        layout.addWidget(self.recovery_warning)

        self.search = SearchBar()
        self.search.apply.connect(self._find)
        self.search.clear.connect(self._clear_search)
        self.addAction("Search", QKeySequence.StandardKey.Find, self.search.text.setFocus)
        layout.addWidget(self.search)
        layout.addWidget(self.editor)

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
        self.model.modelReset.connect(self._export_context_changed)
        self.search.changed.connect(self._export_context_changed)
        self.table = _record_table(self.model)
        self.table.selectionModel().currentRowChanged.connect(self._show_record)
        self.model.dataChanged.connect(self._show_record)
        panes.addWidget(self.table)

        panel = QWidget()
        details = QVBoxLayout(panel)
        details.setContentsMargins(0, 0, 0, 0)
        self.title = plain_label("Record details")
        self.title.setStyleSheet("font-size: 15px; font-weight: 600")
        self.offset = plain_label("Select a record")
        self.unit_note = plain_label()
        self.unit_note.setWordWrap(True)
        self.unit_note.hide()
        self.context_button = QPushButton("Show in file")
        self.context_button.clicked.connect(self._toggle_context)
        self.dut = DutDialog(self)
        self.dut.jump_requested.connect(self._go_to_record)
        self.summary = FailureSummaryDialog(self)
        self.summary.dut_requested.connect(self.dut.inspect)
        self.summary.jump_requested.connect(self._show_summary_record)
        self.summary.resume_requested.connect(self._resume_summary)
        self.dut_button = QPushButton("Show DUT")
        self.dut_button.setToolTip("Inspect one PIR to PRR attempt after indexing finishes.")
        self.dut_button.clicked.connect(self._show_dut)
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
        self.field_error = plain_label()
        self.field_error.setWordWrap(True)
        self.field_error.hide()
        details.addWidget(self.title)
        details.addWidget(self.offset)
        details.addWidget(self.unit_note)
        details.addWidget(self.field_error)
        details.addWidget(self.fields)
        details.addWidget(self.value)
        navigation = QHBoxLayout()
        navigation.addWidget(self.dut_button)
        navigation.addWidget(self.context_button)
        details.addLayout(navigation)
        style_table(self.fields)
        self.fields.horizontalHeader().setStretchLastSection(True)
        panes.addWidget(panel)
        panes.setSizes([185, 650, 315])
        panes.setStretchFactor(1, 1)
        layout.addWidget(panes, 1)

        footer = QHBoxLayout()
        self.status = plain_label("Ready")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(150)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self._interrupt)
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
        self.search.setEnabled(available)
        self.summary_button.setEnabled(
            available and self.table.isEnabled() and self._progress is not None and self._progress.complete
        )
        self._update_context()
        self._update_dut_button()
        self._update_export_button()

    @Slot()
    def _export_context_changed(self) -> None:
        self.export_dialog.reset()
        self._update_export_button()

    def _update_export_button(self) -> None:
        selection = self._progress.csv_selection if self._progress else None
        self.export_button.setEnabled(
            self.search.isEnabled() and selection is not None and selection.revision == self.model.revision
            and selection.count == self.model.rowCount() and self.search.matches(selection.query)
        )

    @Slot()
    def _export_csv(self) -> None:
        if self._progress and self._progress.csv_selection and self.export_button.isEnabled():
            self.export_dialog.review(self._progress.csv_selection)

    def _update_context(self) -> None:
        if self._summary_origin is not None:
            self.context_button.setText("Back to summary")
        else:
            self.context_button.setText("Back to results" if self._return_to else "Show in file")
        self.context_button.setEnabled(
            self.go.isEnabled() and (self._summary_origin is not None or self._return_to is not None
                                     or self.model.query != Query())
        )

    @Slot()
    def _open_summary(self) -> None:
        if self._summary_origin is None:
            self.summary.start()
        else:
            self.summary.check_navigation(None)

    @Slot()
    def _resume_summary(self) -> None:
        if self._summary_origin is None:
            return
        query, row = self._summary_origin
        self._summary_origin = None
        if self.model.query != query:
            self._change_view(query, row, keep_results=True)
        else:
            self._select_row(row)
            self._update_context()
        self.summary.open()

    @Slot(str)
    def _source_invalid(self, message: str) -> None:
        if self.sender() is not self._worker:
            return
        if self.summary.isVisible() or self._summary_origin is not None:
            self.summary.invalidate(message)
        if self._summary_origin is not None:
            self._summary_origin = None
            self._update_context()
            self.summary.open()

    def _discard_summary(self) -> None:
        if self._summary_origin is not None or self.summary.isVisible():
            self._summary_origin = None
            self.summary.reject()

    def _update_dut_button(self) -> None:
        self.dut_button.setEnabled(
            self.table.isEnabled() and self._progress is not None and self._progress.complete
            and self._selected is not None and self._selected.name in DUT_RECORDS
        )

    @Slot()
    def _show_dut(self) -> None:
        if self._selected is not None:
            self.dut.inspect(self._selected.number)

    @Slot(bool)
    def _edit_busy(self, busy: bool) -> None:
        self.open_button.setDisabled(busy)
        self.types.setDisabled(busy)
        self.table.setDisabled(busy)
        self._set_navigation(not busy)

    @Slot()
    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open STDF", "", FILE_FILTER)
        if path:
            self.open_path(Path(path))

    def open_path(self, path: Path) -> None:
        if not self.editor.can_leave():
            return
        self._stop_worker()
        self._progress = None
        self._return_to = None
        self._target_row = None
        self.types.clear()
        self._items.clear()
        self.model.reset_view()
        self.search.display(Query())
        self.recovery_warning.hide()
        self._show_record()
        self._set_navigation(False)
        self.context_button.setText("Show in file")
        self.file_name.setText(path.name)
        self.file_name.setCursorPosition(0)
        self.setWindowTitle(f"{path.name} - {_WINDOW_TITLE}")
        self.jump.clear()
        self._set_busy(True)
        self.progress.setValue(0)
        self.status.setText("Opening file...")

        self._thread = QThread(self)
        worker = self._worker = FileWorker(path, self.model.revision)
        self.editor.bind(worker)
        self.dut.bind(worker)
        self.summary.bind(worker)
        self.export_dialog.bind(worker)
        worker.moveToThread(self._thread)
        self._thread.started.connect(worker.start)
        self._thread.finished.connect(worker.close)
        self._thread.finished.connect(worker.deleteLater)
        self.cancel.clicked.connect(worker.cancel)
        self.model.request_page.connect(worker.load_page)
        self.model.filter_changed.connect(worker.filter_records)
        self.request_fields.connect(worker.load_fields)
        worker.page_ready.connect(self.model.accept_page)
        worker.fields_ready.connect(self._populate_fields)
        worker.source_invalid.connect(self._source_invalid)
        worker.progress.connect(self._update_progress)
        worker.unpacking.connect(self._unpacking)
        worker.stopped.connect(self._stopped)
        self._thread.start()

    @Slot(int)
    def _unpacking(self, percent: int) -> None:
        if self.sender() is self._worker:
            self.status.setText("Decompressing STDF...")
            self.progress.setValue(percent)

    @Slot()
    def _interrupt(self) -> None:
        if self._thread is not None:
            self._thread.requestInterruption()

    def _stop_worker(self) -> None:
        self.export_dialog.reset()
        if self.dut.isVisible():
            self.dut.reject()
        self._discard_summary()
        self.editor.set_available(False)
        if self._thread is not None:
            self._interrupt()
            self._thread.quit()
            self._thread.wait()
            self._thread.deleteLater()
            self._thread = None
            self._worker = None

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self.editor.can_leave():
            event.ignore()
            return
        self._stop_worker()
        super().closeEvent(event)

    @Slot(str)
    def _stopped(self, message: str) -> None:
        if self.sender() is not self._worker:
            return
        self._stop_worker()
        self._set_busy(False)
        self._set_navigation(False)
        self.types.clear()
        self.model.reset_view()
        self._show_record()
        self.status.setText(message)

    @Slot(object)
    def _update_progress(self, update: Progress) -> None:
        if update.revision != self.model.revision:
            return
        self._progress = update
        self._set_busy(update.filtering or not (update.complete or update.cancelled or update.error))
        self.progress.setValue(update.percent)
        self.recovery_warning.setText(update.recovery_warning)
        self.recovery_warning.setVisible(bool(update.recovery_warning))
        self.editor.set_available(update.complete and not update.filtering, update.recovery_warning or update.edit_issue)
        for name, count in {"": update.scanned, **update.counts}.items():
            if name not in self._items:
                item = QTreeWidgetItem([name or "All"])
                if name:
                    tooltip = _type_tooltip(name)
                    item.setToolTip(0, tooltip)
                    item.setToolTip(1, tooltip)
                item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self._items[name] = item
                self.types.addTopLevelItem(item)
            self._items[name].setText(1, f"{count:,}")
        if not self.types.currentItem():
            self.types.setCurrentItem(self._items[""])
        self.model.append_to(update.visible)
        self._set_navigation(update.scanned > 0)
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
        if update.search_cancelled:
            state += " | Search cancelled. Partial results"
        elif update.filtering:
            state += " | Searching"
        elif not update.visible and update.scanned:
            state += " | No matches"
        if update.skipped:
            state += f" | {update.skipped:,} decoding errors during search"
        if update.csv_issue:
            state += f" | Cannot export CSV: {update.csv_issue}"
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
        self._go_to_record(int(text))

    @Slot(int)
    def _go_to_record(self, number: int) -> None:
        if self.summary.isVisible():
            self.summary.check_navigation(number)
            return
        if self.model.query != Query():
            self._show_in_file(number - 1)
        else:
            self._select_row(number - 1)
        self.table.setFocus()

    @Slot(int)
    def _show_summary_record(self, number: int) -> None:
        # The file may already be showing the context of a search. Keep that return point too.
        self.summary.hide()
        origin = self._target_row if self._target_row is not None else self.table.currentIndex().row()
        self._summary_origin = (self.model.query, max(0, origin))
        if self.model.query != Query():
            self._change_view(Query(), number - 1, keep_results=True)
        else:
            self._select_row(number - 1)
            self._update_context()
        self.table.setFocus()

    @Slot()
    def _choose_type(self) -> None:
        item = self.types.currentItem()
        if not item:
            return
        kind = "" if item.text(0) == "All" else item.text(0)
        if kind != self.model.query.kind:
            self._find()

    @Slot()
    def _find(self) -> None:
        item = self.types.currentItem()
        kind = item.text(0) if item and item.text(0) != "All" else ""
        try:
            query = self.search.query(kind)
        except ValueError as exc:
            self.types.setCurrentItem(self._items[self.model.query.kind])
            self.status.setText(str(exc))
            return
        self._discard_summary()
        self._return_to = None
        self._change_view(query, 0)

    @Slot()
    def _clear_search(self) -> None:
        self._discard_summary()
        self._return_to = None
        self._change_view(Query(), 0)

    def _change_view(self, query: Query, target: int, *, keep_results: bool = False) -> None:
        self._target_row = target
        self.model.reset_view(query, keep_results=keep_results)
        self.types.setCurrentItem(self._items[query.kind])
        self.search.display(query)
        self._update_context()
        self._show_record()

    def _show_in_file(self, row: int) -> None:
        self._return_to = (self.model.query, max(0, self.table.currentIndex().row()))
        self._change_view(Query(), row, keep_results=True)

    @Slot()
    def _toggle_context(self) -> None:
        if self._summary_origin is not None:
            self._open_summary()
        elif self._return_to:
            query, row = self._return_to
            self._return_to = None
            self._change_view(query, row, keep_results=True)
        elif self._selected:
            self._show_in_file(self._selected.number - 1)

    @Slot()
    def _show_record(self) -> None:
        row = self.model.row_at(self.table.currentIndex().row())
        header = row.header if row else None
        if self._selected == header:
            return
        self._selected = header
        self._update_dut_button()
        self.fields.setRowCount(0)
        self.editor.select(None, [])
        self.value.clear()
        self.field_error.hide()
        self.unit_note.hide()
        if header is None:
            self.title.setText("Record details")
            self.offset.setText("Select a record")
            return
        self.title.setText(f"{header.name}   #{header.number:,}")
        self.offset.setText(f"Byte offset: {header.offset:,}")
        if row and row.inherited_unit:
            unit, number = row.inherited_unit
            self.unit_note.setText(f"Unit: {unit} (inherited from {header.name} #{number:,})")
            self.unit_note.show()
        self.request_fields.emit(header)

    @Slot(int, object, str)
    def _populate_fields(self, number: int, fields: list[Field], error: str) -> None:
        header = self._selected
        if self.sender() is not self._worker or header is None or number != header.number:
            return
        self.field_error.setText(error)
        self.field_error.setVisible(bool(error))
        self.editor.select(header if not error else None, fields)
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
        field = self.fields.item(self.fields.currentRow(), 0)
        if field:
            self.editor.field.setCurrentText(field.text())


def main() -> int:
    app = QApplication(sys.argv)
    parser = argparse.ArgumentParser(description="Browse STDF records and edit text in a verified copy.")
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args(app.arguments()[1:])
    window = Viewer()
    window.show()
    if args.file:
        window.open_path(args.file)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
