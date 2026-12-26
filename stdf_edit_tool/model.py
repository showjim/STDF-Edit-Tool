"""The file worker owns the index. The GUI keeps only recently viewed pages."""

import re
from collections import OrderedDict
from collections.abc import Sequence
from concurrent.futures import CancelledError
from contextlib import ExitStack
from dataclasses import dataclass
from html import escape
from io import SEEK_END
from pathlib import Path
from struct import Struct
from tempfile import SpooledTemporaryFile
from threading import Event
from time import monotonic

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, QPersistentModelIndex, QThread, Qt, QTimer, Signal, Slot

from .edits import Change, Patch, initial_sequence_end, prepare, save_copy
from .fields import Field, FieldError, RecordRow, RecordSummaries, decode_fields
from .index import LOCAL_TEMP, RecordHeader, StdfFormatError, open_index
from .search import Query, Search, find_dut


_NUMBER = Struct("<Q")
_PAGE_SIZE = 64
_CELL_ESCAPES = str.maketrans({"\t": r"\t", "\r": r"\r", "\n": r"\n", "\0": r"\0"})
_DECIMAL = r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
_MEASUREMENT = re.compile(rf"{_DECIMAL}(?:, {_DECIMAL}(?: \(\+\d+\))?)?(?: [A-Za-z%][A-Za-z0-9%./^ _-]*)?")


def _clipboard_cell(value: str | int, numeric: bool) -> tuple[str, str]:
    text = str(value).translate(_CELL_ESCAPES)
    number = re.fullmatch(_DECIMAL, text)
    if numeric and number:
        return text, f"<td>{text}</td>"
    plain = text
    if not number and text.lstrip().startswith(("=", "+", "-", "@", '"')):
        # Only exempt complete measurement summaries, never a numeric prefix or a name.
        if not numeric or not _MEASUREMENT.fullmatch(text):
            plain = "'" + text
    # Excel otherwise converts head/site to a date and drops leading zeros from PART_ID.
    content = escape(text).replace(" ", "&#32;")
    return plain, rf"""<td style='mso-number-format:"\@"'>{content}</td>"""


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


class FileWorker(QObject):
    progress = Signal(object)
    unpacking = Signal(int)
    page_ready = Signal(int, int, object)
    fields_ready = Signal(int, object, str)
    dut_found = Signal(object, object)
    dut_page_ready = Signal(object, int, object)
    dut_copy_ready = Signal(object, str, str, int)
    dut_error = Signal(object, str)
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

        filtering = search is not None and search.examined < len(index) and not self._search_cancelled
        done = final and not filtering
        if not done:
            # Leave a gap after each batch for page requests and the GUI's Python callbacks.
            self._timer.start(1)
        now = monotonic()
        if done or now - self._last_update >= 0.05:
            self._last_update = now
            percent = index.indexed_bytes * 100 // index.file_size
            if final and filtering and search is not None:
                percent = search.examined * 100 // len(index)
            self.progress.emit(Progress(
                self._revision, index.counts, len(index),
                self._matched if search and not self._showing_file else len(index), percent,
                index.complete, self._cancelled, filtering, self._search_cancelled,
                search.skipped if search else 0, self._error, self._edit_issue or "", index.recovery_warning,
            ))

    @Slot(int, int, int)
    def load_page(self, revision: int, start: int, count: int) -> None:
        if revision != self._revision:
            return
        try:
            if self._search and not self._showing_file:
                self._matches.seek(start * _NUMBER.size)
                raw = self._matches.read(count * _NUMBER.size)
                if len(raw) != count * _NUMBER.size:
                    raise OSError("Incomplete read from filtered record numbers")
                headers = [self._index.record(number) for number, in _NUMBER.iter_unpack(raw)]
            else:
                headers = self._index.headers(start + 1, count)
            rows = [self._summaries.row(header) for header in headers]
        except (OSError, StdfFormatError) as exc:
            self._fail(exc)
            return
        self._allow_paint()
        self.page_ready.emit(revision, start, rows)

    def _allow_paint(self) -> None:
        if self._timer.isActive():
            self._timer.start(16)  # Give a newly requested page or field list one frame to render.

    @Slot(object, int)
    def locate_dut(self, cancel: Event, number: int) -> None:
        try:
            attempt = find_dut(self._index, number, cancel)
        except CancelledError:
            return
        except (OSError, ValueError) as exc:
            self.dut_error.emit(cancel, str(exc))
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
            self.dut_error.emit(cancel, str(exc))
        else:
            if start is None:
                text, table = RecordTable.clipboard_formats(rows)
                self.dut_copy_ready.emit(cancel, text, table, len(rows))
            else:
                self.dut_page_ready.emit(cancel, start, rows)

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
    columns = ("Record #", "Type", "Head/Site", "Test #", "Name / ID", "Result / Bin", "P/F")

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
        return self._cells(row)[index.column()]

    @staticmethod
    def _cells(row: RecordRow) -> tuple[int | str, ...]:
        return (row.header.number, row.header.name, row.head_site, row.test,
                row.description, row.result, row.status)

    @classmethod
    def clipboard_formats(cls, rows: Sequence[RecordRow]) -> tuple[str, str]:
        lines = ["\t".join(cls.columns)]
        headers = "".join(f"<th>{escape(name)}</th>" for name in cls.columns)
        table = [f"<table><tr>{headers}</tr>"]
        for row in rows:
            numeric = (0, 3, 5) if row.header.name in ("PTR", "MPR") else (0, 3)
            cells = [_clipboard_cell(value, col in numeric) for col, value in enumerate(cls._cells(row))]
            lines.append("\t".join(text for text, _ in cells))
            table.append("<tr>" + "".join(cell for _, cell in cells) + "</tr>")
        table.append("</table>")
        return "\n".join(lines), "".join(table)
