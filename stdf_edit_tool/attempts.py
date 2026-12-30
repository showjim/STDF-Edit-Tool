"""Read-only, per-attempt accounting for the failure summary."""

import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import CancelledError
from dataclasses import dataclass, field, replace
from enum import StrEnum
from heapq import merge
from itertools import islice
from threading import Event
from typing import Literal, TypeVar

from .fields import FieldError, Value, Verdict, read_fields, verdict
from .index import RecordHeader, RecordIndex
from .search import DUT_BOUNDARIES, DUT_RECORDS, boundary_applies, read_dut_record, site_prefix


_Item = TypeVar("_Item")


class WorkSlice:
    """Give the UI a chance to process Cancel without sleeping on every batch."""

    def __init__(self, cancel: Event | None) -> None:
        self.cancel = cancel
        self._last = time.monotonic()

    def check(self) -> None:
        if self.cancel is None:
            return
        if time.monotonic() - self._last >= 0.015:
            time.sleep(0.001)
            self._last = time.monotonic()
        if self.cancel.is_set():
            raise CancelledError

    def ordered(
        self, items: Iterable[_Item], key: Callable[[_Item], tuple], *, reverse: bool = False,
    ) -> Iterator[_Item]:
        """Merge bounded sorted runs so a large ordering operation remains cancellable."""
        source = iter(items)
        runs = []
        while batch := list(islice(source, 4096)):
            self.check()
            batch.sort(key=key, reverse=reverse)
            runs.append(batch)
        for i, item in enumerate(merge(*runs, key=key, reverse=reverse)):
            if i % 1024 == 0:
                self.check()
            yield item
        self.check()


class Evidence(StrEnum):
    UNRELIABLE = "Unreliable attribution"
    NO_TESTS = "No test records"
    NO_FAILURE = "Tests without an explicit failure"
    FIRST_FAILURE = "First recorded failure"


@dataclass(frozen=True, slots=True)
class FailedTest:
    record: int
    kind: str
    test_num: int
    name: str
    inconsistent_names: bool = False


@dataclass(frozen=True, slots=True)
class Attempt:
    prr: int
    pir: int | None
    head: int
    site: int
    hard_bin: int | None
    soft_bin: int | None
    outcome: Verdict
    test_count: int
    first_failure: FailedTest | None
    issue: str
    conflict: bool

    @property
    def evidence(self) -> Evidence | None:
        if self.outcome is not Verdict.FAIL:
            return None
        if self.issue:
            return Evidence.UNRELIABLE
        if self.first_failure is not None:
            return Evidence.FIRST_FAILURE
        return Evidence.NO_FAILURE if self.test_count else Evidence.NO_TESTS


@dataclass(slots=True)
class AttemptLog:
    attempts: list[Attempt] = field(default_factory=list)
    incomplete_pirs: list[int] = field(default_factory=list)
    unreadable: dict[int, str] = field(default_factory=dict)
    unassigned_tests: int = 0


@dataclass(frozen=True, slots=True)
class AttemptFilter:
    """A summary scope or a further selection within that scope."""

    head_site: tuple[int, int] | None = None
    bin: tuple[Literal["hard", "soft"], int | None] | None = None
    outcome: Verdict | None = None
    evidence: Evidence | None = None
    test: tuple[str, int] | None = None
    conflicts: bool = False

    def matches(self, attempt: Attempt) -> bool:
        if self.head_site is not None and self.head_site != (attempt.head, attempt.site):
            return False
        if self.bin is not None:
            kind, number = self.bin
            if number != (attempt.hard_bin if kind == "hard" else attempt.soft_bin):
                return False
        if self.outcome is not None and attempt.outcome is not self.outcome:
            return False
        if self.evidence is not None and attempt.evidence is not self.evidence:
            return False
        if self.test is not None:
            failure = attempt.first_failure
            if attempt.evidence is not Evidence.FIRST_FAILURE or failure is None:
                return False
            if self.test != (failure.kind, failure.test_num):
                return False
        return not self.conflicts or attempt.conflict


@dataclass(slots=True)
class _Pending:
    pir: int
    overlap: bool = False
    tests: int = 0
    failure: FailedTest | None = None
    gap: int | None = None


def _bin(value: Value) -> int | None:
    return value if isinstance(value, int) and value != 65535 else None


_TSR_TYPES = {"P": "PTR", "M": "MPR", "F": "FTR", "S": "STR"}


class _Labels:
    """Keep at most one candidate per identity; an empty candidate means conflicting names."""

    def __init__(self) -> None:
        self.tests: dict[tuple[str, int], tuple[int, str]] = {}
        self.synopses: dict[tuple[str, int, tuple[int, int] | None], str] = {}

    def test(self, header: RecordHeader, number: int, name: str) -> None:
        key = (header.name, number)
        first, previous = self.tests.setdefault(key, (header.number, name))
        if previous and previous != name:
            self.tests[key] = (first, "")

    def synopsis(self, values: dict[str, Value]) -> None:
        kind = _TSR_TYPES.get(str(values.get("TEST_TYP")))
        number, name = values.get("TEST_NUM"), values.get("TEST_NAM")
        head, site = values.get("HEAD_NUM"), values.get("SITE_NUM")
        if not kind or not isinstance(number, int) or not isinstance(name, str) or not name.strip():
            return
        if not isinstance(head, int) or not isinstance(site, int):
            return
        key = (kind, number, None if head == 255 else (head, site))
        if self.synopses.setdefault(key, name) != name:
            self.synopses[key] = ""

    def resolve(self, attempt: Attempt) -> Attempt:
        failure = attempt.first_failure
        if failure is None or failure.name:
            return attempt
        key = (failure.kind, failure.test_num)
        candidates = set()
        earlier = self.tests.get(key)
        if earlier and earlier[0] < failure.record:
            candidates.add(earlier[1])
        for scope in (None, (attempt.head, attempt.site)):
            label = self.synopses.get((*key, scope))
            if label is not None:
                candidates.add(label)
        if not candidates:
            return attempt
        name = candidates.pop() if len(candidates) == 1 else ""
        return replace(attempt, first_failure=replace(failure, name=name, inconsistent_names=not name))


class _Collector:
    def __init__(self, index: RecordIndex) -> None:
        self.index = index
        self.log = AttemptLog()
        self.labels = _Labels()
        self.pending: dict[tuple[int, int], _Pending] = {}

    def abandon(self, key: tuple[int, int]) -> None:
        part = self.pending.pop(key)
        self.log.incomplete_pirs.append(part.pir)
        self.log.unassigned_tests += part.tests

    def _unreadable(self, header: RecordHeader, error: FieldError) -> None:
        self.log.unreadable[header.number] = str(error)
        marker = header.name in ("PIR", "PRR")
        known = site_prefix(self.index, header)
        for key, part in list(self.pending.items()):
            if key[:len(known)] != known:
                continue
            if marker:
                self.abandon(key)
            elif part.failure is None and part.gap is None:
                part.gap = header.number

    def _test(self, header: RecordHeader, key: tuple[int, int], values: dict[str, Value]) -> None:
        number = values["TEST_NUM"]
        if not isinstance(number, int):
            raise FieldError(f"{header.name} #{header.number} is missing TEST_NUM.")
        label = values.get("TEST_TXT")
        if isinstance(label, str) and label.strip():
            self.labels.test(header, number, label)
        part = self.pending.get(key)
        if part is None or part.overlap:
            self.log.unassigned_tests += 1
            return
        part.tests += 1
        if part.failure is not None or verdict(values) is not Verdict.FAIL:
            return
        name = str(label or values.get("VECT_NAM") or "")
        part.failure = FailedTest(header.number, header.name, number, name)

    def _finish(self, header: RecordHeader, key: tuple[int, int], values: dict[str, Value]) -> None:
        outcome = verdict(values)
        if outcome is Verdict.NONE:
            raise FieldError(f"PRR #{header.number} is missing PART_FLG.")
        part = self.pending.pop(key, None)
        issue = ""
        if part is None:
            issue = "No matching PIR"
        elif part.overlap:
            issue = "Overlapping PIR records"
        elif part.gap is not None:
            issue = f"Unreadable test #{part.gap} could hide an earlier failure"
        self.log.attempts.append(Attempt(
            prr=header.number, pir=part.pir if part and not part.overlap else None,
            head=key[0], site=key[1], hard_bin=_bin(values.get("HARD_BIN")), soft_bin=_bin(values.get("SOFT_BIN")),
            outcome=outcome, test_count=part.tests if part else 0,
            first_failure=part.failure if part and not issue else None, issue=issue,
            conflict=outcome is Verdict.PASS and part is not None and part.failure is not None,
        ))

    def accept(self, header: RecordHeader) -> None:
        if header.name == "TSR":
            try:
                self.labels.synopsis({f.name: f.value for f in read_fields(self.index, header)})
            except FieldError as exc:
                self.log.unreadable[header.number] = str(exc)
            return
        if header.name in DUT_BOUNDARIES:
            for key in list(self.pending):
                if boundary_applies(self.index, header, key):
                    self.abandon(key)
            return
        if header.name not in DUT_RECORDS:
            return
        try:
            key, values, warning = read_dut_record(self.index, header)
            if warning:
                self.log.unreadable[header.number] = warning
            if header.name == "PIR":
                overlap = key in self.pending
                if overlap:
                    self.abandon(key)
                self.pending[key] = _Pending(header.number, overlap)
            elif header.name == "PRR":
                self._finish(header, key, values)
            else:
                self._test(header, key, values)
        except FieldError as exc:
            self._unreadable(header, exc)


def collect_attempts(
    index: RecordIndex, cancel: Event | None = None, *, progress: Callable[[int], None] | None = None,
) -> AttemptLog:
    """Scan the complete original index once, retaining PRR evidence but no measurements."""
    if not index.complete:
        raise ValueError("Failure Summary requires a complete, verified scan.")
    index.check_source()
    collector = _Collector(index)
    work = WorkSlice(cancel)
    total = len(index)
    last_percent = -1
    for start in range(1, total + 1, 512):
        percent = (start - 1) * 100 // total
        if progress and percent != last_percent:
            progress(percent)
            last_percent = percent
        work.check()
        for header in index.headers(start, min(512, total - start + 1)):
            collector.accept(header)
    for key in list(collector.pending):
        collector.abandon(key)
    collector.log.incomplete_pirs.sort()
    # TSRs can follow the PRRs they describe. Resolve labels without rereading the file.
    for i, attempt in enumerate(collector.log.attempts):
        if i % 1024 == 0:
            work.check()
        collector.log.attempts[i] = collector.labels.resolve(attempt)
    work.check()
    index.check_source()
    if progress:
        progress(100)
    return collector.log


class Outcomes(Counter[Verdict]):
    @property
    def pass_rate(self) -> float | None:
        decided = self[Verdict.PASS] + self[Verdict.FAIL]
        return self[Verdict.PASS] / decided if decided else None


@dataclass(frozen=True, slots=True)
class RankedFailure:
    rank: int
    kind: str
    test_num: int
    name: str
    inconsistent_names: bool
    count: int
    share: float
    cumulative_share: float


@dataclass(frozen=True, slots=True)
class AttemptSummary:
    totals: Outcomes
    by_site: dict[tuple[int, int], Outcomes]
    by_hard_bin: dict[int | None, Outcomes]
    by_soft_bin: dict[int | None, Outcomes]
    conflicts: int
    evidence: Counter[Evidence]
    pareto: list[RankedFailure]

    @property
    def coverage(self) -> float | None:
        failed = self.totals[Verdict.FAIL]
        return self.evidence[Evidence.FIRST_FAILURE] / failed if failed else None


def summarize_attempts(attempts: Iterable[Attempt], *, cancel: Event | None = None) -> AttemptSummary:
    """Compute counts and fractional shares for a whole log or a subset in PRR order."""
    totals = Outcomes()
    by_site: dict[tuple[int, int], Outcomes] = defaultdict(Outcomes)
    hard: dict[int | None, Outcomes] = defaultdict(Outcomes)
    soft: dict[int | None, Outcomes] = defaultdict(Outcomes)
    evidence: Counter[Evidence] = Counter()
    counts: Counter[tuple[str, int]] = Counter()
    names: dict[tuple[str, int], str] = {}
    inconsistent: set[tuple[str, int]] = set()
    conflicts = 0
    work = WorkSlice(cancel)
    for i, attempt in enumerate(attempts):
        if i % 1024 == 0:
            work.check()
        totals[attempt.outcome] += 1
        by_site[attempt.head, attempt.site][attempt.outcome] += 1
        hard[attempt.hard_bin][attempt.outcome] += 1
        soft[attempt.soft_bin][attempt.outcome] += 1
        conflicts += attempt.conflict
        category = attempt.evidence
        if category is None:
            continue
        evidence[category] += 1
        failure = attempt.first_failure
        if failure is not None:
            key = (failure.kind, failure.test_num)
            counts[key] += 1
            if failure.inconsistent_names or (failure.name and names.setdefault(key, failure.name) != failure.name):
                inconsistent.add(key)

    failed = totals[Verdict.FAIL]
    cumulative = 0
    pareto = []
    for rank, key in enumerate(work.ordered(counts, lambda k: (-counts[k], k)), 1):
        count = counts[key]
        cumulative += count
        pareto.append(RankedFailure(
            rank, key[0], key[1], names.get(key, ""), key in inconsistent, count, count / failed, cumulative / failed,
        ))

    def ordered_bins(bins: dict[int | None, Outcomes]) -> dict[int | None, Outcomes]:
        return dict(work.ordered(bins.items(), lambda pair: (pair[0] is None, pair[0])))

    sites = dict(work.ordered(by_site.items(), lambda pair: pair[0]))
    return AttemptSummary(totals, sites, ordered_bins(hard), ordered_bins(soft), conflicts, evidence, pareto)
