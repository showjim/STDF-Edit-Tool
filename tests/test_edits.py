import gzip
import os
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from unittest.mock import patch

from stdf_edit_tool.csv_export import CsvSelection, export_csv
from stdf_edit_tool.edits import Change, prepare, save_copy
from stdf_edit_tool.fields import decode_fields
from stdf_edit_tool.index import open_index
from stdf_edit_tool.search import Query


def record(typ: int, sub: int, payload: bytes) -> bytes:
    return pack("<HBB", len(payload), typ, sub) + payload


START = (
    record(0, 10, b"\x02\x04")
    + record(1, 10, bytes(15) + b"\x01L\x01P\x01N\x01T\x01J")
    + record(1, 80, b"\x01\x01\x01\x00")
)
UNKNOWN = record(201, 7, b"\xff\x00\x80")
END = record(1, 30, b"\x01\x00" + bytes(4)) + record(1, 20, bytes(4))
SOURCE = START + record(50, 30, b"\x03old") + UNKNOWN + record(50, 30, b"\x03del") + END


class EditTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "source.std"
        self.path.write_bytes(SOURCE)
        self.target = self.path.with_name("copy.stdf")

    def test_multiple_edits_preserve_unknown_bytes_and_add_no_audit_record(self):
        with open_index(self.path) as index:
            index.scan()
            save_copy(index, [
                Change(3, "insert", "note"),
                Change(4, "edit", "changed", "TEXT_DAT"),
                Change(6, "delete"),
            ], self.target)
        expected = START + record(50, 30, b"\x04note") + record(50, 30, b"\x07changed") + UNKNOWN + END
        self.assertEqual(self.target.read_bytes(), expected)
        self.assertEqual(self.path.read_bytes(), SOURCE)

    def test_big_endian_copy_supplies_only_missing_optional_prefixes(self):
        demo = Path(__file__).resolve().parents[1] / "sample_stdf" / "demofile.stdf"
        target = self.target.with_suffix(".std.gz")
        with open_index(demo) as index:
            index.scan()
            save_copy(index, [Change(len(index), "edit", "ok", "EXC_DESC")], target)
        with open_index(target) as edited:
            edited.scan()
            last = edited.record(len(edited))
            fields = {f.name: f.value for f in decode_fields("MRR", edited.payload(last), edited.cpu_type)}
            self.assertEqual(fields["DISP_COD"], " ")
            self.assertEqual(fields["USR_DESC"], "")
            self.assertEqual(fields["EXC_DESC"], "ok")
        self.assertEqual(gzip.decompress(target.read_bytes())[:-13], demo.read_bytes()[:-8])

    def test_rejects_protected_records_bad_locations_and_unencodable_text(self):
        with open_index(self.path) as index:
            index.scan(4)
            with self.assertRaisesRegex(ValueError, "complete"):
                prepare(index, [Change(4, "delete")])
            index.scan()
            for change in (Change(3, "delete"), Change(5, "delete"), Change(2, "insert", "bad"),
                           Change(8, "insert", "bad"), Change(2, "edit", "other", "LOT_ID"),
                           Change(4, "edit", "a" * 256, "TEXT_DAT"), Change(4, "insert", "\u00e9")):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    save_copy(index, [change], self.target)
                self.assertFalse(self.target.exists())

    def test_no_overwrite_or_partial_copy_on_cancellation(self):
        def cancel(percent: int) -> None:
            if percent >= 50:
                raise CancelledError

        with open_index(self.path) as index:
            index.scan()
            changes = [Change(4, "delete")]
            with self.assertRaises(FileExistsError):
                save_copy(index, changes, self.path)
            with self.assertRaises(CancelledError):
                save_copy(index, changes, self.target, cancel)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), SOURCE)

    def test_changed_source_requires_reopening(self):
        with open_index(self.path) as index:
            index.scan()
            with self.path.open("ab") as other:
                other.write(b"\x00")
            with self.assertRaisesRegex(OSError, "original file changed"):
                save_copy(index, [Change(4, "delete")], self.target)
        self.assertFalse(self.target.exists())

    def test_recovered_archive_cannot_be_saved(self):
        path = self.path.with_suffix(".gz")
        path.write_bytes(gzip.compress(SOURCE)[:-8])
        with open_index(path) as index:
            with self.assertRaisesRegex(ValueError, "gzip"):
                index.scan()
            with self.assertRaisesRegex(ValueError, "read-only"):
                save_copy(index, [Change(4, "delete")], self.target)
        self.assertFalse(self.target.exists())

    def test_same_size_source_change_cannot_change_a_reviewed_deletion(self):
        changes = [Change(4, "delete")]
        before = self.path.stat()
        with open_index(self.path) as index:
            index.scan()
            prepare(index, changes)
            self.path.write_bytes(SOURCE.replace(b"old", b"new"))
            os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.assertRaisesRegex(OSError, "original file changed"):
                save_copy(index, changes, self.target)
        self.assertFalse(self.target.exists())

    def test_verification_rejects_a_writer_that_ignored_the_plan(self):
        for change in (Change(4, "delete"), Change(4, "insert", "note"),
                       Change(4, "edit", "new", "TEXT_DAT")):
            with self.subTest(action=change.action), open_index(self.path) as index:
                index.scan()
                target = self.target.with_stem(change.action)
                with patch("stdf_edit_tool.edits._chunks", side_effect=lambda *_: iter([SOURCE])):
                    with self.assertRaisesRegex(OSError, "verification"):
                        save_copy(index, [change], target)
                self.assertFalse(target.exists())

    def test_save_does_not_stage_unverified_files_beside_the_destination(self):
        self.target.parent.joinpath("output").mkdir()
        target = self.target.parent / "output" / "edited.std"

        def check_staging(percent: int) -> None:
            self.assertEqual(list(target.parent.iterdir()), [])

        with open_index(self.path) as index:
            index.scan()
            save_copy(index, [Change(4, "delete")], target, check_staging)
        self.assertTrue(target.exists())

    @unittest.skipUnless(os.name == "nt", "Windows file permissions")
    def test_stdf_copy_and_csv_get_the_same_permissions_as_a_new_destination_file(self):
        import ctypes
        import subprocess

        def permissions(path: Path) -> bytes:
            get = ctypes.windll.advapi32.GetFileSecurityW
            size = ctypes.c_ulong()
            get(str(path), 4, None, 0, ctypes.byref(size))  # DACL_SECURITY_INFORMATION
            data = ctypes.create_string_buffer(size.value)
            if not get(str(path), 4, data, len(data), ctypes.byref(size)):
                raise ctypes.WinError()
            return data.raw

        folder = self.path.parent / "output"
        folder.mkdir()
        # A file-only rule for the null SID marks inheritance without granting anyone access.
        subprocess.run(["icacls.exe", str(folder), "/grant", "*S-1-0-0:(OI)(IO)(R)"], check=True, capture_output=True)
        control = folder / "normal"
        control.touch()
        expected = permissions(control)
        copy = folder / "edited.std"
        csv = folder / "notes.csv"
        with open_index(self.path) as index:
            index.scan()
            save_copy(index, [Change(4, "edit", "new", "TEXT_DAT")], copy)
            export_csv(index, CsvSelection(1, Query(kind="DTR"), 2), [4, 6], csv)
        self.assertEqual(copy.read_bytes(), SOURCE.replace(b"old", b"new"))
        self.assertEqual(self.path.read_bytes(), SOURCE)
        for path in (copy, csv):
            with self.subTest(output=path.suffix):
                self.assertTrue(permissions(path) == expected, "Output did not inherit destination file permissions")

    def test_insert_verification_reads_saved_text_without_the_writer_encoder(self):
        with open_index(self.path) as index, patch("stdf_edit_tool.edits._encode_text", return_value=b"\x03bad"):
            index.scan()
            with self.assertRaisesRegex(OSError, "verification"):
                save_copy(index, [Change(4, "insert", "expected")], self.target)
        self.assertFalse(self.target.exists())
