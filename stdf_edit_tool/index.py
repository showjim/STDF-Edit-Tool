"""Incremental, read-only indexing of uncompressed STDF V4 and V4-2007.1 files."""

from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from io import SEEK_CUR, SEEK_END
from pathlib import Path
from struct import Struct
from tempfile import SpooledTemporaryFile
from typing import IO, NamedTuple

from .stdf_type_V4_2007_1 import TYPE


_NAMES = {(spec["rec_typ"], spec["rec_sub"]): name for name, spec in TYPE.items()}
_ENTRY = Struct("<QHBB")  # 64-bit file offset followed by the three header fields.
_MEMORY_LIMIT = 8 * 1024 * 1024


def _name(rec_typ: int, rec_sub: int) -> str:
    return _NAMES.get((rec_typ, rec_sub)) or f"{rec_typ}/{rec_sub}"


class RecordHeader(NamedTuple):
    number: int
    offset: int
    rec_len: int
    rec_typ: int
    rec_sub: int

    @property
    def name(self) -> str:
        return _name(self.rec_typ, self.rec_sub)


class StdfFormatError(ValueError):
    def __init__(self, offset: int, reason: str) -> None:
        self.offset = offset
        super().__init__(f"{reason} at byte {offset}")


def _header_format(far: bytes) -> Struct:
    if len(far) < 6:
        raise StdfFormatError(0, "Truncated file attributes record (FAR)")
    if far[2:4] != b"\x00\x0a":
        raise StdfFormatError(0, "Expected a file attributes record (FAR)")
    cpu_type, version = far[4:6]
    if version != 4:
        raise StdfFormatError(0, f"Unsupported STDF version {version}")
    if cpu_type not in (0, 1, 2):
        raise StdfFormatError(0, f"Unsupported FAR CPU_TYPE {cpu_type}")
    header = Struct(">HBB" if cpu_type == 1 else "<HBB")
    if header.unpack_from(far)[0] != 2:
        raise StdfFormatError(0, "Invalid FAR length for this CPU_TYPE")
    return header


class RecordIndex:
    """Use open_index() and query completed records between scan batches."""

    def __init__(self, source: IO[bytes], entries: IO[bytes]) -> None:
        self._source = source
        self._entries = entries
        far = source.read(6)
        self._header = _header_format(far)
        self.cpu_type = far[4]
        self.file_size = source.seek(0, SEEK_END)
        self.indexed_bytes = 0
        self._count = 0
        self._counts: Counter[tuple[int, int]] = Counter()

    def __len__(self) -> int:
        return self._count

    @property
    def complete(self) -> bool:
        return self.indexed_bytes == self.file_size

    @property
    def counts(self) -> dict[str, int]:
        return {_name(*code): count for code, count in self._counts.items()}

    def scan(self, max_records: int | None = None) -> None:
        """Append up to max_records headers, or scan to EOF if omitted."""
        if max_records is not None and max_records < 1:
            raise ValueError("max_records must be positive")
        stop = self._count + max_records if max_records is not None else None
        self._source.seek(self.indexed_bytes)
        self._entries.seek(0, SEEK_END)

        while not self.complete and (stop is None or self._count < stop):
            offset = self.indexed_bytes
            raw = self._source.read(self._header.size)
            if len(raw) != self._header.size:
                raise StdfFormatError(offset, "Truncated record header")
            length, rec_typ, rec_sub = self._header.unpack(raw)
            end = offset + self._header.size + length
            if end > self.file_size:
                raise StdfFormatError(offset, "Truncated record body")

            self._source.seek(length, SEEK_CUR)
            self._entries.write(_ENTRY.pack(offset, length, rec_typ, rec_sub))
            self._counts[rec_typ, rec_sub] += 1
            self._count += 1
            self.indexed_bytes = end

    def record(self, number: int) -> RecordHeader:
        """Look up a one-based record number in the original file order."""
        return self.headers(number, 1)[0]

    def payload(self, header: RecordHeader) -> bytes:
        """Read one body, without changing the next scan position."""
        self._source.seek(header.offset)
        raw = self._source.read(self._header.size + header.rec_len)
        if (len(raw) != self._header.size + header.rec_len
                or self._header.unpack_from(raw) != (header.rec_len, header.rec_typ, header.rec_sub)):
            raise StdfFormatError(header.offset, "Record changed after indexing")
        return raw[self._header.size:]

    def headers(self, first: int, count: int) -> list[RecordHeader]:
        """Read a contiguous page of indexed headers in one operation."""
        if count < 1 or first < 1 or first + count - 1 > self._count:
            raise IndexError(f"Requested records outside the {self._count} indexed records")
        self._entries.seek((first - 1) * _ENTRY.size)
        page = self._entries.read(count * _ENTRY.size)
        if len(page) != count * _ENTRY.size:
            raise OSError("Incomplete read from the temporary record index")
        return [
            RecordHeader(number, offset, length, rec_typ, rec_sub)
            for number, (offset, length, rec_typ, rec_sub) in enumerate(_ENTRY.iter_unpack(page), first)
        ]


@contextmanager
def open_index(path: str | Path) -> Generator[RecordIndex, None, None]:
    """Open a blank index and release its temporary storage on exit."""
    path = Path(path)
    if path.suffix.lower() not in (".std", ".stdf"):
        raise ValueError("Expected an uncompressed .std or .stdf file")
    with path.open("rb") as source, SpooledTemporaryFile(max_size=_MEMORY_LIMIT) as entries:
        yield RecordIndex(source, entries)
