import unittest
from struct import pack

from stdf_edit_tool.fields import FieldError, RecordRow, decode_fields, verdict
from stdf_edit_tool.index import RecordHeader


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
