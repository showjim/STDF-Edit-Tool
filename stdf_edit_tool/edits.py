"""Stage text-only changes against original record numbers and verify a new copy."""

import gzip
import os
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from .fields import Field, decode_fields, read_fields
from .index import FILE_SUFFIXES, LOCAL_TEMP, RecordHeader, RecordIndex, open_index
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


def can_delete(header: RecordHeader | None) -> bool:
    return header is not None and header.name == "DTR"


def _encode_text(text: str) -> bytes:
    if not text.isascii() or not all(c.isprintable() for c in text):
        raise ValueError("Use printable ASCII text for STDF descriptions")
    data = text.encode("ascii")
    if len(data) > 255:
        raise ValueError("A single STDF text field can contain at most 255 bytes")
    return bytes([len(data)]) + data


def initial_sequence_end(index: RecordIndex) -> int:
    """Check edit eligibility and return the last protected header position."""
    if index.recovery_warning:
        raise ValueError(index.recovery_warning)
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
    if fields[-1].code == "raw":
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
            body[start:end] = _encode_text(value)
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
    initial_end = initial_sequence_end(index)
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
                if not can_delete(header) or delete:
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
                additions.extend(index.encode_record(spec["rec_typ"], spec["rec_sub"], _encode_text(change.text)))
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


def _verify_fields(index: RecordIndex, old: RecordHeader, saved: RecordIndex, new: RecordHeader,
                   updates: dict[str, str]) -> None:
    original = index.payload(old)
    written = saved.payload(new)
    if not updates:
        if original != written:
            raise OSError(f"Copy verification failed at unchanged record #{old.number}")
        return
    before = decode_fields(old.name, original, index.cpu_type)
    after = decode_fields(new.name, written, saved.cpu_type)
    if [f.name for f in before] != [f.name for f in after]:
        raise OSError(f"Copy verification failed: unexpected fields in record #{old.number}")
    last_edit = max(i for i, field in enumerate(before) if field.name in updates)
    for i, (src, dst) in enumerate(zip(before, after)):
        if src.name in updates:
            if dst.value != updates[src.name]:
                raise OSError(f"Copy verification failed for #{old.number} {src.name}")
        else:
            src_end = before[i + 1].offset if i + 1 < len(before) else len(original)
            dst_end = after[i + 1].offset if i + 1 < len(after) else len(written)
            expected = original[src.offset:src_end]
            if i < last_edit and src.value is None and dst.value is not None:
                expected = _missing(src, index.cpu_type)
            if written[dst.offset:dst_end] != expected:
                raise OSError(f"Copy verification failed: #{old.number} {src.name} changed")


def _verify_copy(index: RecordIndex, changes: list[Change], path: Path, progress: Callable[[int], None]) -> None:
    """Check the saved record stream against the requested operations, not the writer's patches."""
    grouped: dict[int, list[Change]] = defaultdict(list)
    for change in changes:
        grouped[change.number].append(change)
    delta = sum((c.action == "insert") - (c.action == "delete") for c in changes)
    with open_index(path, on_decompress=lambda *_: progress(50)) as saved:
        if saved.recovery_warning:
            raise OSError(f"Copy verification failed: {saved.recovery_warning}")
        while not saved.complete:
            saved.scan(4096)
            progress(50 + saved.indexed_bytes * 20 // saved.file_size)
        expected_counts = index.counts
        expected_counts["DTR"] = expected_counts.get("DTR", 0) + delta
        if not expected_counts["DTR"]:
            del expected_counts["DTR"]
        if len(saved) != len(index) + delta or saved.counts != expected_counts:
            raise OSError("Copy verification failed: unexpected record counts")

        source_pos = output_pos = shift = 0

        def compare_until(end: int) -> None:
            nonlocal source_pos, output_pos
            while source_pos < end:
                size = min(1024 * 1024, end - source_pos)
                if index.read_bytes(source_pos, size) != saved.read_bytes(output_pos, size):
                    raise OSError(f"Copy verification failed near original byte {source_pos}")
                source_pos += size
                output_pos += size
                progress(70 + source_pos * 20 // index.file_size)

        for number, actions in sorted(grouped.items()):
            old = index.record(number)
            compare_until(old.offset)
            source_pos = old.offset + 4 + old.rec_len
            if any(c.action == "delete" for c in actions):
                shift -= 1
            else:
                new = saved.record(number + shift)
                if new.offset != output_pos or new.name != old.name:
                    raise OSError(f"Copy verification failed at record #{number}")
                updates = {c.field: c.text for c in actions if c.action == "edit"}
                _verify_fields(index, old, saved, new, updates)
                output_pos += 4 + new.rec_len
            for change in actions:
                if change.action == "insert":
                    shift += 1
                    added = saved.record(number + shift)
                    fields = read_fields(saved, added)
                    if (added.offset != output_pos or added.name != "DTR"
                            or len(fields) != 1 or fields[0].value != change.text):
                        raise OSError(f"Copy verification failed for DTR after #{number}")
                    output_pos += 4 + added.rec_len
        compare_until(index.file_size)
        if output_pos != saved.file_size:
            raise OSError("Copy verification failed: unexpected file length")


def save_copy(
    index: RecordIndex, changes: list[Change], target: Path,
    progress: Callable[[int], None] | None = None, *, reviewed: tuple[Patch, ...] | None = None,
) -> None:
    """Publish a new file only after reopening and checking every byte."""
    if not changes:
        raise ValueError("There are no changes to save")
    if target.exists():
        raise FileExistsError("Choose a new filename. Existing files cannot be overwritten.")
    suffix = target.suffix.lower()
    if suffix not in FILE_SUFFIXES:
        raise ValueError("Use a .std, .stdf or .gz filename")
    patches = prepare(index, changes)
    if reviewed is not None and tuple(patches) != reviewed:
        raise OSError("The original file changed after review. Reopen it before editing.")
    size = index.file_size + sum(len(p.replacement) - 4 - p.header.rec_len for p in patches)

    def report(percent: int) -> None:
        if progress:
            progress(percent)

    with TemporaryDirectory(dir=LOCAL_TEMP, prefix="stdf-copy-") as folder:
        path = Path(folder) / ("verified" + suffix)
        if target.parent.stat().st_dev != path.parent.stat().st_dev:
            raise OSError("Save to the same local drive as the temporary folder, then move the verified copy.")
        done = 0
        with path.open("xb") as temp, (
            gzip.GzipFile(filename="", fileobj=temp, mode="wb", mtime=0)
            if suffix == ".gz" else nullcontext(temp)
        ) as stream:
            for block in _chunks(index, patches):
                stream.write(block)
                done += len(block)
                report(done * 50 // size)

        _verify_copy(index, changes, path, report)
        checked = 0

        def check_progress(length: int) -> None:
            nonlocal checked
            checked += length
            report(90 + checked * 10 // index.file_size)

        try:
            index.verify_source(check_progress)
        except (EOFError, zlib.error) as exc:
            raise OSError("The original compressed file changed. Reopen it before editing.") from exc
        # Neither operation will replace a file created since the initial check.
        if os.name == "nt":
            path.rename(target)
        else:
            os.link(path, target)
