"""The file worker owns the index. The GUI keeps only recently viewed pages."""

from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import CancelledError
from contextlib import ExitStack
from csv import Error as CsvError
from dataclasses import dataclass
from io import SEEK_END
from pathlib import Path
from struct import Struct
from tempfile import SpooledTemporaryFile
from threading import Event
from time import monotonic
from typing import TypeVar

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, QPersistentModelIndex, QThread, Qt, QTimer, Signal, Slot

from .attempts import Attempt, AttemptFilter, AttemptLog, WorkSlice, collect_attempts, summarize_attempts
from .csv_export import CsvDestinationError, CsvSelection, export_csv
from .edits import Change, Patch, initial_sequence_end, prepare, save_copy
from .fields import Field, FieldError, RecordRow, RecordSummaries, decode_fields
from .formatting import DISPLAY_COLUMNS, clipboard_formats, display_cells
from .index import LOCAL_TEMP, RecordHeader, StdfFormatError, open_index
from .search import Query, Search, find_dut


_NUMBER = Struct("<Q")
_Row = TypeVar("_Row")
_PAGE_SIZE = 64


@dataclass(frozen=True)
class Progress:
    revision: int
    counts: dict[str, int]
    scanned: int
    visible: int
    percent: int
    complete: bool
    cancelled: bool
    filtering: bool
    search_cancelled: bool
    skipped: int
    error: str
    edit_issue: str
    recovery_warning: str
    csv_selection: CsvSelection | None
    csv_issue: str


class FileWorker(QObject):
    progress = Signal(object)
    unpacking = Signal(int)
    page_ready = Signal(int, int, object)
    fields_ready = Signal(int, object, str)
    dut_found = Signal(object, object)
    dut_page_ready = Signal(object, int, object)
    dut_copy_ready = Signal(object, str, str, int)
    dut_error = Signal(object, str)
    summary_progress = Signal(object, int)
    summary_ready = Signal(object, object, object, object)
    summary_sorted = Signal(object, object)
    contributors_ready = Signal(object, object)
    summary_error = Signal(object, str)
    csv_progress = Signal(object, int)
    csv_finished = Signal(object, str, bool)
    navigation_checked = Signal(object, object)
    source_invalid = Signal(str)
    stopped = Signal(str)
    reviewed = Signal(object, object)
    edit_error = Signal(str)
    saving = Signal(int)
    saved = Signal(object)

    def __init__(self, path: Path, revision: int) -> None:
        super().__init__()
        self.path = path
        self._resources = ExitStack()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        self._cancelled = False
        self._error = ""
        self._edit_issue: str | None = None
        self._reviewed_patches: tuple[Patch, ...] = ()
        self._revision = revision
        self._search: Search | None = None
        self._showing_file = False
        self._search_cancelled = False
        self._matched = 0
        self._csv_issue = ""
        self._last_update = 0.0

    @Slot()
    def start(self) -> None:
        try:
            self._index = self._resources.enter_context(open_index(self.path, on_decompress=self._unpacking))
            self._summaries = RecordSummaries(self._index)
            self._matches = self._resources.enter_context(
                SpooledTemporaryFile(max_size=4 * 1024 * 1024, dir=LOCAL_TEMP)
            )
        except CancelledError:
            self.stopped.emit("Opening cancelled. No records indexed.")
            return
        except (OSError, ValueError) as exc:
            self._fail(exc)
            return
        self._last_update = 0.0
        self._timer.start(0)

    def _unpacking(self, read: int, size: int) -> None:
        # Queued slots cannot run until the gzip stream has finished opening.
        if QThread.currentThread().isInterruptionRequested():
            raise CancelledError
        now = monotonic()
        if now - self._last_update >= 0.05:
            self._last_update = now
            self.unpacking.emit(min(99, read * 100 // max(1, size)))

    @Slot()
    def close(self) -> None:
        self._timer.stop()
        self._resources.close()

    @Slot()
    def cancel(self) -> None:
        if not self._timer.isActive():
            return
        self._cancelled = not self._index.complete
        self._search_cancelled = self._search is not None and self._search.examined < len(self._index)

    @Slot(int, object, bool)
    def filter_records(self, revision: int, query: Query, keep_results: bool) -> None:
        self._revision = revision
        self._last_update = 0.0
        if keep_results and self._search and query in (Query(), self._search.query):
            # Context navigation changes the row mapping, not the search or its spool.
            self._showing_file = query == Query()
            self._timer.start(0)
            return
        self._showing_file = False
        self._search = Search(query) if query != Query() else None
        self._search_cancelled = False
        self._matched = 0
        self._csv_issue = ""
        try:
            self._matches.seek(0)
            self._matches.truncate()
        except OSError as exc:
            self._fail(exc)
            return
        self._timer.start(0)

    def _fail(self, exc: OSError | ValueError) -> None:
        self._timer.stop()
        self.stopped.emit(f"Could not read file: {exc}")

    @Slot()
    def _advance(self) -> None:
        index = self._index
        search = self._search
        try:
            if not (index.complete or self._cancelled or self._error):
                try:
                    index.scan(4096)
                except StdfFormatError as exc:
                    self._error = str(exc)

            final = index.complete or self._cancelled or bool(self._error)
            if index.complete and self._edit_issue is None:
                try:
                    initial_sequence_end(index)
                except ValueError as exc:
                    self._edit_issue = str(exc)
                else:
                    self._edit_issue = ""
            if search and not self._search_cancelled and search.examined < len(index):
                numbers = search.advance(index, final)
                self._matches.seek(0, SEEK_END)
                self._matches.write(b"".join(_NUMBER.pack(number) for number in numbers))
                self._matched += len(numbers)
        except (OSError, StdfFormatError) as exc:
            self._fail(exc)
            return

        done = final and not self._filtering()
        if not done:
            # Leave a gap after each batch for page requests and the GUI's Python callbacks.
            self._timer.start(1)
        now = monotonic()
        if done or now - self._last_update >= 0.05:
            self._last_update = now
            self._send_progress()

    def _filtering(self) -> bool:
        return self._search is not None and self._search.examined < len(self._index) and not self._search_cancelled

    def _csv_selection(self) -> CsvSelection | None:
        search = self._search
        if (not self._index.complete or self._cancelled or self._error or self._showing_file
                or search is None or not search.query.filtered or not self._matched
                or self._search_cancelled or search.examined != len(self._index) or search.skipped or self._csv_issue):
            return None
        return CsvSelection(self._revision, search.query, self._matched)

    def _send_progress(self) -> None:
        index, search = self._index, self._search
        filtering = self._filtering()
        percent = index.indexed_bytes * 100 // index.file_size
        if (index.complete or self._cancelled or self._error) and filtering and search is not None:
            percent = search.examined * 100 // len(index)
        self.progress.emit(Progress(
            self._revision, index.counts, len(index),
            self._matched if search and not self._showing_file else len(index), percent,
            index.complete, self._cancelled, filtering, self._search_cancelled,
            search.skipped if search else 0, self._error, self._edit_issue or "", index.recovery_warning,
            self._csv_selection(), "" if self._showing_file else self._csv_issue,
        ))

    def _block_csv(self, message: str) -> None:
        # A type-only search does not decode fields until a page or the export needs them.
        if self._search and not self._showing_file and not self._csv_issue:
            self._csv_issue = message
            self._send_progress()

    def _match_numbers(self, start: int, count: int) -> Iterator[int]:
        self._matches.seek(start * _NUMBER.size)
        while count:
            batch = min(count, 4096)
            raw = self._matches.read(batch * _NUMBER.size)
            if len(raw) != batch * _NUMBER.size:
                raise OSError("Incomplete read from filtered record numbers")
            for number, in _NUMBER.iter_unpack(raw):
                yield number
            count -= batch

    @Slot(int, int, int)
    def load_page(self, revision: int, start: int, count: int) -> None:
        if revision != self._revision:
            return
        try:
            if self._search and not self._showing_file:
                headers = [self._index.record(number) for number in self._match_numbers(start, count)]
            else:
                headers = self._index.headers(start + 1, count)
            rows = [self._summaries.row(header) for header in headers]
        except (OSError, StdfFormatError) as exc:
            self._fail(exc)
            return
        for row in rows:
            if row.status == "Error":
                self._block_csv(f"Record #{row.header.number}: {row.description}")
                break
        self._allow_paint()
        self.page_ready.emit(revision, start, rows)

    @Slot(object, object, object)
    def export(self, selection: CsvSelection, target: Path, cancel: Event) -> None:
        def progress(percent: int) -> None:
            if self._csv_selection() != selection:
                raise ValueError("The filtered results changed. Run Find again.")
            self.csv_progress.emit(cancel, percent)

        retry = False
        try:
            if self._matches.seek(0, SEEK_END) != selection.count * _NUMBER.size:
                raise ValueError("The filtered result count changed. Run Find again.")
            numbers = self._match_numbers(0, selection.count)
            warning = export_csv(self._index, selection, numbers, target, cancel=cancel, progress=progress)
        except CancelledError:
            message = "Export cancelled. No CSV was created."
        except (OSError, ValueError, CsvError) as exc:
            if isinstance(exc, FieldError):
                self._block_csv(str(exc))
            retry = isinstance(exc, (CsvDestinationError, FileExistsError, PermissionError))
            message = f"Cannot export CSV: {exc}"
        else:
            message = f"Exported {selection.count:,} record{'s' if selection.count != 1 else ''} to:\n{target}"
            if warning:
                message += f"\n\n{warning}"
        self.csv_finished.emit(cancel, message, retry)

    def _allow_paint(self) -> None:
        if self._timer.isActive():
            self._timer.start(16)  # Give a newly requested page or field list one frame to render.

    def _attempts(
        self, cancel: Event, rows: list[Attempt], start: int = 0, end: int = 100,
    ) -> Iterator[Attempt]:
        last = -1
        work = WorkSlice(cancel)
        for offset in range(0, len(rows), 1024):
            work.check()
            percent = start + (end - start) * offset // len(rows)
            if percent != last:
                self.summary_progress.emit(cancel, percent)
                last = percent
            yield from rows[offset:offset + 1024]
        if cancel.is_set():
            raise CancelledError

    @Slot(object, object, object)
    def load_summary(self, cancel: Event, log: AttemptLog | None, scope: AttemptFilter) -> None:
        try:
            self._index.check_source()
            if log is None:
                log = collect_attempts(
                    self._index, cancel, progress=lambda p: self.summary_progress.emit(cancel, p * 9 // 10),
                )
                rows = log.attempts
                start = 90
            elif scope == AttemptFilter():
                rows = log.attempts
                start = 0
            else:
                rows = [a for a in self._attempts(cancel, log.attempts, end=50) if scope.matches(a)]
                start = 50
            summary = summarize_attempts(self._attempts(cancel, rows, start), cancel=cancel)
            self._index.check_source()
        except CancelledError:
            return
        except (OSError, ValueError) as exc:
            self.summary_error.emit(cancel, str(exc))
        else:
            self.summary_ready.emit(cancel, log, rows, summary)

    @Slot(object, object, object)
    def load_contributors(self, cancel: Event, rows: list[Attempt], selection: AttemptFilter) -> None:
        try:
            self._index.check_source()
            found = [a for a in self._attempts(cancel, rows) if selection.matches(a)]
            self._index.check_source()
        except CancelledError:
            return
        except (OSError, ValueError) as exc:
            self.summary_error.emit(cancel, str(exc))
        else:
            self.contributors_ready.emit(cancel, found)

    @Slot(object, object, object, bool)
    def sort_summary(
        self, cancel: Event, rows: Sequence[_Row], key: Callable[[_Row], tuple], descending: bool,
    ) -> None:
        try:
            ordered = list(WorkSlice(cancel).ordered(rows, key, reverse=descending))
            self._index.check_source()
        except CancelledError:
            return
        except OSError as exc:
            self.source_invalid.emit(str(exc))
        else:
            self.summary_sorted.emit(cancel, ordered)

    @Slot(object, int)
    def locate_dut(self, cancel: Event, number: int) -> None:
        try:
            attempt = find_dut(self._index, number, cancel)
        except CancelledError:
            return
        except (OSError, ValueError) as exc:
            self._dut_failure(cancel, exc)
        else:
            self.dut_found.emit(cancel, attempt)

    @Slot(object, object, object)
    def load_dut_rows(self, cancel: Event, start: int | None, numbers: Sequence[int]) -> None:
        try:
            self._index.check_source()
            rows = []
            for number in numbers:
                if cancel.is_set():
                    return
                rows.append(self._summaries.row(self._index.record(number)))
        except (OSError, ValueError) as exc:
            self._dut_failure(cancel, exc)
        else:
            if start is None:
                text, table = clipboard_formats(rows)
                self.dut_copy_ready.emit(cancel, text, table, len(rows))
            else:
                self.dut_page_ready.emit(cancel, start, rows)

    def _dut_failure(self, cancel: Event, error: OSError | ValueError) -> None:
        if isinstance(error, (OSError, StdfFormatError)):
            self.source_invalid.emit(str(error))
        self.dut_error.emit(cancel, str(error))

    @Slot(object, object)
    def check_navigation(self, cancel: Event, number: int | None) -> None:
        if cancel.is_set():
            return
        try:
            self._index.check_source()
        except OSError as exc:
            self.source_invalid.emit(str(exc))
        else:
            self.navigation_checked.emit(cancel, number)

    @Slot(object)
    def load_fields(self, header: RecordHeader) -> None:
        try:
            raw = self._index.payload(header)
        except (OSError, StdfFormatError) as exc:
            self._fail(exc)
            return
        self._allow_paint()
        try:
            fields = decode_fields(header.name, raw, self._index.cpu_type)
        except FieldError as exc:
            self._block_csv(f"Record #{header.number}: {exc}")
            self.fields_ready.emit(header.number, [Field("Raw bytes", "raw", raw)], str(exc))
        else:
            self.fields_ready.emit(header.number, fields, "")

    @Slot(object)
    def review(self, changes: list[Change]) -> None:
        try:
            patches = prepare(self._index, changes)
        except (ValueError, OSError) as exc:
            self.edit_error.emit(str(exc))
            return
        self._reviewed_patches = tuple(patches)
        self.reviewed.emit(changes, [message for patch in patches for message in patch.review])

    @Slot(object, object, object)
    def save(self, changes: list[Change], target: Path, cancel: Event) -> None:
        last_percent = -1

        def progress(percent: int) -> None:
            nonlocal last_percent
            if cancel.is_set():
                raise CancelledError
            if percent != last_percent:
                self.saving.emit(percent)
                last_percent = percent

        try:
            save_copy(self._index, changes, target, progress, reviewed=self._reviewed_patches)
        except CancelledError:
            self.edit_error.emit("Save cancelled. The changes are still pending.")
        except (ValueError, OSError) as exc:
            self.edit_error.emit(str(exc))
        else:
            self._reviewed_patches = ()
            self.saved.emit(target)


class RecordTable(QAbstractTableModel):
    request_page = Signal(int, int, int)
    filter_changed = Signal(int, object, bool)
    columns = DISPLAY_COLUMNS
    clipboard_formats = staticmethod(clipboard_formats)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.revision = 0
        self.query = Query()
        self._rows = 0
        self._pages: OrderedDict[int, list[RecordRow]] = OrderedDict()
        self._pending: set[int] = set()

    def reset_view(self, query: Query = Query(), *, keep_results: bool = False) -> None:
        self.beginResetModel()
        self.revision += 1
        self.query = query
        self._rows = 0
        self._pages.clear()
        self._pending.clear()
        self.endResetModel()
        self.filter_changed.emit(self.revision, query, keep_results)

    def append_to(self, total: int) -> None:
        if total > self._rows:
            self.beginInsertRows(QModelIndex(), self._rows, total - 1)
            self._rows = total
            self.endInsertRows()

    def row_at(self, row: int) -> RecordRow | None:
        if not 0 <= row < self._rows:
            return None
        start = row - row % _PAGE_SIZE
        page = self._pages.get(start)
        if page and row - start < len(page):
            self._pages.move_to_end(start)
            return page[row - start]
        if start not in self._pending:
            self._pending.add(start)
            self.request_page.emit(self.revision, start, min(_PAGE_SIZE, self._rows - start))
        return None

    @Slot(int, int, object)
    def accept_page(self, revision: int, start: int, rows: list[RecordRow]) -> None:
        if revision != self.revision:
            return
        self._pending.discard(start)
        self._pages[start] = rows
        if len(self._pages) > 12:
            self._pages.popitem(last=False)
        last = min(start + _PAGE_SIZE, self._rows) - 1
        self.dataChanged.emit(self.index(start, 0), self.index(last, len(self.columns) - 1))

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self._rows

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.columns[section]
        return None

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole or not index.isValid():
            return None
        row = self.row_at(index.row())
        if row is None:
            return None
        return display_cells(row)[index.column()]
