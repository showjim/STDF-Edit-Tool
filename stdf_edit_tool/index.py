"""Incremental, read-only indexing of STDF V4 and V4-2007.1 files."""

import gzip
import os
import zlib
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from io import SEEK_END
from pathlib import Path
from struct import Struct
from tempfile import SpooledTemporaryFile, TemporaryFile, gettempdir
from typing import IO, NamedTuple

from .stdf_type_V4_2007_1 import TYPE


_NAMES = {(spec["rec_typ"], spec["rec_sub"]): name for name, spec in TYPE.items()}
_ENTRY = Struct("<QHBB")  # 64-bit file offset followed by the three header fields.
_MEMORY_LIMIT = 8 * 1024 * 1024
FILE_SUFFIXES = (".std", ".stdf", ".gz")
FILE_FILTER = "STDF files (" + " ".join(f"*{suffix}" for suffix in FILE_SUFFIXES) + ")"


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
        self._test_num = Struct(">I" if self.cpu_type == 1 else "<I")
        self._first_test: dict[tuple[int, int], int] = {}
        self._site_groups: dict[tuple[int, int], int] = {}
        self.file_size = source.seek(0, SEEK_END)
        self.indexed_bytes = 0
        self.recovery_warning = ""
        self._count = 0
        self._counts: Counter[tuple[int, int]] = Counter()
        self._original: tuple[Path, os.stat_result] | None = None
        self._content = sha256()

    def __len__(self) -> int:
        return self._count

    @property
    def complete(self) -> bool:
        return self.indexed_bytes == self.file_size and not self.recovery_warning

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

        while self.indexed_bytes < self.file_size and (stop is None or self._count < stop):
            offset = self.indexed_bytes
            raw = self._source.read(self._header.size)
            if len(raw) != self._header.size:
                raise StdfFormatError(offset, "Truncated record header")
            length, rec_typ, rec_sub = self._header.unpack(raw)
            end = offset + self._header.size + length
            if end > self.file_size:
                raise StdfFormatError(offset, "Truncated record body")

            body = self._source.read(length)
            if len(body) != length:
                raise StdfFormatError(offset, "Truncated record body")
            self._content.update(raw)
            self._content.update(body)
            if rec_typ == 15 and rec_sub in (10, 15) and length >= self._test_num.size:
                test, = self._test_num.unpack_from(body)
                self._first_test.setdefault((rec_sub, test), self._count + 1)
            elif rec_typ == 1 and rec_sub == 80 and length >= 3 and length >= 3 + body[2]:
                # SDR starts with HEAD_NUM, SITE_GRP, SITE_CNT and that many U*1 sites.
                head, group, count = body[:3]
                for site in body[3:3 + count]:
                    if self._site_groups.setdefault((head, site), group) != group:
                        self._site_groups[head, site] = 255
            self._entries.write(_ENTRY.pack(offset, length, rec_typ, rec_sub))
            self._counts[rec_typ, rec_sub] += 1
            self._count += 1
            self.indexed_bytes = end
        if self.indexed_bytes == self.file_size and self.recovery_warning:
            raise StdfFormatError(self.indexed_bytes, "End of unverified gzip data")

    def first_test(self, header: RecordHeader, test: int) -> int | None:
        """PTR and MPR defaults are separate and follow file order, not display order."""
        return self._first_test.get((header.rec_sub, test))

    def site_group(self, head: int, site: int) -> int:
        """Return the SDR group, or the STDF unknown value for missing or conflicting mappings."""
        return self._site_groups.get((head, site), 255)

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

    def check_source(self) -> None:
        if self._original is not None:
            path, before = self._original
            now = path.stat()
            if (not os.path.samestat(before, now) or before.st_size != now.st_size
                    or before.st_mtime_ns != now.st_mtime_ns):
                raise OSError("The original file changed. Reopen it before editing.")

    def verify_source(self, progress: Callable[[int], None]) -> None:
        """Reopen the original, not the possibly buffered handle used to browse it."""
        self.check_source()
        if self._original is None:
            raise ValueError("Cannot verify a source that has no file path")
        path, _ = self._original
        digest = sha256()
        with gzip.open(path, "rb") if path.suffix.lower() == ".gz" else path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
                progress(len(block))
        if digest.digest() != self._content.digest():
            raise OSError("The original file changed. Reopen it before editing.")
        self.check_source()

    def read_bytes(self, offset: int, size: int) -> bytes:
        self._source.seek(offset)
        data = self._source.read(size)
        if len(data) != size:
            raise OSError(f"Could not read {size} bytes at offset {offset}")
        return data

    def encode_record(self, rec_typ: int, rec_sub: int, payload: bytes) -> bytes:
        if len(payload) > 65535:
            raise ValueError("The edited record would exceed 65,535 bytes of data")
        return self._header.pack(len(payload), rec_typ, rec_sub) + payload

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


class _LocalTempDir(os.PathLike[str]):
    """Spooled buffers resolve this path only if they need disk space."""

    def __fspath__(self) -> str:
        roots = [Path(value).resolve() for key in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")
                 if (value := os.getenv(key))]
        candidates = [Path(gettempdir())]
        if local := os.getenv("LOCALAPPDATA"):
            candidates.append(Path(local) / "Temp")
        for candidate in candidates:
            if candidate.drive.startswith("\\\\"):
                continue
            directory = candidate.resolve()
            if directory.drive.startswith("\\\\") or any(directory.is_relative_to(root) for root in roots):
                continue
            if any(part.casefold().startswith(("onedrive", "dropbox", "google drive", "icloud drive"))
                   for part in directory.parts):
                continue
            if directory.is_dir():
                return str(directory)
        raise OSError("Choose a local temporary directory outside synced folders for STDF processing")


LOCAL_TEMP = _LocalTempDir()


def _unpack(source: IO[bytes], target: IO[bytes], progress: Callable[[int, int], None] | None) -> str:
    size = source.seek(0, SEEK_END)
    source.seek(0)
    warning = ""
    try:
        with gzip.GzipFile(fileobj=source, mode="rb") as compressed:
            while True:
                if progress:
                    progress(source.tell(), size)
                # read1 returns available bytes before a later trailer check can fail.
                block = compressed.read1(1024 * 1024)
                if not block:
                    break
                target.write(block)
    except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
        if target.tell() < 6:
            raise StdfFormatError(0, f"Invalid gzip stream: {exc}") from exc
        warning = f"Damaged gzip: {exc}. Recovered records are unverified and read-only."
    target.seek(0)
    return warning


@contextmanager
def open_index(
    path: str | Path, *, on_decompress: Callable[[int, int], None] | None = None,
) -> Generator[RecordIndex, None, None]:
    """Open an index. Offsets always refer to the uncompressed stream."""
    path = Path(path)
    if path.suffix.lower() not in FILE_SUFFIXES:
        raise ValueError("Expected a .std, .stdf or gzip-compressed STDF file")
    with ExitStack() as stack:
        source: IO[bytes] = stack.enter_context(path.open("rb"))
        original = (path.absolute(), os.fstat(source.fileno()))
        warning = ""
        if path.suffix.lower() == ".gz":
            unpacked = stack.enter_context(TemporaryFile(mode="w+b", dir=LOCAL_TEMP))
            warning = _unpack(source, unpacked, on_decompress)
            source = unpacked
        entries = stack.enter_context(SpooledTemporaryFile(max_size=_MEMORY_LIMIT, dir=LOCAL_TEMP))
        index = RecordIndex(source, entries)
        index.recovery_warning = warning
        index._original = original
        yield index
