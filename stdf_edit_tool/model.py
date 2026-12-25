"""The file worker owns the index. The GUI keeps only recently viewed pages."""

from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass
from io import SEEK_END
from pathlib import Path
from struct import Struct
from tempfile import SpooledTemporaryFile
from time import monotonic

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, QPersistentModelIndex, Qt, QTimer, Signal, Slot

from .fields import Field, FieldError, RecordRow, decode_fields
from .index import RecordHeader, StdfFormatError, open_index


_NUMBER = Struct("<Q")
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
    error: str


class FileWorker(QObject):
    progress = Signal(object)
    page_ready = Signal(int, int, object)
    fields_ready = Signal(int, object, str)
    failed = Signal(str)

    def __init__(self, path: Path, revision: int) -> None:
        super().__init__()
        self.path = path
        self._resources = ExitStack()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance)
        self._cancelled = False
        self._error = ""
        self._revision = revision
        self._kind = ""
        self._examined = 0
        self._matched = 0
        self._last_update = 0.0

    @Slot()
    def start(self) -> None:
        try:
            self._index = self._resources.enter_context(open_index(self.path))
            self._matches = self._resources.enter_context(SpooledTemporaryFile(max_size=4 * 1024 * 1024))
        except (OSError, ValueError) as exc:
            self.failed.emit(str(exc))
            return
        self._timer.start()

    @Slot()
    def close(self) -> None:
        self._timer.stop()
        self._resources.close()

    @Slot()
    def cancel(self) -> None:
        self._cancelled = True

    @Slot(int, str)
    def filter_type(self, revision: int, kind: str) -> None:
        self._revision = revision
        self._kind = kind
        self._examined = self._matched = 0
        self._last_update = 0.0
        try:
            self._matches.seek(0)
            self._matches.truncate()
        except OSError as exc:
            self._fail(exc)
            return
        self._timer.start()

    def _fail(self, exc: OSError | StdfFormatError) -> None:
        self._timer.stop()
        self.failed.emit(str(exc))

    @Slot()
    def _advance(self) -> None:
        index = self._index
        try:
            if not (index.complete or self._cancelled or self._error):
                try:
                    index.scan(4096)
                except StdfFormatError as exc:
                    self._error = str(exc)

            if self._kind and self._examined < len(index):
                count = min(8192, len(index) - self._examined)
                headers = index.headers(self._examined + 1, count)
                numbers = bytearray()
                for header in headers:
                    if header.name == self._kind:
                        numbers.extend(_NUMBER.pack(header.number))
                self._matches.seek(0, SEEK_END)
                self._matches.write(numbers)
                self._matched += len(numbers) // _NUMBER.size
                self._examined += count
        except OSError as exc:
            self._fail(exc)
            return

        filtering = bool(self._kind) and self._examined < len(index)
        done = (index.complete or self._cancelled or bool(self._error)) and not filtering
        if done:
            self._timer.stop()
        now = monotonic()
        if done or now - self._last_update >= 0.05:
            self._last_update = now
            self.progress.emit(Progress(
                self._revision, index.counts, len(index),
                self._matched if self._kind else len(index),
                index.indexed_bytes * 100 // index.file_size,
                index.complete, self._cancelled, filtering, self._error,
            ))

    @Slot(int, int, int)
    def load_page(self, revision: int, start: int, count: int) -> None:
        if revision != self._revision:
            return
        try:
            if self._kind:
                self._matches.seek(start * _NUMBER.size)
                raw = self._matches.read(count * _NUMBER.size)
                if len(raw) != count * _NUMBER.size:
                    raise OSError("Incomplete read from filtered record numbers")
                headers = [self._index.record(number) for number, in _NUMBER.iter_unpack(raw)]
            else:
                headers = self._index.headers(start + 1, count)
            rows = [self._summary(header) for header in headers]
        except (OSError, StdfFormatError) as exc:
            self._fail(exc)
            return
        self.page_ready.emit(revision, start, rows)

    def _summary(self, header: RecordHeader) -> RecordRow:
        if header.name not in ("MIR", "PIR", "PRR", "PTR", "FTR", "MPR", "STR", "TSR", "HBR",
                               "SBR", "SDR", "PCR", "PMR", "WIR", "WRR", "PSR", "BPS", "DTR"):
            return RecordRow(header)
        try:
            fields = decode_fields(header.name, self._index.payload(header), self._index.cpu_type)
        except FieldError as exc:
            return RecordRow(header, description=str(exc), status="Error")
        return RecordRow.from_fields(header, {field.name: field.value for field in fields})

    @Slot(object)
    def load_fields(self, header: RecordHeader) -> None:
        try:
            raw = self._index.payload(header)
        except (OSError, StdfFormatError) as exc:
            self._fail(exc)
            return
        try:
            fields = decode_fields(header.name, raw, self._index.cpu_type)
        except FieldError as exc:
            self.fields_ready.emit(header.number, [Field("RAW_DATA", "raw", raw)], str(exc))
        else:
            self.fields_ready.emit(header.number, fields, "")


class RecordTable(QAbstractTableModel):
    request_page = Signal(int, int, int)
    filter_changed = Signal(int, str)
    columns = ("Record #", "Type", "Head/Site", "Test #", "Name / ID", "Result / Bin", "P/F")

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.revision = 0
        self.kind = ""
        self._rows = 0
        self._pages: OrderedDict[int, list[RecordRow]] = OrderedDict()
        self._pending: set[int] = set()

    def reset_view(self, kind: str = "") -> None:
        self.beginResetModel()
        self.revision += 1
        self.kind = kind
        self._rows = 0
        self._pages.clear()
        self._pending.clear()
        self.endResetModel()
        self.filter_changed.emit(self.revision, kind)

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
        return (row.header.number, row.header.name, row.head_site, row.test,
                row.description, row.result, row.status)[index.column()]
