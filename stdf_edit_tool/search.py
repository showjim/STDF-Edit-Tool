"""Incremental searches in original file order, including interleaved test sites."""

from array import array
from collections import deque
from collections.abc import Iterator, Sequence
from concurrent.futures import CancelledError
from dataclasses import dataclass
from threading import Event

from .fields import Field, FieldError, RecordRow, Value, Verdict, read_fields, test_metadata, test_prefix, verdict
from .index import RecordHeader, RecordIndex


_TESTS = {"PTR", "MPR", "FTR", "STR"}
DUT_RECORDS = _TESTS | {"PIR", "PRR"}
DUT_BOUNDARIES = {"MIR", "MRR", "WIR", "WRR"}


@dataclass(frozen=True, slots=True)
class Query:
    kind: str = ""
    text: str = ""
    test: int | None = None
    head: int | None = None
    site: int | None = None
    part_id: str = ""
    hard_bin: int | None = None
    soft_bin: int | None = None
    failures: bool = False
    include_names: bool = False

    @property
    def filtered(self) -> bool:
        return bool(self.kind or self.text or self.by_part or self.failures
                    or self.test is not None or self.head is not None or self.site is not None)

    @property
    def by_part(self) -> bool:
        return bool(self.part_id) or self.hard_bin is not None or self.soft_bin is not None

    def matches_part(self, values: dict[str, Value]) -> bool:
        return (
            (not self.part_id or self.part_id.casefold() == str(values.get("PART_ID") or "").casefold())
            and (self.hard_bin is None or self.hard_bin == values.get("HARD_BIN"))
            and (self.soft_bin is None or self.soft_bin == values.get("SOFT_BIN"))
        )


def _site(values: dict[str, Value]) -> tuple[int, int] | None:
    head, site = values.get("HEAD_NUM"), values.get("SITE_NUM")
    if isinstance(head, int) and isinstance(site, int):
        return head, site
    return None


def boundary_applies(index: RecordIndex, header: RecordHeader, key: tuple[int, int]) -> bool:
    """Check whether a lot or wafer boundary closes this head/site's open PIR."""
    if header.name in ("MIR", "MRR"):
        return True
    # WIR and WRR identify a head and site group, not an individual site.
    # Only cross a wafer marker when it demonstrably belongs to another scope.
    body = index.payload(header)
    if not body:
        return True
    if body[0] != key[0]:
        return False
    return len(body) < 2 or body[1] == 255 or index.site_group(*key) in (255, body[1])


@dataclass(frozen=True, slots=True)
class DutAttempt:
    numbers: Sequence[int]
    selected_row: int
    result: RecordRow
    coordinates: tuple[int, int] | None
    warning: str = ""


def _nearby(index: RecordIndex, number: int, cancel: Event, *, backwards: bool = False) -> Iterator[RecordHeader]:
    while 1 <= number <= len(index):
        if cancel.is_set():
            raise CancelledError
        if backwards:
            count = min(512, number)
            yield from reversed(index.headers(number - count + 1, count))
            number -= count
        else:
            count = min(512, len(index) - number + 1)
            yield from index.headers(number, count)
            number += count


def site_prefix(index: RecordIndex, header: RecordHeader) -> tuple[int, ...]:
    """Read only the available head/site bytes, independent of verdict and optional fields."""
    offset = 0 if header.name in ("PIR", "PRR") else 5 if header.name == "STR" else 4
    return tuple(index.payload(header)[offset:offset + 2])


def read_dut_record(index: RecordIndex, header: RecordHeader) -> tuple[tuple[int, int], dict[str, Value], str]:
    warning = ""
    try:
        if header.name in _TESTS:
            values, warning = test_metadata(header.name, index.payload(header), index.cpu_type)
        else:
            values = {f.name: f.value for f in read_fields(index, header)}
    except FieldError as exc:
        if header.name != "PRR" or len(exc.decoded) < 3:
            raise FieldError(f"Record #{header.number}: {exc}") from exc
        values = {f.name: f.value for f in exc.decoded}
        warning = str(exc)
    key = _site(values)
    if key is None:
        raise FieldError(f"{header.name} #{header.number} is missing HEAD_NUM or SITE_NUM.")
    return key, values, warning


def find_dut(index: RecordIndex, number: int, cancel: Event) -> DutAttempt:
    """Locate one attempt in the original file, retaining only its row numbers and PRR summary."""
    if not index.complete:
        raise ValueError("Show DUT requires a complete, verified scan.")
    index.check_source()
    selected = index.record(number)
    if selected.name not in DUT_RECORDS:
        raise ValueError(f"{selected.name} is not a DUT record.")
    location = site_prefix(index, selected)
    if len(location) != 2:
        raise FieldError(f"{selected.name} #{number} is missing HEAD_NUM or SITE_NUM.")
    key = location[0], location[1]
    start = number if selected.name == "PIR" else None
    overlap = f"Overlapping PIR records for head {key[0]}, site {key[1]}. Cannot identify one attempt."

    # Check one boundary before the candidate PIR: a second open PIR makes both ambiguous.
    for header in _nearby(index, number - 1, cancel, backwards=True):
        if header.name in DUT_BOUNDARIES and boundary_applies(index, header, key):
            break
        if header.name not in ("PIR", "PRR") or read_dut_record(index, header)[0] != key:
            continue
        if header.name == "PRR":
            break
        if start is not None:
            raise ValueError(overlap)
        start = header.number
    if start is None:
        raise ValueError(f"No matching PIR for {selected.name} #{number}.")

    numbers = array("Q", [start])
    unassigned = 0
    for header in _nearby(index, start + 1, cancel):
        if header.name in DUT_BOUNDARIES and boundary_applies(index, header, key):
            break
        if header.name not in DUT_RECORDS:
            continue
        if header.name in _TESTS:
            location = site_prefix(index, header)
            if location == key:
                numbers.append(header.number)
            elif key[:len(location)] == location:
                unassigned += 1
            continue
        site, values, warning = read_dut_record(index, header)
        if site != key:
            continue
        if header.name == "PIR":
            raise ValueError(overlap)
        numbers.append(header.number)
        if header.name == "PRR":
            x, y = values.get("X_COORD"), values.get("Y_COORD")
            coordinates = (x, y) if isinstance(x, int) and isinstance(y, int) and -32768 not in (x, y) else None
            if unassigned:
                warning = f"Unassigned test records in this span: {unassigned}. {warning}".rstrip()
            return DutAttempt(numbers, numbers.index(number), RecordRow.from_fields(header, values), coordinates, warning)
    raise ValueError(f"No matching PRR for PIR #{start}.")


class Search:
    def __init__(self, query: Query) -> None:
        self.query = query
        self.examined = 0
        self.skipped = 0
        self._text = query.text.casefold()
        self._type_only = query == Query(kind=query.kind)
        self._mapped = 0
        self._open: dict[tuple[int, int], int | None] = {}
        self._parts: dict[tuple[int, int], deque[tuple[int, int]]] = {}

    def _fields(self, index: RecordIndex, header: RecordHeader) -> list[Field] | None:
        try:
            return read_fields(index, header)
        except FieldError as exc:
            if not (self.query.by_part and header.name == "PRR" and header.number <= self._mapped):
                self.skipped += 1
            if header.name == "PRR" and len(exc.decoded) >= 3:
                return list(exc.decoded)
            return None

    def _ready_through(self) -> int:
        return min((n for n in self._open.values() if n is not None), default=self._mapped + 1) - 1

    def _part_limit(self, index: RecordIndex, final: bool) -> int:
        # A part's ID and bins arrive at its PRR, after the test records.
        ready = self._ready_through()
        if ready > self.examined:
            return ready
        if self._mapped < len(index):
            for spans in self._parts.values():
                while spans and spans[0][1] <= self.examined:
                    spans.popleft()
            count = min(4096, len(index) - self._mapped)
            for header in index.headers(self._mapped + 1, count):
                if header.name in DUT_BOUNDARIES:
                    self._open = {key: start for key, start in self._open.items()
                                  if not boundary_applies(index, header, key)}
                    continue
                if header.name not in ("PIR", "PRR"):
                    continue
                try:
                    key, values, warning = read_dut_record(index, header)
                except FieldError:
                    self.skipped += 1
                    known = site_prefix(index, header)
                    self._open = {k: start for k, start in self._open.items() if k[:len(known)] != known}
                    continue
                if warning:
                    self.skipped += 1
                if header.name == "PIR":
                    # An overlapping start makes both spans ambiguous until the next PRR.
                    self._open[key] = None if key in self._open else header.number
                else:
                    start = self._open.pop(key, None)
                    if values.get("PART_FLG") is None:
                        self.skipped += 1
                        continue
                    if self.query.matches_part(values):
                        self._parts.setdefault(key, deque()).append((start or header.number, header.number))
            self._mapped += count
        if final and self._mapped == len(index):
            return self._mapped
        return self._ready_through()

    def _in_part(self, number: int, values: dict[str, Value]) -> bool:
        key = _site(values)
        if key is None:
            return False
        spans = self._parts.get(key)
        while spans and spans[0][1] < number:
            spans.popleft()
        return spans is not None and len(spans) > 0 and spans[0][0] <= number

    def _matches(self, index: RecordIndex, header: RecordHeader) -> bool:
        query = self.query
        if query.kind and header.name != query.kind:
            return False
        if self._type_only:
            return True
        if query.by_part and header.name not in DUT_RECORDS:
            return False
        if query.test is not None and header.name not in _TESTS and header.name != "TSR":
            return False
        if query.failures and header.name not in _TESTS and header.name != "PRR":
            return False
        fields = None
        if header.name in _TESTS:
            try:
                values = test_prefix(header.name, index.payload(header), index.cpu_type)
            except FieldError:
                self.skipped += 1
                return False
        else:
            fields = self._fields(index, header)
            if fields is None:
                return False
            values = {field.name: field.value for field in fields}
        if query.test is not None and values.get("TEST_NUM") != query.test:
            return False
        if query.head is not None and values.get("HEAD_NUM") != query.head:
            return False
        if query.site is not None:
            site = values.get("SITE_NUM")
            if isinstance(site, tuple):
                if query.site not in site:
                    return False
            elif site != query.site:
                return False
        if query.by_part and not self._in_part(header.number, values):
            return False
        if query.failures and verdict(values) is not Verdict.FAIL:
            return False
        if not self._text:
            return True
        if fields is None:
            fields = self._fields(index, header)
            if fields is None:
                return False
        return any(
            field.value is not None and (
                (query.include_names and self._text in field.name.casefold())
                or self._text in field.text.casefold()
            ) for field in fields
        )

    def advance(self, index: RecordIndex, final: bool) -> list[int]:
        """Return another batch of matching one-based record numbers."""
        limit = self._part_limit(index, final) if self.query.by_part else len(index)
        count = min(8192 if self._type_only else 512, limit - self.examined)
        if count <= 0:
            return []
        headers = index.headers(self.examined + 1, count)
        found = [h.number for h in headers if self._matches(index, h)]
        self.examined += count
        return found
