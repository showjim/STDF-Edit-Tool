import gzip
import os
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from stdf_edit_tool.index import StdfFormatError, open_index
from stdf_edit_tool.search import Query, Search, find_dut


DEMO = Path(__file__).resolve().parents[1] / "sample_stdf" / "demofile.stdf"
FAR = b"\x02\x00\x00\x0a\x02\x04"


class RecordIndexTests(unittest.TestCase):
    def sample(self, data: bytes) -> Path:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "sample.STD"
        path.write_bytes(data)
        return path

    def test_demo_can_be_browsed_between_batches(self):
        with open_index(DEMO) as index:
            index.scan(12)
            self.assertFalse(index.complete)
            self.assertEqual(index.counts["PTR"], 1)
            first_ptr = index.record(12)
            self.assertEqual((first_ptr.name, first_ptr.offset), ("PTR", 279))
            with self.assertRaises(IndexError):
                index.record(13)
            self.assertEqual(index.record(1).offset, 0)

            index.scan()
            self.assertTrue(index.complete)
            self.assertEqual(len(index), 59_890)
            self.assertEqual(index.counts["PTR"], 54_123)
            self.assertEqual(index.record(12), first_ptr)
            self.assertEqual(index.record(59_890).name, "MRR")

    def test_big_endian_unknown_types_remain_distinct_and_zero_length_is_valid(self):
        data = (
            b"\x00\x02\x00\x0a\x01\x04"
            b"\x00\x03\xc9\x01abc"
            b"\x00\x00\xc9\x02"
            b"\x00\x00\x14\x14"
        )
        path = self.sample(data)
        with open_index(path) as index:
            index.scan()
            self.assertEqual(index.counts, {"FAR": 1, "201/1": 1, "201/2": 1, "EPS": 1})
            self.assertEqual(index.record(2).rec_len, 3)
            self.assertEqual(index.record(3).offset, 13)
            self.assertEqual(index.record(4).name, "EPS")
        self.assertEqual(path.read_bytes(), data)

    def test_dut_from_each_record_preserves_interleaved_attempts_and_scan_continuations(self):
        def record(typ, sub, body):
            return pack("<HBB", len(body), typ, sub) + body

        def prr(head, site):
            return record(5, 20, pack("<BBBHHHhhI", head, site, 8, 5, 4, 7, 0, -3, 10) + b"\x01A")

        pir = record(5, 10, b"\x01\x00")
        ptr = pack("<IBBBBf", 42, 1, 0, 0, 0, 1.25)
        scan = pack("<IBBHB", 45, 1, 0, 1, 0)
        data = (
            FAR + pir + record(5, 10, b"\x01\x01") + record(5, 10, b"\x02\x00")
            + record(15, 10, ptr) + record(15, 10, pack("<IBBBBf", 42, 1, 1, 0, 0, 2.5))
            + record(50, 30, b"\x03msg") + record(15, 15, pack("<IBBBBHHf", 43, 1, 0, 0, 0, 0, 1, 3.0))
            + record(15, 20, pack("<IBBB", 44, 1, 0, 0)) + prr(1, 1)
            + record(15, 10, pack("<IBBBBf", 42, 2, 0, 0, 0, 2.5))
            + record(15, 30, b"\x01" + scan) + record(15, 30, b"\0" + scan)
            + prr(2, 0) + prr(1, 0) + pir + prr(1, 0)
        )
        with open_index(self.sample(data)) as index:
            index.scan()
            expected = [2, 5, 8, 9, 12, 13, 15]
            for row, number in enumerate(expected):
                with self.subTest(number=number):
                    attempt = find_dut(index, number, Event())
                    self.assertEqual(list(attempt.numbers), expected)
                    self.assertEqual(attempt.selected_row, row)
                    self.assertEqual(attempt.coordinates, (0, -3))
                    self.assertEqual(attempt.result.status, "Fail")
            self.assertEqual(list(find_dut(index, 17, Event()).numbers), [16, 17])

    def test_dut_refuses_to_guess_across_missing_or_overlapping_boundaries(self):
        pir = b"\x02\x00\x05\x0a\x01\x00"
        prr = pack("<HBBBBBHH", 7, 5, 20, 1, 0, 0, 1, 1)
        point = pack("<HBBIBBBBf", 12, 15, 10, 42, 1, 0, 0, 0, 2.5)
        for records, number, message in (
            (prr, 2, "No matching PIR"),
            (pir + prr + point, 4, "No matching PIR"),
            (pir + point, 3, "No matching PRR"),
            (pir + pir + point + prr, 2, "Overlapping PIR"),
            (pir + pir + point + prr, 4, "Overlapping PIR"),
            (pir + b"\x01\x00\x05\x0a\x01" + prr, 2, "SITE_NUM"),
        ):
            with self.subTest(number=number, message=message), open_index(self.sample(FAR + records)) as index:
                index.scan()
                with self.assertRaisesRegex(ValueError, message):
                    find_dut(index, number, Event())

    def test_dut_and_part_filters_never_pair_orphans_across_a_wafer_boundary(self):
        pir = b"\x02\x00\x05\x0a\x01\x00"
        ptr = pack("<HBBIBBBBf", 12, 15, 10, 42, 1, 0, 0, 0, 1.5)
        prr = pack("<HBBBBBHHHhhI", 19, 5, 20, 1, 0, 0, 1, 4, 7, 0, 0, 1) + b"\x01B"
        wir = pack("<HBBBBI", 6, 2, 10, 1, 255, 1)
        wrr = pack("<HBBBBII", 10, 2, 20, 1, 255, 2, 1)
        for boundary in (wir, wrr):
            with self.subTest(boundary=boundary), open_index(self.sample(FAR + pir + ptr + boundary + prr)) as index:
                search = Search(Query(part_id="B"))
                index.scan(3)
                self.assertEqual(search.advance(index, False), [])
                index.scan()
                self.assertEqual(search.advance(index, True), [5])
                self.assertEqual(Search(Query(kind="PTR", soft_bin=7)).advance(index, True), [])
                with self.assertRaisesRegex(ValueError, "No matching PRR"):
                    find_dut(index, 3, Event())
                with self.assertRaisesRegex(ValueError, "No matching PIR"):
                    find_dut(index, 5, Event())

        with open_index(self.sample(FAR + wir + pir + ptr + wrr + wir + pir + ptr + prr + wrr)) as index:
            index.scan()
            self.assertEqual(list(find_dut(index, 8, Event()).numbers), [7, 8, 9])
            self.assertEqual(Search(Query(hard_bin=4)).advance(index, True), [7, 8, 9])

    def test_dut_wafer_boundary_respects_other_heads_and_sdr_site_groups(self):
        def record(typ, sub, body):
            return pack("<HBB", len(body), typ, sub) + body

        data = (
            FAR + record(1, 80, bytes([1, 7, 1, 0])) + record(1, 80, bytes([1, 8, 1, 1]))
            + record(5, 10, bytes([1, 0])) + record(5, 10, bytes([1, 1]))
            + record(15, 10, pack("<IBBBBf", 42, 1, 0, 0, 0, 1.0))
            + record(15, 10, pack("<IBBBBf", 42, 1, 1, 0, 0, 2.0))
            + record(2, 20, pack("<BBII", 1, 8, 1, 1)) + record(2, 10, pack("<BBI", 2, 255, 2))
            + record(5, 20, pack("<BBBHH", 1, 0, 0, 1, 4)) + record(5, 20, pack("<BBBHH", 1, 1, 0, 1, 4))
        )
        with open_index(self.sample(data)) as index:
            index.scan()
            self.assertEqual(list(find_dut(index, 10, Event()).numbers), [4, 6, 10])
            with self.assertRaisesRegex(ValueError, "No matching PIR"):
                find_dut(index, 11, Event())
            self.assertEqual(Search(Query(kind="PTR", hard_bin=4)).advance(index, True), [6])

    def test_dut_requires_complete_input_and_can_be_cancelled(self):
        with open_index(DEMO) as index:
            index.scan(464)
            cancel = Event()
            with self.assertRaisesRegex(ValueError, "complete"):
                find_dut(index, 463, cancel)
            index.scan()
            cancel.set()
            with self.assertRaises(CancelledError):
                find_dut(index, 463, cancel)

    def test_truncation_retains_only_complete_records(self):
        for tail, reason in [(b"\x04\x00\x0f", "header"), (b"\x08\x00\x0f\x0a" + FAR, "body")]:
            with self.subTest(reason=reason), open_index(self.sample(FAR + tail)) as index:
                with self.assertRaisesRegex(StdfFormatError, reason) as error:
                    index.scan()
                self.assertEqual(error.exception.offset, 6)
                self.assertFalse(index.complete)
                self.assertEqual(index.counts, {"FAR": 1})
                self.assertEqual(index.record(1).name, "FAR")

    def test_invalid_far_cannot_establish_the_file_format(self):
        for data in (b"", b"garbage" + FAR, FAR[:-1] + b"\x03", FAR[:4] + b"\x01\x04"):
            with self.subTest(data=data), self.assertRaises(StdfFormatError):
                with open_index(self.sample(data)) as index:
                    index.scan()

    def test_gzip_offsets_and_counts_match_and_temporary_data_is_removed(self):
        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            path = Path(folder) / "demo.stdf.gz"
            path.write_bytes(gzip.compress(DEMO.read_bytes(), compresslevel=1))
            with open_index(DEMO) as plain, open_index(path) as compressed:
                plain.scan()
                compressed.scan()
                self.assertEqual(compressed.counts, plain.counts)
                self.assertEqual(compressed.record(12), plain.record(12))
                self.assertEqual(compressed.payload(compressed.record(12)), plain.payload(plain.record(12)))
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_in_memory_index_does_not_require_a_safe_disk_location(self):
        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder), patch.dict(
            os.environ, {"OneDrive": folder, "LOCALAPPDATA": folder},
        ):
            with open_index(DEMO) as index:
                index.scan()
                self.assertEqual(len(index), 59_890)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_cancelled_or_corrupt_gzip_leaves_no_temporary_data(self):
        def interrupt(read: int, size: int) -> None:
            if read > 0:
                raise CancelledError

        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            path = Path(folder) / "demo.std.gz"
            data = gzip.compress(FAR + b"\x00\x00\x14\x14" * 300_000)
            path.write_bytes(data)
            with self.assertRaises(CancelledError), open_index(path, on_decompress=interrupt):
                self.fail("Cancelled input must not produce an index")
            self.assertEqual(list(Path(folder).iterdir()), [path])
            path.write_bytes(data[:6])
            with self.assertRaisesRegex(StdfFormatError, "gzip"), open_index(path):
                self.fail("No STDF bytes were recovered")
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_damaged_gzip_keeps_complete_records_even_in_a_small_final_block(self):
        raw = FAR + b"\x00\x00\x14\x14"
        compressed = gzip.compress(raw)
        bad_crc = compressed[:-8] + bytes(4) + compressed[-4:]
        for data in (compressed[:-4], bad_crc, gzip.compress(raw + b"\x03\x00\x32")[:-8]):
            with self.subTest(size=len(data)), TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
                path = Path(folder) / "broken.stdf.gz"
                path.write_bytes(data)
                with open_index(path) as index:
                    with self.assertRaises(StdfFormatError):
                        index.scan()
                    self.assertFalse(index.complete)
                    self.assertEqual(index.counts, {"FAR": 1, "EPS": 1})
                    self.assertEqual(index.record(2).offset, 6)
                    self.assertIn("gzip", index.recovery_warning)
                self.assertEqual(list(Path(folder).iterdir()), [path])
