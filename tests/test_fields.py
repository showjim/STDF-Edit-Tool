import unittest
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory

from stdf_edit_tool.fields import FieldError, RecordData, RecordRow, RecordSummaries, decode_fields, verdict
from stdf_edit_tool.formatting import CSV_COLUMNS, clipboard_formats, csv_cells, display_cells
from stdf_edit_tool.index import RecordHeader, open_index


class RecordFieldsTests(unittest.TestCase):
    def test_functional_summary_respects_pin_count_validity_and_result_text(self):
        header = RecordHeader(1, 0, 0, 15, 20)
        self.assertEqual(RecordRow.from_fields(header, {"OPT_FLAG": 0, "NUM_FAIL": 3}).result,
                         "3 failed pins")
        self.assertEqual(RecordRow.from_fields(header, {"OPT_FLAG": 8, "NUM_FAIL": 3}).result, "")
        self.assertEqual(RecordRow.from_fields(header, {"RSLT_TXT": "timeout"}).result, "timeout")

    def test_zero_result_is_not_an_omitted_trailing_field(self):
        raw = pack("<IBBBBf", 18, 1, 0, 0x80, 0, 0.0)
        fields = {f.name: f for f in decode_fields("PTR", raw, 2)}
        self.assertEqual(fields["RESULT"].text, "0")
        self.assertEqual(fields["SITE_NUM"].value, 0)
        self.assertIsNone(fields["UNITS"].value)
        self.assertEqual(verdict({k: f.value for k, f in fields.items()}), "Fail")

    def test_odd_nibble_count_does_not_shift_following_results(self):
        raw = pack(">IBBBBHH", 7, 1, 2, 0, 0, 3, 1) + b"\x21\x03" + pack(">f", -0.25)
        values = {f.name: f.value for f in decode_fields("MPR", raw, 1)}
        self.assertEqual(values["RTN_STAT"], (1, 2, 3))
        self.assertEqual(values["RTN_RSLT"], (-0.25,))

    def test_scan_arrays_use_the_record_specific_widths(self):
        raw = (
            pack("<BIBBHB", 0, 55, 1, 2, 1, 0) + bytes(5)
            + pack("<BBHHQIIQIHH", 0, 0, 0, 0, 1024, 1, 1, 0, 0, 0, 0)
            + bytes([2, 1]) + bytes(7) + pack("<H", 0)
            + pack("<HHHB", 1, 300, 1, 7)
        )
        fields = {f.name: f for f in decode_fields("STR", raw, 2)}
        self.assertEqual(fields["CYC_OFST"].value, (300,))
        self.assertEqual(fields["PMR_INDX"].value, (7,))
        self.assertEqual(fields["PMR_INDX"].data_type, "kxU*1")

    def test_bad_string_length_is_not_silently_shortened(self):
        with self.assertRaisesRegex(FieldError, "DTR.TEXT_DAT"):
            decode_fields("DTR", b"\x05abc", 2)


class RecordFormattingTests(unittest.TestCase):
    def test_signed_r4_and_full_mpr_use_decoded_values_not_the_preview(self):
        values = (-1.23456789, 0.0, 3.14159265, -0.0)
        raw = pack(">IBBBBHH4f", 0, 2, 0, 0x80, 0, 0, len(values), *values)
        fields = {f.name: f.value for f in decode_fields("MPR", raw, 1)}
        data = RecordData.from_fields(RecordHeader(27, 0, len(raw), 15, 15), fields, ("mA", 2))
        preview = data.preview()
        self.assertEqual(display_cells(preview), (27, "MPR", "2/0", "0", "", "-1.234568, 0 (+2) mA", "Fail"))
        text, html = clipboard_formats([preview])
        self.assertEqual(text.splitlines()[1].split("\t")[5], "-1.234568, 0 (+2) mA")
        self.assertIn("-1.234568,", html)
        cells = csv_cells(data)
        self.assertEqual(cells[:6], ("27", "MPR", "2", "0", "0", ""))
        self.assertEqual(cells[7:], ("mA", "Fail"))
        self.assertEqual(pack(">4f", *(float(n) for n in cells[6].split(";"))), pack(">4f", *values))

    def test_csv_resolves_units_in_file_order_even_for_out_of_order_reads(self):
        def point(sub, unit=None):
            body = pack("<IBBBB", 99, 1, 0, 0, 0)
            if sub == 15:
                body += pack("<HH", 0, 1)
            body += pack("<f", -1.23456789)
            if unit is not None:
                body += bytes(14 if sub == 10 else 22) + bytes([len(unit)]) + unit
            return pack("<HBB", len(body), 15, sub) + body

        raw = (b"\x02\x00\x00\x0a\x02\x04" + point(10, b"V") + point(15, b"A")
               + point(10, b"mV") + point(10) + point(15, b"") + point(10, b"\0") + point(10))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "units.std"
            path.write_bytes(raw)
            with open_index(path) as index:
                index.scan()
                reader = RecordSummaries(index)
                rows = [csv_cells(reader.data(index.record(n))) for n in (8, 7, 6, 5, 4, 3, 2)]
                self.assertEqual([row[7] for row in rows], ["V", "", "A", "V", "mV", "A", "V"])
                for row in rows:
                    self.assertEqual(pack("<f", float(row[6])), pack("<f", -1.23456789))
                self.assertEqual(reader.row(index.record(5)).inherited_unit, ("V", 2))
            self.assertEqual(path.read_bytes(), raw)

    def test_missing_invalid_and_zero_measurements_are_distinct_and_keep_units(self):
        header = RecordHeader(7, 0, 0, 15, 10)
        for result, flags, param, expected in (
            (None, 2, 0, ""), (0.0, 0, 0, "0"), (-2.5, 0x80, 0, "-2.5"),
            (1.0, 2, 0, "Invalid"), (1.0, 0, 1, "Invalid"), (float("inf"), 0, 0, "Invalid"),
        ):
            with self.subTest(result=result, flags=flags, param=param):
                data = RecordData.from_fields(header, {
                    "RESULT": result, "TEST_FLG": flags, "PARM_FLG": param, "UNITS": "dB(A)",
                })
                self.assertEqual(csv_cells(data)[6:8], (expected, "dB(A)"))
        mpr = RecordData.from_fields(RecordHeader(8, 0, 0, 15, 15), {
            "TEST_FLG": 0, "PARM_FLG": 0, "RTN_RSLT": (-1.25, float("nan"), 0.0),
        })
        self.assertEqual(csv_cells(mpr)[6], "-1.25;Invalid;0")

    def test_csv_preserves_site_lists_bins_and_text_without_confusing_formulas_with_numbers(self):
        self.assertEqual(CSV_COLUMNS, ("Record #", "Type", "Head", "Site", "Test #", "Name / ID",
                                      "Result / Bin", "Unit", "P/F"))
        sdr = RecordData.from_fields(RecordHeader(2, 0, 0, 1, 80), {"HEAD_NUM": 0, "SITE_NUM": (0, 3, 12)})
        self.assertEqual(csv_cells(sdr), ("2", "SDR", "0", "0;3;12", "", "", "", "", ""))
        self.assertEqual(sdr.preview().head_site, "0")
        prr = RecordData.from_fields(RecordHeader(8, 0, 0, 5, 20), {
            "PART_ID": "00042", "PART_FLG": 8, "HARD_BIN": 0, "SOFT_BIN": 65535,
        })
        self.assertEqual(csv_cells(prr)[5:], ("00042", "HB 0", "", "Fail"))
        ftr = RecordData.from_fields(RecordHeader(9, 0, 0, 15, 20), {
            "TEST_TXT": ' \t=1+2,"pin"\r\nnext', "RSLT_TXT": "-1+2", "TEST_FLG": 0,
        })
        self.assertEqual(csv_cells(ftr)[5:], ("' \t=1+2,\"pin\"\r\nnext", "'-1+2", "", "Pass"))
        ptr = RecordData.from_fields(RecordHeader(10, 0, 0, 15, 10), {
            "TEST_FLG": 0, "PARM_FLG": 0, "RESULT": -1.0, "UNITS": "+2", "TEST_TXT": "@test",
        })
        self.assertEqual(csv_cells(ptr)[5:8], ("'@test", "-1", "'+2"))

    def test_csv_rejects_raw_vax_measurements_and_does_not_export_error_previews(self):
        for kind, sub in (("PTR", 10), ("MPR", 15)):
            raw = pack("<IBBBB", 42, 1, 2, 0, 0) + (pack("<HH", 0, 1) if sub == 15 else b"") + bytes(4)
            fields = {f.name: f.value for f in decode_fields(kind, raw, 0)}
            data = RecordData.from_fields(RecordHeader(12, 0, len(raw), 15, sub), fields)
            with self.subTest(kind=kind), self.assertRaisesRegex(FieldError, r"#12.*VAX"):
                csv_cells(data)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "damaged.std"
            path.write_bytes(b"\x02\x00\x00\x0a\x02\x04" + pack("<HBB", 2, 50, 30) + b"\x05A")
            with open_index(path) as index:
                index.scan()
                reader = RecordSummaries(index)
                preview = reader.row(index.record(2))
                self.assertEqual(preview.status, "Error")
                self.assertTrue(preview.description.startswith("DTR.TEXT_DAT:"))
                with self.assertRaisesRegex(FieldError, r"#2.*TEXT_DAT"):
                    reader.data(index.record(2))
