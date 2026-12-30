import csv
import gzip
import os
import unittest
from codecs import BOM_UTF8
from concurrent.futures import CancelledError
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from stdf_edit_tool.csv_export import CsvSelection, export_csv
from stdf_edit_tool.fields import FieldError
from stdf_edit_tool.index import StdfFormatError, open_index
from stdf_edit_tool.search import Query, Search


FAR = b"\x02\x00\x00\x0a\x02\x04"


def record(typ: int, sub: int, body: bytes) -> bytes:
    return pack("<HBB", len(body), typ, sub) + body


def point(value: float, flags: int = 0) -> bytes:
    return record(15, 10, pack("<IBBBBf", 42, 1, 0, flags, 0, value))


class CsvExportTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "input.std"
        self.target = self.source.with_name("matches.csv")
        self.original = FAR + point(-1.5) + point(2.25)
        self.source.write_bytes(self.original)
        self.selection = CsvSelection(1, Query(kind="PTR"), 2)

    def test_readback_uses_original_order_units_full_precision_and_standard_csv_quoting(self):
        name = b'=probe,"pin"\r\nnext'
        numbers = (-1.23456789, 0.0, 3.14159265, -0.0)
        mpr = (pack("<IBBBBHH4f", 43, 1, 0, 128, 0, 0, 4, *numbers)
               + bytes([len(name)]) + name + bytes(21) + b"\x01A")
        raw = (FAR + record(15, 10, pack("<IBBBBf", 42, 1, 0, 0, 0, 2.0) + bytes(14) + b"\x01V")
               + record(15, 15, mpr) + point(1.0) + point(-1.23456789, 128)
               + record(5, 20, pack("<BBBHHHhhI", 1, 0, 8, 3, 0, 7, 0, 0, 1) + b"\x0500042"))
        compressed = self.source.with_suffix(".std.gz")
        original = gzip.compress(raw)
        compressed.write_bytes(original)
        with open_index(compressed) as index:
            index.scan()
            query = Query(failures=True)
            matches = Search(query).advance(index, True)
            export_csv(index, CsvSelection(2, query, len(matches)), iter(matches), self.target)
        self.assertTrue(self.target.read_bytes().startswith(BOM_UTF8))
        with self.target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        self.assertEqual(rows[0], ["Record #", "Type", "Head", "Site", "Test #", "Name / ID",
                                   "Result / Bin", "Unit", "P/F"])
        self.assertTrue(all(len(row) == 9 for row in rows))
        self.assertEqual([row[0] for row in rows[1:]], ["3", "5", "6"])
        self.assertEqual(rows[1][1:6], ["MPR", "1", "0", "43", "'" + name.decode("ascii")])
        self.assertEqual(pack("<4f", *(float(n) for n in rows[1][6].split(";"))), pack("<4f", *numbers))
        self.assertEqual(rows[1][7:], ["A", "Fail"])
        self.assertEqual(pack("<f", float(rows[2][6])), pack("<f", -1.23456789))
        self.assertEqual(rows[2][7:], ["V", "Fail"])
        self.assertEqual(rows[3][5:], ["00042", "HB 0  SB 7", "", "Fail"])
        self.assertEqual(compressed.read_bytes(), original)

    def test_missing_zero_and_invalid_measurements_remain_distinct_on_disk(self):
        raw = (FAR + record(15, 10, pack("<IBBBBf", 42, 1, 0, 0, 0, 0.0) + bytes(14) + b"\x01V")
               + record(15, 10, pack("<IBBBB", 42, 1, 0, 2, 0)) + point(2.0, 2)
               + record(15, 15, pack("<IBBBBHH", 42, 1, 0, 0, 0, 0, 0)))
        self.source.write_bytes(raw)
        with open_index(self.source) as index:
            index.scan()
            selection = CsvSelection(1, Query(site=0), 4)
            export_csv(index, selection, range(2, 6), self.target)
        with self.target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))[1:]
        self.assertEqual([row[6:8] for row in rows], [["0", "V"], ["", "V"], ["Invalid", "V"], ["", ""]])

    def test_missing_verdict_or_declared_array_is_not_an_exportable_blank(self):
        for kind, raw, field in (
            ("PRR", record(5, 20, b"\x01\x00"), "PART_FLG"),
            ("SDR", record(1, 80, b"\x01\x01\x03"), "SITE_NUM"),
            ("MPR", record(15, 15, pack("<IBBBBHH", 42, 1, 0, 0, 0, 3, 0)), "RTN_STAT"),
            ("MPR", record(15, 15, pack("<IBBBBHH", 42, 1, 0, 0, 0, 0, 3)), "RTN_RSLT"),
        ):
            self.source.write_bytes(FAR + raw)
            with self.subTest(field=field), open_index(self.source) as index:
                target = self.target.with_name(f"{field}.csv")
                index.scan()
                with self.assertRaisesRegex(FieldError, f"#2.*{field}"):
                    export_csv(index, CsvSelection(1, Query(kind=kind), 1), [2], target)
                self.assertFalse(target.exists())

    def test_damaged_inherited_unit_names_both_the_match_and_its_source(self):
        for kind, sub, padding in (("PTR", 10, 14), ("MPR", 15, 22)):
            result = (pack("<HH", 0, 1) if kind == "MPR" else b"") + pack("<f", 1.25)
            first = pack("<IBBBB", 42, 1, 0, 0, 0) + result + bytes(padding) + b"\x02A"
            failed = pack("<IBBBB", 42, 1, 0, 128, 0) + result
            self.source.write_bytes(FAR + record(15, sub, first) + record(15, sub, failed))
            with self.subTest(kind=kind), open_index(self.source) as index:
                index.scan()
                query = Query(kind=kind, failures=True)
                matches = Search(query).advance(index, True)
                self.assertEqual(matches, [3])
                with self.assertRaisesRegex(FieldError, rf"#3.*UNITS.*{kind} #2"):
                    export_csv(index, CsvSelection(1, query, 1), matches, self.target)
                self.assertFalse(self.target.exists())

    def test_streams_more_than_clipboard_limit_and_only_publishes_when_complete(self):
        count = 10_005
        self.source.write_bytes(FAR + point(-1.5) * count)
        selection = CsvSelection(1, Query(kind="PTR"), count)
        progress = []

        def check(percent):
            self.assertFalse(self.target.exists())
            progress.append(percent)

        with open_index(self.source) as index:
            index.scan()
            export_csv(index, selection, iter(range(2, count + 2)), self.target, progress=check)
        self.assertEqual(progress, sorted(set(progress)))
        self.assertEqual((progress[0], progress[-1]), (0, 100))
        with self.target.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            next(reader)
            for number in range(2, count + 2):
                self.assertEqual(next(reader), [str(number), "PTR", "1", "0", "42", "", "-1.5", "", "Pass"])
            self.assertIsNone(next(reader, None))

    def test_rejects_unfiltered_empty_incomplete_and_unverified_results(self):
        with open_index(self.source) as index:
            index.scan(2)
            with self.assertRaisesRegex(ValueError, "complete"):
                export_csv(index, self.selection, [2, 3], self.target)
            index.scan()
            for selection in (CsvSelection(2, Query(), 3), CsvSelection(3, Query(kind="PRR"), 0)):
                with self.assertRaises(ValueError):
                    export_csv(index, selection, [], self.target)
        damaged = self.source.with_suffix(".gz")
        damaged.write_bytes(gzip.compress(self.original)[:-4])
        with open_index(damaged) as index:
            with self.assertRaises(StdfFormatError):
                index.scan()
            with self.assertRaisesRegex(ValueError, "verified"):
                export_csv(index, self.selection, [2, 3], self.target)
        self.assertFalse(self.target.exists())

    def test_bad_result_numbers_or_decode_error_cannot_leave_a_partial_file(self):
        with open_index(self.source) as index:
            index.scan()
            for numbers in ([2], [2, 2], [3, 2], [2, 4], [1, 2, 3]):
                with self.subTest(numbers=numbers), self.assertRaisesRegex(ValueError, "result"):
                    export_csv(index, self.selection, numbers, self.target)
        self.source.write_bytes(FAR + point(1.0) + record(15, 10, b"\x01"))
        with open_index(self.source) as index:
            index.scan()
            with self.assertRaisesRegex(FieldError, "#3"):
                export_csv(index, self.selection, [2, 3], self.target)
        self.assertEqual(list(self.source.parent.iterdir()), [self.source])

    def test_cancellation_and_write_error_remove_staging_and_keep_source(self):
        with open_index(self.source) as index:
            index.scan()
            for cutoff in (0, 25, 100):
                cancel = Event()

                def stop(percent):
                    if percent >= cutoff:
                        cancel.set()

                with self.subTest(cutoff=cutoff), self.assertRaises(CancelledError):
                    export_csv(index, self.selection, [2, 3], self.target, cancel=cancel, progress=stop)
            with patch("stdf_edit_tool.csv_export.csv.writer") as writer:
                writer.return_value.writerow.side_effect = [None, None, OSError("disk full")]
                with self.assertRaisesRegex(OSError, "disk full"):
                    export_csv(index, self.selection, [2, 3], self.target)
        self.assertEqual(list(self.source.parent.iterdir()), [self.source])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_refuses_existing_destination_even_if_created_at_publish_time(self):
        def race(percent):
            if percent == 100:
                self.target.write_bytes(b"other file")

        with open_index(self.source) as index:
            index.scan()
            with self.assertRaises(FileExistsError):
                export_csv(index, self.selection, [2, 3], self.target, progress=race)
            with self.assertRaises(FileExistsError):
                export_csv(index, self.selection, [2, 3], self.target)
        self.assertEqual(self.target.read_bytes(), b"other file")
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertCountEqual(self.source.parent.iterdir(), [self.source, self.target])

    def test_rejects_changed_source_even_when_size_and_time_are_preserved(self):
        with open_index(self.source) as index:
            index.scan()
            before = self.source.stat()
            self.source.write_bytes(FAR + point(-1.5) + point(9.25))
            os.utime(self.source, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaisesRegex(OSError, "original file changed"):
                export_csv(index, self.selection, [2, 3], self.target)
        self.assertEqual(list(self.source.parent.iterdir()), [self.source])

    def test_rejects_sync_folders_and_non_csv_names(self):
        folder = self.source.parent / "OneDrive - synthetic"
        folder.mkdir()
        with open_index(self.source) as index:
            index.scan()
            with self.assertRaisesRegex(ValueError, "local"):
                export_csv(index, self.selection, [2, 3], folder / "matches.csv")
            with patch.dict(os.environ, {"OneDrive": str(self.source.parent)}):
                with self.assertRaisesRegex(ValueError, "local"):
                    export_csv(index, self.selection, [2, 3], self.target)
            with self.assertRaisesRegex(ValueError, "csv"):
                export_csv(index, self.selection, [2, 3], self.target.with_suffix(".txt"))
        self.assertFalse(list(folder.iterdir()))
        self.assertCountEqual(self.source.parent.iterdir(), [self.source, folder])
