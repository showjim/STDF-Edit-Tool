"""Stream a confirmed set of original record numbers to a new local CSV."""

import csv
import os
import zlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from .attempts import WorkSlice
from .fields import RecordSummaries
from .formatting import CSV_COLUMNS, csv_cells
from .index import RecordIndex
from .search import Query
from .storage import local_directory, publish_new


@dataclass(frozen=True, slots=True)
class CsvSelection:
    revision: int
    query: Query
    count: int


class CsvDestinationError(ValueError):
    """The same selection can be exported to a different destination."""


def export_csv(
    index: RecordIndex, selection: CsvSelection, numbers: Iterable[int], target: Path,
    *, cancel: Event | None = None, progress: Callable[[int], None] | None = None,
) -> str | None:
    """Publish the filtered matches once. Return a warning only if cleanup then fails."""
    if not index.complete:
        raise ValueError("CSV export requires a complete, verified scan.")
    if not selection.query.filtered or selection.count <= 0:
        raise ValueError("Apply a filter with at least one result before exporting.")
    if target.suffix.lower() != ".csv" or ":" in target.name:
        raise CsvDestinationError("Choose a new .csv filename.")
    parent = local_directory(target.parent)
    if parent is None:
        raise CsvDestinationError("Choose an existing local folder outside network and cloud-sync locations.")
    target = parent / target.name
    if target.exists() or target.is_symlink():
        raise FileExistsError("Choose a new CSV filename. Existing files cannot be overwritten.")

    work = WorkSlice(cancel)
    last = -1

    def report(percent: int) -> None:
        nonlocal last
        if progress and percent != last:
            progress(percent)
            last = percent
        work.check()

    report(0)
    index.check_source()
    summaries = RecordSummaries(index)

    def write_rows(staged: Path) -> None:
        with staged.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(CSV_COLUMNS)
            previous = written = 0
            for written, number in enumerate(numbers, 1):
                if written > selection.count or not previous < number <= len(index):
                    raise ValueError("The filtered results changed. Run Find again.")
                writer.writerow(csv_cells(summaries.data(index.record(number))))
                previous = number
                report(written * 90 // selection.count)
            if written != selection.count:
                raise ValueError("The filtered result count changed. Run Find again.")
            stream.flush()
            os.fsync(stream.fileno())

    checked = 0

    def verifying(length: int) -> None:
        nonlocal checked
        checked += length
        report(90 + min(9, checked * 10 // index.file_size))

    def final_check() -> None:
        report(100)
        index.check_source()
        work.check()

    published = False
    try:
        with TemporaryDirectory(dir=parent, prefix=".stdf-export-") as folder:
            staged = Path(folder) / "records.csv"
            write_rows(staged)
            try:
                index.verify_source(verifying)
            except (EOFError, zlib.error) as exc:
                raise OSError("The original compressed file changed. Reopen it to continue.") from exc
            publish_new(staged, target, final_check=final_check)
            published = True
    except OSError as exc:
        if not published:
            raise
        return f"Warning: Could not remove the temporary folder: {exc}"
    return None
