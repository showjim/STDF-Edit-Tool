import gzip
import os
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from stdf_edit_tool.index import StdfFormatError, open_index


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
