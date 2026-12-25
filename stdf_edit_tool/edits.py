"""Stage text-only changes against original record numbers and verify a new copy."""

import gzip
import os
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from .fields import Field, decode_fields
from .index import RecordHeader, RecordIndex
from .stdf_type_V4_2007_1 import TYPE


EDITABLE = {
    "MIR": ("USER_TXT",),
    "MRR": ("USR_DESC", "EXC_DESC"),
    "WRR": ("USR_DESC", "EXC_DESC"),
    "PRR": ("PART_TXT",),
    "DTR": ("TEXT_DAT",),
}


@dataclass(frozen=True)
class Change:
    number: int
    action: Literal["edit", "insert", "delete"]
    text: str = ""
    field: str = ""


@dataclass(frozen=True)
class Patch:
    header: RecordHeader
    replacement: bytes
    review: tuple[str, ...]


def _text(text: str) -> bytes:
    if not text.isascii() or not all(c.isprintable() for c in text):
        raise ValueError("Use printable ASCII text for STDF descriptions")
    data = text.encode("ascii")
    if len(data) > 255:
        raise ValueError("A single STDF text field can contain at most 255 bytes")
    return bytes([len(data)]) + data


def _initial_sequence(index: RecordIndex) -> int:
    counts = index.counts
    if not index.complete or any(counts.get(kind) != 1 for kind in ("FAR", "MIR", "MRR")):
        raise ValueError("Editing requires a complete scan with one FAR, MIR and MRR")
    if not counts.get("PCR") or index.record(len(index)).name != "MRR":
        raise ValueError("Editing requires a PCR and a final MRR")
    if counts.get("RDR", 0) > 1 or counts.get("VUR", 0) > 1:
        raise ValueError("Unexpected repeated RDR or VUR in the initial sequence")
    last = 0
    for kind in ("FAR", "ATR", "VUR", "MIR", "RDR", "SDR"):
        for _ in range(counts.get(kind, 0)):
            last += 1
            if index.record(last).name != kind:
                raise ValueError(f"Expected {kind} at record {last} in the initial sequence")
    return last


def _missing(field: Field, cpu_type: int) -> bytes:
    # When a previously absent field is added, preceding optional fields
    # must use their STDF missing-value encodings.
    if field.code == "Cn":
        return b"\x00"
    if field.name == "DISP_COD":
        return b" "
    if field.name in ("RTST_CNT", "ABRT_CNT", "GOOD_CNT", "FUNC_CNT"):
        return b"\xff" * 4
    if field.name == "SOFT_BIN":
        return b"\xff\xff"
    if field.name in ("X_COORD", "Y_COORD"):
        return b"\x80\x00" if cpu_type == 1 else b"\x00\x80"
    if field.name == "TEST_T":
        return bytes(4)
    raise ValueError(f"Cannot supply missing required field {field.name}")


def _replace_text(
    index: RecordIndex, header: RecordHeader, raw: bytes, updates: dict[str, str], review: list[str],
) -> bytes:
    fields = decode_fields(header.name, raw, index.cpu_type)
    if fields[-1].name == "EXTRA_BYTES":
        raise ValueError(f"Record {header.number} has unrecognized trailing data")
    if header.name == "MIR" and any(f.name == "JOB_NAM" and f.value is None for f in fields):
        raise ValueError("Cannot edit a MIR with missing required fields")
    body = bytearray(raw)
    padding: list[str] = []
    last = max(i for i, f in enumerate(fields) if f.name in updates)
    for field in reversed(fields[:last + 1]):
        start = field.offset
        if field.name in updates:
            value = updates[field.name]
            if field.value == value:
                raise ValueError(f"{field.name} is unchanged. Use Undo to remove a pending edit.")
            end = start if field.value is None else start + 1 + raw[start]
            body[start:end] = _text(value)
            old = "not stored" if field.value is None else repr(field.value)
            review.append(f"#{header.number} {header.name}.{field.name}: {old} -> {value!r}")
        elif field.value is None:
            body[start:start] = _missing(field, index.cpu_type)
            padding.append(field.name)
    if padding:
        review.append(f"#{header.number} Encode missing values before the new text: "
                      + ", ".join(reversed(padding)))
    decoded = {f.name: f.value for f in decode_fields(header.name, bytes(body), index.cpu_type)}
    if any(decoded[key] != value for key, value in updates.items()):
        raise ValueError(f"Cannot verify the new fields in record {header.number}")
    return bytes(body)


def prepare(index: RecordIndex, changes: list[Change]) -> list[Patch]:
    """Validate the entire plan before presenting it for confirmation."""
    if not changes:
        return []
    index.check_source()
    initial_end = _initial_sequence(index)
    grouped: dict[int, list[Change]] = defaultdict(list)
    for change in changes:
        if not 1 <= change.number <= len(index):
            raise ValueError(f"No original record #{change.number}")
        grouped[change.number].append(change)

    patches = []
    for number in sorted(grouped):
        header = index.record(number)
        raw = index.payload(header)
        updates: dict[str, str] = {}
        additions = bytearray()
        delete = False
        review: list[str] = []
        for change in grouped[number]:
            if change.action == "edit":
                if change.field not in EDITABLE.get(header.name, ()):
                    raise ValueError(f"{header.name}.{change.field} is read-only")
                updates[change.field] = change.text
            elif change.action == "delete":
                if header.name != "DTR" or delete:
                    raise ValueError("Only an existing, unmodified DTR can be deleted once")
                if not raw or raw[0] != len(raw) - 1:
                    raise ValueError(f"Cannot delete malformed DTR #{number}")
                review.append(f"#{number} Delete DTR: {raw[1:].decode('ascii', 'backslashreplace')!r}")
                delete = True
            elif change.action == "insert":
                if number < initial_end or number == len(index):
                    raise ValueError("Insert DTR after the initial records and before MRR")
                if header.name in ("STR", "PSR", "CDR", "NMR") and (not raw or raw[0] & 1):
                    raise ValueError("Cannot insert a DTR inside a continuation sequence")
                if not change.text:
                    raise ValueError("Enter some text for the new DTR")
                spec = TYPE["DTR"]
                additions.extend(index.encode_record(spec["rec_typ"], spec["rec_sub"], _text(change.text)))
                review.append(f"After #{number} add DTR: {change.text!r}")
            else:
                raise ValueError(f"Unknown edit action: {change.action}")
        if delete and updates:
            raise ValueError("Undo the pending edit or deletion before changing this DTR")
        if updates:
            raw = _replace_text(index, header, raw, updates, review)
        record = b"" if delete else index.encode_record(header.rec_typ, header.rec_sub, raw)
        patches.append(Patch(header, record + additions, tuple(review)))
    return patches


def _chunks(index: RecordIndex, patches: list[Patch]) -> Iterator[bytes]:
    position = 0
    for patch in patches:
        yield from _unchanged(index, position, patch.header.offset)
        yield patch.replacement
        position = patch.header.offset + 4 + patch.header.rec_len
    yield from _unchanged(index, position, index.file_size)


def _unchanged(index: RecordIndex, position: int, end: int) -> Iterator[bytes]:
    while position < end:
        block = index.read_bytes(position, min(1024 * 1024, end - position))
        yield block
        position += len(block)


def save_copy(
    index: RecordIndex, changes: list[Change], target: Path,
    progress: Callable[[int], None] | None = None,
) -> None:
    """Publish a new file only after reopening and checking every byte."""
    if not changes:
        raise ValueError("There are no changes to save")
    if target.exists():
        raise FileExistsError("Choose a new filename. Existing files cannot be overwritten.")
    suffix = target.suffix.lower()
    if suffix not in (".std", ".stdf", ".gz"):
        raise ValueError("Use a .std, .stdf or .gz filename")
    patches = prepare(index, changes)
    size = index.file_size + sum(len(p.replacement) - 4 - p.header.rec_len for p in patches)
    temp = NamedTemporaryFile(dir=target.parent, prefix=".stdf-", delete=False)
    path = Path(temp.name)
    try:
        done = 0
        with temp, (
            gzip.GzipFile(filename="", fileobj=temp, mode="wb", mtime=0)
            if suffix == ".gz" else nullcontext(temp)
        ) as stream:
            for block in _chunks(index, patches):
                stream.write(block)
                done += len(block)
                if progress:
                    progress(done * 50 // size)

        with gzip.open(path, "rb") if suffix == ".gz" else path.open("rb") as saved:
            for block in _chunks(index, patches):
                if saved.read(len(block)) != block:
                    raise OSError("Saved data did not match the reviewed changes")
                done += len(block)
                if progress:
                    progress(done * 50 // size)
            if saved.read(1):
                raise OSError("Unexpected bytes at the end of the saved file")
        index.check_source()
        # Neither operation will replace a file created since the initial check.
        if os.name == "nt":
            path.rename(target)
        else:
            os.link(path, target)
    except (EOFError, zlib.error) as exc:
        raise OSError(f"Could not verify the compressed copy: {exc}") from exc
    finally:
        path.unlink(missing_ok=True)
