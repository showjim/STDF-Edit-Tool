import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from stdf_edit_tool.attempts import AttemptLog, Evidence, collect_attempts, summarize_attempts
from stdf_edit_tool.fields import FieldError, RecordSummaries, Verdict, read_fields
from stdf_edit_tool.index import open_index
from stdf_edit_tool.search import Query, Search, find_dut


DEMO = Path(__file__).resolve().parents[1] / "sample_stdf" / "demofile.stdf"
FAR = b"\x02\x00\x00\x0a\x02\x04"


def record(typ: int, sub: int, body: bytes) -> bytes:
    return pack("<HBB", len(body), typ, sub) + body


def pir(head: int = 1, site: int = 0) -> bytes:
    return record(5, 10, bytes([head, site]))


def prr(flags: int = 8, *, head: int = 1, site: int = 0, hard: int = 4, soft: int = 7) -> bytes:
    # All attempts deliberately share PART_ID and coordinates.
    return record(5, 20, pack("<BBBHHHhhI", head, site, flags, 3, hard, soft, 0, 0, 1) + b"\x01A")


def ptr(test: int, flags: int = 0x80, name: bytes = b"", *, head: int = 1, site: int = 0) -> bytes:
    return record(15, 10, pack("<IBBBBfB", test, head, site, flags, 0, 2.5, len(name)) + name)


class AttemptTests(unittest.TestCase):
    def collect(self, *records: bytes) -> AttemptLog:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "attempts.std"
            path.write_bytes(FAR + b"".join(records))
            with open_index(path) as index:
                index.scan()
                return collect_attempts(index)

    def test_demo_reconciles_all_failed_prrs_not_just_logged_failures(self):
        with open_index(DEMO) as index:
            index.scan()
            report = collect_attempts(index)
        summary = summarize_attempts(report.attempts)
        self.assertEqual(len(report.attempts), 1619)
        self.assertEqual(summary.totals, {Verdict.PASS: 1378, Verdict.FAIL: 241})
        self.assertEqual(summary.totals.pass_rate, 1378 / 1619)
        self.assertEqual(summary.evidence, {Evidence.FIRST_FAILURE: 108, Evidence.NO_TESTS: 133})
        self.assertEqual([row.count for row in summary.pareto[:3]], [22, 18, 16])
        self.assertEqual(summary.pareto[0].share, 22 / 241)
        self.assertEqual(summary.pareto[2].cumulative_share, 56 / 241)
        self.assertEqual(summary.pareto[-1].cumulative_share, 108 / 241)
        self.assertEqual(summary.coverage, 108 / 241)

    def test_interleaved_attempts_use_prr_order_and_verdict_not_ids_bins_or_tests(self):
        report = self.collect(
            pir(), pir(site=1), pir(head=2), ptr(42), ptr(99, head=2), ptr(43),
            prr(0x0C, site=1, hard=0, soft=0), prr(0, head=2), prr(),
            pir(), prr(0x18, soft=65535),
        )
        self.assertEqual([(a.pir, a.prr) for a in report.attempts], [(3, 8), (4, 9), (2, 10), (11, 12)])
        summary = summarize_attempts(report.attempts)
        self.assertEqual(summary.totals, {Verdict.PASS: 1, Verdict.FAIL: 1, Verdict.ABORTED: 1, Verdict.UNKNOWN: 1})
        self.assertEqual(summary.totals.pass_rate, 0.5)
        self.assertEqual(summary.conflicts, 1)
        self.assertTrue(report.attempts[1].conflict)
        self.assertEqual(summary.by_site[1, 0], {Verdict.FAIL: 1, Verdict.UNKNOWN: 1})
        self.assertEqual(summary.by_hard_bin[0], {Verdict.ABORTED: 1})
        self.assertEqual(summary.by_soft_bin[0], {Verdict.ABORTED: 1})
        self.assertEqual(summary.by_soft_bin[None], {Verdict.UNKNOWN: 1})
        self.assertEqual([row.test_num for row in summary.pareto], [42])
        failure = report.attempts[2].first_failure
        self.assertEqual(failure.record if failure else None, 5)
        subset = summarize_attempts(a for a in report.attempts if a.hard_bin == 0)
        self.assertIsNone(subset.totals.pass_rate)
        self.assertIsNone(subset.coverage)
        self.assertFalse(subset.pareto)

    def test_first_failure_groups_by_type_and_number_and_flags_inconsistent_names(self):
        scan = pack("<IBBHB", 7, 1, 0, 1, 0x80)
        report = self.collect(
            pir(), ptr(7, name=b"one"), ptr(8), prr(),
            pir(), ptr(7, name=b"two"), prr(),
            pir(), record(15, 30, b"\x01" + scan), record(15, 30, b"\0" + scan), prr(),
            pir(), ptr(2), prr(),
            pir(), record(15, 20, pack("<IBBB", 7, 1, 0, 0x80)), prr(),
            pir(), record(15, 15, pack("<IBBBBHH", 7, 1, 0, 0x80, 0, 0, 0)), prr(),
            pir(), ptr(1, 0x90), ptr(2, 0xA0), ptr(3, 0xC0), prr(),
            pir(), prr(), prr(),
        )
        summary = summarize_attempts(report.attempts)
        self.assertEqual(summary.evidence, {
            Evidence.FIRST_FAILURE: 6, Evidence.NO_TESTS: 1, Evidence.NO_FAILURE: 1, Evidence.UNRELIABLE: 1,
        })
        self.assertEqual([(r.rank, r.kind, r.test_num, r.count) for r in summary.pareto], [
            (1, "PTR", 7, 2), (2, "FTR", 7, 1), (3, "MPR", 7, 1), (4, "PTR", 2, 1), (5, "STR", 7, 1),
        ])
        self.assertTrue(summary.pareto[0].inconsistent_names)
        self.assertEqual(summary.coverage, 6 / 9)

    def test_wafer_end_closes_only_its_group_and_does_not_claim_orphan_tests(self):
        report = self.collect(
            record(1, 80, bytes([1, 7, 1, 0])), record(1, 80, bytes([1, 8, 1, 1])),
            pir(), pir(site=1), ptr(1), ptr(2, site=1),
            record(2, 20, pack("<BBII", 1, 7, 1, 1)), record(2, 10, pack("<BBI", 1, 7, 2)),
            ptr(3), prr(), prr(site=1), pir(), ptr(4), prr(), pir(),
        )
        self.assertEqual(report.incomplete_pirs, [4, 16])
        self.assertEqual(report.unassigned_tests, 2)
        self.assertEqual([a.pir for a in report.attempts], [None, 5, 13])
        self.assertEqual(report.attempts[0].evidence, Evidence.UNRELIABLE)
        self.assertEqual([r.test_num for r in summarize_attempts(report.attempts).pareto], [2, 4])
        site = summarize_attempts(a for a in report.attempts if a.site == 0)
        self.assertEqual(site.coverage, 1 / 2)
        self.assertEqual(site.pareto[0].cumulative_share, 1 / 2)

    def test_overlapping_starts_do_not_attribute_tests_to_the_next_prr(self):
        report = self.collect(pir(), ptr(1), pir(), ptr(2), prr(), pir(), ptr(3), prr())
        self.assertEqual(report.incomplete_pirs, [2])
        self.assertEqual(report.unassigned_tests, 2)
        self.assertEqual([a.prr for a in report.attempts], [6, 9])
        self.assertIsNone(report.attempts[0].pir)
        self.assertEqual(report.attempts[0].evidence, Evidence.UNRELIABLE)
        self.assertEqual([r.test_num for r in summarize_attempts(report.attempts).pareto], [3])

    def test_part_filters_exclude_both_overlapping_starts_but_keep_the_prr_and_next_attempt(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "overlap.std"
            path.write_bytes(FAR + pir() + ptr(1) + pir() + ptr(2) + prr() + pir() + ptr(3) + prr())
            with open_index(path) as index:
                searches = [Search(q) for q in (Query(part_id="A"), Query(hard_bin=4), Query(soft_bin=7))]
                index.scan(4)
                for search in searches:
                    self.assertEqual(search.advance(index, False), [])
                index.scan()
                for search in searches:
                    self.assertEqual(search.advance(index, True), [6, 7, 8, 9])
                with self.assertRaisesRegex(ValueError, "Overlapping"):
                    find_dut(index, 6, Event())

    def test_damaged_optional_prr_text_preserves_readable_outcome_and_bins(self):
        body = pack("<BBBHHHhhI", 1, 0, 8, 1, 0, 7, 2, 3, 100) + b"\x01B\x06ok"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "bad-text.std"
            path.write_bytes(FAR + pir() + ptr(42) + record(5, 20, body))
            with open_index(path) as index:
                index.scan()
                log = collect_attempts(index)
                summary = summarize_attempts(log.attempts)
                self.assertEqual(summary.totals, {Verdict.FAIL: 1})
                self.assertEqual(summary.by_hard_bin[0][Verdict.FAIL], 1)
                self.assertEqual(summary.by_soft_bin[7][Verdict.FAIL], 1)
                self.assertEqual(summary.evidence, {Evidence.FIRST_FAILURE: 1})
                self.assertEqual(log.incomplete_pirs, [])
                self.assertIn("PART_TXT", log.unreadable[4])
                self.assertEqual(find_dut(index, 3, Event()).result.status, "Fail")
                self.assertEqual(Search(Query(part_id="B")).advance(index, True), [2, 3, 4])
                with self.assertRaisesRegex(FieldError, "PART_TXT"):
                    read_fields(index, index.record(4))

    def test_dut_membership_survives_short_test_headers_without_inventing_a_verdict(self):
        bad = record(15, 10, pack("<IBB", 42, 1, 0))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "short.std"
            path.write_bytes(FAR + pir() + pir(site=1) + ptr(1) + bad + ptr(2, site=1) + prr() + prr(site=1))
            with open_index(path) as index:
                index.scan()
                report = collect_attempts(index)
                self.assertEqual([a.evidence for a in report.attempts], [Evidence.FIRST_FAILURE] * 2)
                self.assertEqual(list(find_dut(index, 6, Event()).numbers), [3, 6, 8])
                self.assertEqual(list(find_dut(index, 4, Event()).numbers), [2, 4, 5, 7])
                self.assertEqual(RecordSummaries(index).row(index.record(5)).status, "Error")

    def test_decode_gap_only_hides_a_possible_earlier_failure_on_the_affected_site(self):
        missing_flag = record(15, 10, pack("<IBB", 1, 1, 0))
        report = self.collect(
            pir(), pir(site=1), missing_flag, ptr(2), ptr(3, site=1), prr(), prr(site=1),
            pir(), ptr(4), missing_flag, prr(),
            pir(), record(5, 20, b"\x01\x00"), prr(0x10),
        )
        self.assertEqual(sorted(report.unreadable), [4, 11, 14])
        self.assertEqual(report.incomplete_pirs, [13])
        summary = summarize_attempts(report.attempts)
        self.assertEqual(summary.totals, {Verdict.FAIL: 3, Verdict.UNKNOWN: 1})
        self.assertEqual(summary.evidence, {Evidence.UNRELIABLE: 1, Evidence.FIRST_FAILURE: 2})
        self.assertEqual([r.test_num for r in summary.pareto], [3, 4])

    def test_unreadable_optional_fields_are_reported_for_every_test_without_losing_flags(self):
        def broken_ptr(number, flags):
            return record(15, 10, pack("<IBBBBf", number, 1, 0, flags, 0, 2.5) + b"\x08x")

        report = self.collect(
            pir(), broken_ptr(1, 0), broken_ptr(2, 128), broken_ptr(3, 128),
            record(15, 15, pack("<IBBBBHHf", 4, 1, 0, 0, 0, 0, 3, 2.0)),
            record(15, 20, pack("<IBBB", 5, 1, 0, 0) + b"\0\x01"),
            record(15, 30, pack("<BIBBHB", 0, 6, 1, 0, 0, 0) + b"\x07x"),
            prr(),
        )
        self.assertEqual(list(report.unreadable), [3, 4, 5, 6, 7, 8])
        self.assertIn("TEST_TXT", report.unreadable[3])
        self.assertIn("RTN_RSLT", report.unreadable[6])
        self.assertEqual(report.attempts[0].test_count, 6)
        self.assertEqual(report.attempts[0].evidence, Evidence.FIRST_FAILURE)
        self.assertEqual(summarize_attempts(report.attempts).pareto[0].test_num, 2)

    def test_missing_names_require_an_unambiguous_test_or_typed_tsr(self):
        def tsr(number, kind, name, head=1, site=0):
            return record(10, 30, pack("<BBcIIIIB", head, site, kind, number, 2, 1, 0, len(name)) + name)

        report = self.collect(
            pir(), ptr(1, 0, b"earlier"), ptr(2, 0, b"one"), ptr(2, 0, b"two"), prr(0),
            pir(), ptr(1), prr(), pir(), ptr(2), prr(), pir(), ptr(3), prr(),
            pir(), ptr(4), prr(), pir(), ptr(5), prr(), pir(), ptr(6, name=b"explicit"), prr(),
            tsr(3, b"P", b"other site", site=1), tsr(3, b"F", b"functional"),
            tsr(3, b"P", b"matched"), tsr(4, b"P", b"all sites", head=255),
            tsr(5, b"P", b"A"), tsr(5, b"P", b"B"), tsr(6, b"P", b"other"),
        )
        ranked = summarize_attempts(report.attempts).pareto
        self.assertEqual([row.name for row in ranked], ["earlier", "", "matched", "all sites", "", "explicit"])
        self.assertTrue(ranked[1].inconsistent_names)
        self.assertTrue(ranked[4].inconsistent_names)
        self.assertEqual([row.count for row in ranked], [1] * 6)

    def test_incomplete_cancelled_or_changed_source_does_not_return_a_summary(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "long.std"
            path.write_bytes(FAR + pir() + ptr(1) * 4096 + prr())
            with open_index(path) as index:
                index.scan(3)
                with self.assertRaisesRegex(ValueError, "complete"):
                    collect_attempts(index)
                index.scan()
                cancel = Event()

                def stop(percent: int) -> None:
                    if 0 < percent < 100:
                        cancel.set()

                with self.assertRaises(CancelledError):
                    collect_attempts(index, cancel, progress=stop)
                path.write_bytes(FAR)
                with self.assertRaisesRegex(OSError, "changed"):
                    collect_attempts(index)

    def test_background_scan_yields_by_elapsed_time_and_honors_cancel_before_ranking(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "long.std"
            path.write_bytes(FAR + pir() + ptr(1) * 4096 + prr())
            cancel = Event()
            with open_index(path) as index:
                index.scan()
                with patch("time.monotonic", return_value=0.0) as clock, patch("time.sleep") as pause:
                    log = collect_attempts(index, cancel)
                    pause.assert_not_called()

                    def advance(percent: int) -> None:
                        if percent > 0:
                            clock.return_value = 1.0

                    pause.side_effect = lambda _: cancel.set()
                    with self.assertRaises(CancelledError):
                        collect_attempts(index, cancel, progress=advance)
            cancel.clear()

            def rows():
                yield from log.attempts
                cancel.set()

            with self.assertRaises(CancelledError):
                summarize_attempts(rows(), cancel=cancel)
