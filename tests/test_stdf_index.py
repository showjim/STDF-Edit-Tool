import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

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
