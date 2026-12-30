"""Read-only failure summary and drill-down to the original attempts."""

from collections.abc import Sequence
from threading import Event

from PySide6.QtCore import (
    QAbstractListModel, QAbstractTableModel, QModelIndex, QPersistentModelIndex, QSignalBlocker, Qt, Signal, Slot,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHeaderView, QHBoxLayout, QProgressBar,
    QPushButton, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from .attempts import Attempt, AttemptFilter, AttemptLog, AttemptSummary, Evidence, Outcomes, RankedFailure
from .fields import Verdict
from .model import FileWorker
from .widgets import ReadOnlyTable, plain_label


_VERDICTS = (Verdict.PASS, Verdict.FAIL, Verdict.ABORTED, Verdict.UNKNOWN)
_COUNTS = ("Attempts", *(v.value for v in _VERDICTS), "Pass rate")
_EVIDENCE = {
    Evidence.FIRST_FAILURE: "Ranked",
    Evidence.NO_TESTS: "No test records",
    Evidence.NO_FAILURE: "No explicit failure",
    Evidence.UNRELIABLE: "Unreliable attribution",
}
_Row = Attempt | RankedFailure | tuple[tuple[int, int] | int | None, Outcomes]


def _percent(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.2%}"


def _bin_text(value: int | None) -> str:
    return "Not stored" if value is None else str(value)


def _cells(row: _Row) -> tuple[str | int | float | None, ...]:
    if isinstance(row, RankedFailure):
        name = row.name or "Not stored"
        if row.inconsistent_names:
            name = f"[Names differ] {name}"
        return row.rank, row.kind, row.test_num, name, row.count, row.share, row.cumulative_share
    if isinstance(row, Attempt):
        failure = row.first_failure
        note = row.issue or (row.evidence.value if row.evidence else "")
        if row.conflict:
            note = "Failed test under a passing PRR"
        elif failure:
            note = f"{failure.kind} {failure.test_num}" + (f": {failure.name}" if failure.name else "")
        return (row.prr, row.pir, f"{row.head}/{row.site}", row.hard_bin, row.soft_bin,
                row.outcome.value, failure.record if failure else None, note)
    key, counts = row
    group = key if isinstance(key, tuple) else (key,)
    return (*group, counts.total(), *(counts[v] for v in _VERDICTS), counts.pass_rate)


class _Choices(QAbstractListModel):
    """Format only the visible choices instead of inserting a Qt item for every bin."""

    def __init__(self, box: QComboBox, all_text: str) -> None:
        super().__init__(box)
        self.all_text = all_text
        self.items: Sequence[tuple[int, int] | tuple[str, int | None]] = ()
        box.setModel(self)
        box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

    def replace(self, items: Sequence[tuple[int, int] | tuple[str, int | None]]) -> None:
        self.beginResetModel()
        self.items = items
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.items) + 1

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        if index.row() == 0:
            return self.all_text if role == Qt.ItemDataRole.DisplayRole else None
        item = self.items[index.row() - 1]
        if role == Qt.ItemDataRole.UserRole:
            return item
        if role == Qt.ItemDataRole.DisplayRole:
            key, number = item
            if isinstance(key, str):
                return f"{key.title()} bin: {_bin_text(number)}"
            return f"{key}/{number}"
        return None


class _Rows(QAbstractTableModel):
    sort_requested = Signal(object, object, object, bool)

    def __init__(self, parent: QWidget, columns: tuple[str, ...]) -> None:
        super().__init__(parent)
        self.columns = columns
        self.items: Sequence[_Row] = ()
        self._column = -1
        self._descending = False
        self._sorting: Event | None = None

    def _cancel_sort(self) -> None:
        if self._sorting is not None:
            self._sorting.set()
            self._sorting = None
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self.columns) - 1)

    def replace(self, items: Sequence[_Row]) -> None:
        self._cancel_sort()
        self.beginResetModel()
        self.items = items
        self.endResetModel()
        # The worker already returns the default rank, head/site and bin orders.
        if self._column > 0 or self._descending:
            self._order()

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self._cancel_sort()
        self._column = column
        self._descending = order == Qt.SortOrder.DescendingOrder
        self._order()

    def _order(self) -> None:
        column = self._column
        if column < 0 or len(self.items) < 2:
            return

        def key(row: _Row) -> tuple:
            value = _cells(row)[column]
            return value is None, value

        if len(self.items) > 4096:
            self._sorting = Event()
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, column, column)
            self.sort_requested.emit(self._sorting, self.items, key, self._descending)
        else:
            self._apply_order(sorted(self.items, key=key, reverse=self._descending))

    @Slot(object, object)
    def sorted_rows(self, token: Event, items: Sequence[_Row]) -> None:
        if token is self._sorting:
            self._cancel_sort()
            self._apply_order(items)

    def _apply_order(self, items: Sequence[_Row]) -> None:
        self.layoutAboutToBeChanged.emit()
        previous = self.persistentIndexList()
        rows = self.items
        self.items = items
        current = [self.index(self.items.index(rows[i.row()]), i.column()) for i in previous]
        self.changePersistentIndexList(previous, current)
        self.layoutChanged.emit()

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if self._sorting is not None and section == self._column:
                return "Sorting..."
            return self.columns[section]
        return None

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        value = _cells(self.items[index.row()])[index.column()]
        if value is None:
            return "Not stored" if self.columns[index.column()] in ("HARD_BIN", "SOFT_BIN") else "N/A"
        return _percent(value) if isinstance(value, float) else value


class _Table(ReadOnlyTable):
    def __init__(self, columns: tuple[str, ...], *, sortable: bool = False) -> None:
        super().__init__()
        self.source = _Rows(self, columns)
        self.setModel(self.source)
        if sortable:
            self.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
            self.setSortingEnabled(True)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

    def current_row(self) -> _Row | None:
        index = self.currentIndex()
        if not index.isValid():
            return None
        return self.source.items[index.row()]


class FailureSummaryDialog(QDialog):
    summary_requested = Signal(object, object, object)
    contributors_requested = Signal(object, object, object)
    navigation_requested = Signal(object, object)
    resume_requested = Signal()
    dut_requested = Signal(int)
    jump_requested = Signal(int)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Failure Summary")
        self.resize(1030, 690)
        self._cancel = Event()
        self._log: AttemptLog | None = None
        self._scope: list[Attempt] = []
        self._selection = ""

        layout = QVBoxLayout(self)
        scope = QHBoxLayout()
        self.site = QComboBox()
        self.bin = QComboBox()
        self._sites = _Choices(self.site, "All heads/sites")
        self._bins = _Choices(self.bin, "All bins")
        for title, box in (("Head/Site", self.site), ("Bin", self.bin)):
            box.setAccessibleName(title)
            box.setMinimumWidth(155)
            box.currentIndexChanged.connect(self._scope_changed)
            scope.addWidget(plain_label(title))
            scope.addWidget(box)
        self.reset = QPushButton("Reset scope")
        self.reset.clicked.connect(self._reset_scope)
        scope.addWidget(self.reset)
        scope.addStretch()
        scope.addWidget(plain_label("Original file  |  Main search filters do not apply"))
        layout.addLayout(scope)

        self.metrics = QWidget()
        metrics = QVBoxLayout(self.metrics)
        metrics.setContentsMargins(0, 0, 0, 0)
        totals = QHBoxLayout()
        gaps = QHBoxLayout()
        metrics.addLayout(totals)
        metrics.addLayout(gaps)
        self.counts = {v: self._count(totals, v.value if v else "Attempts", AttemptFilter(outcome=v))
                       for v in (None, *_VERDICTS)}
        self.conflicts = self._count(totals, "Conflicts", AttemptFilter(conflicts=True))
        self.conflicts.setToolTip("Passing PRRs with a recorded test failure. Not added to the fail count.")
        self.pass_rate = plain_label()
        self.pass_rate.setToolTip("Pass / (Pass + Fail). Aborted and unknown attempts are excluded.")
        self.evidence = {e: self._count(gaps, title, AttemptFilter(evidence=e)) for e, title in _EVIDENCE.items()}
        self.coverage = plain_label()
        self.coverage.setToolTip("Ranked attempts / all failed PRRs in scope. Shares use the same denominator.")
        for bar, label in ((totals, self.pass_rate), (gaps, self.coverage)):
            bar.addStretch()
            label.setStyleSheet("font-weight: 600")
            bar.addWidget(label)
        self.warnings = plain_label()
        self.warnings.setWordWrap(True)
        metrics.addWidget(self.warnings)
        layout.addWidget(self.metrics)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.tabs = QTabWidget()
        self.pareto = _Table(("Rank", "Type", "TEST_NUM", "Name", "Attempts", "Share", "Cumulative"), sortable=True)
        self.pareto.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.pareto.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.pareto.setColumnWidth(0, 65)
        self.pareto.setColumnWidth(6, 130)
        self.sites = _Table(("Head", "Site", *_COUNTS), sortable=True)
        self.hard_bins = _Table(("HARD_BIN", *_COUNTS), sortable=True)
        self.soft_bins = _Table(("SOFT_BIN", *_COUNTS), sortable=True)
        self._tables = (self.pareto, self.sites, self.hard_bins, self.soft_bins)
        for table, title in zip(self._tables, ("First failures", "Head/Site", "Hard bins", "Soft bins")):
            if table is not self.pareto:
                table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
            table.setAccessibleName(title)
            table.selectionModel().currentChanged.connect(self._group_selected)
            self.tabs.addTab(table, title)
        self.tabs.currentChanged.connect(lambda i: self._group_selected(self._tables[i].currentIndex()))
        splitter.addWidget(self.tabs)

        details = QWidget()
        lower = QVBoxLayout(details)
        lower.setContentsMargins(0, 4, 0, 0)
        self.caption = plain_label()
        self.caption.setStyleSheet("font-weight: 600")
        lower.addWidget(self.caption)
        self.attempts = _Table(("PRR #", "PIR #", "Head/Site", "HARD_BIN", "SOFT_BIN", "PRR outcome",
                                 "Fail record #", "Evidence / warning"))
        self.attempts.setAccessibleName("Contributing attempts in PRR order")
        self.attempts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.attempts.horizontalHeader().setStretchLastSection(True)
        self.attempts.setColumnWidth(0, 80)
        self.attempts.setColumnWidth(1, 80)
        self.attempts.selectionModel().currentRowChanged.connect(self._attempt_selected)
        self.attempts.doubleClicked.connect(self._inspect)
        lower.addWidget(self.attempts)
        splitter.addWidget(details)
        splitter.setSizes([230, 275])
        layout.addWidget(splitter, 1)

        footer = QHBoxLayout()
        self.status = plain_label()
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(150)
        footer.addWidget(self.progress)
        self.dut_button = QPushButton("Show DUT")
        self.dut_button.clicked.connect(self._inspect)
        self.file_button = QPushButton("Show in file")
        self.file_button.setToolTip("Inspect the selected PRR in the original file")
        self.file_button.clicked.connect(self._show_prr)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        for button in (self.dut_button, self.file_button, self.close_button):
            footer.addWidget(button)
        layout.addLayout(footer)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.finished.connect(self._clear)

    def _count(self, bar: QHBoxLayout, title: str, query: AttemptFilter) -> QPushButton:
        button = QPushButton(title)
        button.clicked.connect(lambda: self._select_count(title, query))
        bar.addWidget(button)
        return button

    def bind(self, worker: FileWorker) -> None:
        for table in self._tables:
            table.source.sort_requested.connect(worker.sort_summary)
            worker.summary_sorted.connect(table.source.sorted_rows)
        self.summary_requested.connect(worker.load_summary)
        self.contributors_requested.connect(worker.load_contributors)
        self.navigation_requested.connect(worker.check_navigation)
        worker.navigation_checked.connect(self._navigation_checked)
        worker.summary_progress.connect(self._progress)
        worker.summary_ready.connect(self._ready)
        worker.contributors_ready.connect(self._show_attempts)
        worker.summary_error.connect(self._failed)

    def start(self) -> None:
        self._clear()
        self.tabs.setCurrentIndex(0)
        self.pareto.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.open()
        self.summary_requested.emit(self._begin("Reading original records..."), None, AttemptFilter())

    @Slot()
    def _clear(self) -> None:
        self._cancel.set()
        self._log = None
        self._scope = []
        self._sites.replace(())
        self._bins.replace(())
        self.site.setEnabled(False)
        self.bin.setEnabled(False)
        self.reset.setEnabled(False)
        self.metrics.hide()
        self.tabs.setEnabled(False)
        for table in (*self._tables, self.attempts):
            table.source.replace(())
        self.caption.clear()
        self.dut_button.setEnabled(False)
        self.file_button.setEnabled(False)

    def _begin(self, message: str) -> Event:
        self._cancel.set()
        self._cancel = Event()
        self.status.setText(message)
        self.progress.setValue(0)
        self.progress.show()
        self.close_button.setText("Cancel")
        self.dut_button.setEnabled(False)
        self.file_button.setEnabled(False)
        self.attempts.source.replace(())
        self.caption.clear()
        return self._cancel

    @Slot(object, int)
    def _progress(self, cancel: Event, percent: int) -> None:
        if cancel is self._cancel and not cancel.is_set():
            self.progress.setValue(percent)

    @Slot(object, str)
    def _failed(self, cancel: Event, message: str) -> None:
        if cancel is self._cancel and not cancel.is_set():
            self.invalidate(message)

    def invalidate(self, message: str) -> None:
        self._clear()
        self.status.setText(f"Cannot show summary: {message}")
        self.progress.hide()
        self.close_button.setText("Close")

    def check_navigation(self, number: int | None) -> None:
        """Validate the source before jumping to a record or resuming the cached summary."""
        self.navigation_requested.emit(self._cancel, number)

    @Slot(object, object)
    def _navigation_checked(self, cancel: Event, number: int | None) -> None:
        if cancel is not self._cancel or cancel.is_set():
            return
        if number is None:
            self.resume_requested.emit()
        elif self.isVisible():
            self.jump_requested.emit(number)

    def _options(self, log: AttemptLog, summary: AttemptSummary) -> None:
        self._sites.replace(list(summary.by_site))
        self._bins.replace([("hard", n) for n in summary.by_hard_bin] + [("soft", n) for n in summary.by_soft_bin])
        problems = []
        if log.incomplete_pirs:
            problems.append(f"Incomplete PIRs: {len(log.incomplete_pirs):,} (first #{log.incomplete_pirs[0]:,})")
        if log.unreadable:
            problems.append(f"Unreadable: {len(log.unreadable):,} (first #{next(iter(log.unreadable)):,})")
        if log.unassigned_tests:
            problems.append(f"Unassigned tests: {log.unassigned_tests:,}")
        self.warnings.setText("Whole file  |  " + "  |  ".join(problems))
        self.warnings.setVisible(bool(problems))
        self.site.setEnabled(True)
        self.bin.setEnabled(True)
        self.reset.setEnabled(True)

    @Slot()
    def _reset_scope(self) -> None:
        with QSignalBlocker(self.site), QSignalBlocker(self.bin):
            self.site.setCurrentIndex(0)
            self.bin.setCurrentIndex(0)
        self._scope_changed()

    @Slot()
    def _scope_changed(self) -> None:
        if self._log is None:
            return
        scope = AttemptFilter(head_site=self.site.currentData(), bin=self.bin.currentData())
        self.metrics.setEnabled(False)
        self.tabs.setEnabled(False)
        self.summary_requested.emit(self._begin("Recalculating scope..."), self._log, scope)

    @Slot(object, object, object, object)
    def _ready(self, cancel: Event, log: AttemptLog, rows: list[Attempt], summary: AttemptSummary) -> None:
        if cancel is not self._cancel or cancel.is_set():
            return
        if self._log is None:
            self._options(log, summary)
        self._log = log
        self._scope = rows
        for outcome, button in self.counts.items():
            count = summary.totals[outcome] if outcome else summary.totals.total()
            button.setText(f"{outcome.value if outcome else 'Attempts'}: {count:,}")
        self.pass_rate.setText(f"Attempt pass rate: {_percent(summary.totals.pass_rate)}")
        self.conflicts.setText(f"Conflicts: {summary.conflicts:,}")
        self.conflicts.setVisible(bool(summary.conflicts))
        for gap, button in self.evidence.items():
            button.setText(f"{_EVIDENCE[gap]}: {summary.evidence[gap]:,}")
        self.coverage.setText(f"Evidence coverage: {_percent(summary.coverage)}")
        self.metrics.setEnabled(True)
        self.metrics.show()
        self.pareto.source.replace(summary.pareto)
        self.sites.source.replace(list(summary.by_site.items()))
        self.hard_bins.source.replace(list(summary.by_hard_bin.items()))
        self.soft_bins.source.replace(list(summary.by_soft_bin.items()))
        self.tabs.setEnabled(True)
        self._selection = "All attempts in scope"
        self._show_attempts(cancel, rows)

    def _select_count(self, title: str, query: AttemptFilter) -> None:
        for table in self._tables:
            table.selectionModel().clear()
        self._drill_down(title, query)

    @Slot(QModelIndex)
    def _group_selected(self, index: QModelIndex) -> None:
        table = self.tabs.currentWidget()
        if not index.isValid() or not self.tabs.isEnabled() or not isinstance(table, _Table):
            return
        if index.model() is not table.model():
            return
        row = table.current_row()
        if isinstance(row, RankedFailure):
            self._drill_down(f"First failure: {row.kind} {row.test_num}", AttemptFilter(test=(row.kind, row.test_num)))
        elif isinstance(row, tuple):
            key, _ = row
            column = index.column() - (3 if isinstance(key, tuple) else 2)
            outcome = _VERDICTS[column] if 0 <= column < len(_VERDICTS) else None
            if isinstance(key, tuple):
                title = f"Head/Site {key[0]}/{key[1]}"
                query = AttemptFilter(head_site=key, outcome=outcome)
            else:
                kind = "hard" if table is self.hard_bins else "soft"
                title = f"{kind.title()} bin: {_bin_text(key)}"
                query = AttemptFilter(bin=(kind, key), outcome=outcome)
            self._drill_down(f"{title} - {outcome.value}" if outcome else title, query)

    def _drill_down(self, title: str, query: AttemptFilter) -> None:
        self._selection = title
        self.contributors_requested.emit(self._begin("Finding contributing attempts..."), self._scope, query)

    @Slot(object, object)
    def _show_attempts(self, cancel: Event, rows: list[Attempt]) -> None:
        if cancel is not self._cancel or cancel.is_set():
            return
        self.progress.hide()
        self.close_button.setText("Close")
        self.caption.setText(f"{self._selection}  |  {len(rows):,} PRR{'s' if len(rows) != 1 else ''} in file order")
        self.attempts.source.replace(rows)
        if rows:
            self.attempts.setCurrentIndex(self.attempts.model().index(0, 0))
        else:
            self.status.setText("No matching attempts." if self._scope else "No readable PRRs in scope.")

    @Slot()
    def _attempt_selected(self) -> None:
        row = self.attempts.current_row()
        if not isinstance(row, Attempt):
            self.file_button.setEnabled(False)
            self.dut_button.setEnabled(False)
            return
        self.file_button.setEnabled(True)
        self.dut_button.setEnabled(row.pir is not None and not row.issue)
        if row.issue:
            self.status.setText(f"{row.issue}. Inspect PRR #{row.prr:,} in the file.")
        elif row.first_failure:
            fail = row.first_failure
            label = "Passing PRR with failed test" if row.conflict else "First recorded failure"
            self.status.setText(f"{label}: {fail.kind} {fail.test_num} at record #{fail.record:,}.")
        else:
            self.status.setText(f"Show DUT opens at PRR #{row.prr:,}.")

    @Slot()
    def _inspect(self) -> None:
        row = self.attempts.current_row()
        if isinstance(row, Attempt):
            if not self.dut_button.isEnabled():
                self._show_prr()
            else:
                self.dut_requested.emit(row.first_failure.record if row.first_failure else row.prr)

    @Slot()
    def _show_prr(self) -> None:
        row = self.attempts.current_row()
        if isinstance(row, Attempt):
            self.check_navigation(row.prr)
