"""Decode stored STDF V4 fields without borrowing bytes from the next record."""

from dataclasses import dataclass
from enum import StrEnum
from struct import unpack, unpack_from
from typing import NamedTuple

from .index import RecordHeader, RecordIndex
from .stdf_type_V4_2007_1 import TYPE


Scalar = int | float | str | bytes
Value = Scalar | tuple[Scalar, ...] | None

_ARRAY_COUNT = {
    "VUR": "UPD_CNT", "PGR": "INDX_CNT", "PLR": "GRP_CNT", "RDR": "NUM_BINS",
    "SDR": "SITE_CNT", "PSR": "LOCP_CNT", "NMR": "LOCM_CNT", "SSR": "CHN_CNT",
}
_OTHER_COUNTS = {
    "CDR": {"M_CLKS": "MSTR_CNT", "S_CLKS": "SLAV_CNT", "CELL_LST": "LST_CNT"},
    "MPR": {"RTN_STAT": "RTN_ICNT", "RTN_RSLT": "RSLT_CNT", "RTN_INDX": "RTN_ICNT"},
    "FTR": {"RTN_INDX": "RTN_ICNT", "RTN_STAT": "RTN_ICNT",
            "PGM_INDX": "PGM_ICNT", "PGM_STAT": "PGM_ICNT"},
    "STR": {"LIM_INDX": "LIM_CNT", "LIM_SPEC": "LIM_CNT", "COND_LST": "COND_CNT",
            "CYC_OFST": "CYCO_CNT", "PMR_INDX": "PMR_CNT", "CHN_NUM": "CHN_CNT",
            "EXP_DATA": "EXP_CNT", "CAP_DATA": "CAP_CNT", "NEW_DATA": "NEW_CNT",
            "PAT_NUM": "PAT_CNT", "BIT_POS": "BPOS_CNT", "USR1": "USR1_CNT",
            "USR2": "USR2_CNT", "USR3": "USR3_CNT", "USER_TXT": "TXT_CNT"},
}
_STR_WIDTH = {
    "CYC_OFST": "CYC_SIZE", "PMR_INDX": "PMR_SIZE", "CHN_NUM": "CHN_SIZE",
    "PAT_NUM": "PAT_SIZE", "BIT_POS": "BIT_SIZE", "USR1": "U1_SIZE",
    "USR2": "U2_SIZE", "USR3": "U3_SIZE", "USER_TXT": "UTX_SIZE",
}
_GDR_TYPES = ("B0", "U1", "U2", "U4", "I1", "I2", "I4", "R4", "R8", "", "Cn", "Bn", "Dn", "N1")


class FieldError(ValueError):
    """The declared field layout cannot be read from this payload."""

    def __init__(self, message: str, *, decoded: tuple["Field", ...] = ()) -> None:
        super().__init__(message)
        self.decoded = decoded


def _text(value: Value) -> str:
    if value is None:
        return "Not stored"
    if isinstance(value, tuple):
        return "[" + ", ".join(_text(item) for item in value) + "]"
    if isinstance(value, bytes):
        return value.hex(" ") if value else "0 bytes"
    if isinstance(value, float):
        return format(value, ".9g")
    if isinstance(value, str) and (not value.strip() or not value.isprintable()):
        return repr(value)
    return str(value)


class Field(NamedTuple):
    name: str
    code: str
    value: Value
    offset: int = 0

    @property
    def data_type(self) -> str:
        if self.code == "raw":
            return self.code
        base = self.code.removeprefix("K0")
        return ("kx" if base != self.code else "") + base[0] + "*" + base[1:]

    @property
    def text(self) -> str:
        if self.code == "B1" and isinstance(self.value, int):
            return f"0x{self.value:02X}"
        return _text(self.value)


class _Cursor:
    def __init__(self, raw: bytes, cpu_type: int) -> None:
        self.raw = raw
        self.pos = 0
        self.order = "big" if cpu_type == 1 else "little"
        self.cpu_type = cpu_type

    def take(self, size: int) -> bytes:
        start = self.pos
        if start + size > len(self.raw):
            raise FieldError(f"Needs {size} bytes at body offset {start}, only {len(self.raw) - start} remain")
        self.pos += size
        return self.raw[start:self.pos]

    def unsigned(self, size: int) -> int:
        return int.from_bytes(self.take(size), self.order)

    def scalar(self, code: str) -> Scalar:
        if code in ("Cn", "Sn", "Bn"):
            data = self.take(self.unsigned(2 if code == "Sn" else 1))
            return data if code == "Bn" else data.decode("ascii", "backslashreplace")
        if code == "Dn":
            bits = self.unsigned(2)
            return f"{bits} bits: " + self.take((bits + 7) // 8).hex(" ")
        if code == "N1":
            return self.unsigned(1) & 0x0F
        data = self.take(int(code[1:]))
        if code[0] == "C":
            return data.decode("ascii", "backslashreplace")
        if code[0] in "UIB":
            return int.from_bytes(data, self.order, signed=code[0] == "I")
        if code in ("R4", "R8"):
            if self.cpu_type == 0:
                return "VAX (raw): " + data.hex(" ")
            return unpack((">" if self.cpu_type == 1 else "<") + ("f" if code == "R4" else "d"), data)[0]
        raise FieldError(f"Unsupported data type {code}")

    def array(self, code: str, count: int) -> tuple[Scalar, ...]:
        if code == "N1":
            raw = self.take((count + 1) // 2)
            return tuple((raw[i // 2] >> (4 * (i % 2))) & 0x0F for i in range(count))
        return tuple(self.scalar(code) for _ in range(count))

    def generic(self, count: int) -> tuple[str, ...]:
        entries = []
        for _ in range(count):
            tag = self.unsigned(1)
            if tag >= len(_GDR_TYPES) or not _GDR_TYPES[tag]:
                raise FieldError(f"Unknown GDR data code {tag}")
            code = _GDR_TYPES[tag]
            entries.append("Pad" if tag == 0 else f"{code}: {_text(self.scalar(code))}")
        return tuple(entries)


def decode_fields(name: str, raw: bytes, cpu_type: int) -> list[Field]:
    """Return physical values, including absent trailing fields as None."""
    return _decode_fields(name, raw, cpu_type, metadata_only=False)


def _decode_fields(name: str, raw: bytes, cpu_type: int, *, metadata_only: bool) -> list[Field]:
    if name not in TYPE:
        return [Field("Raw bytes", "raw", raw)]
    cursor = _Cursor(raw, cpu_type)
    fields: list[Field] = []
    integers: dict[str, int] = {}
    if name == "GDR":
        count = cursor.unsigned(2)
        fields.append(Field("FLD_CNT", "U2", count))
        fields.append(Field("GEN_DATA", "Vn", cursor.generic(count), 2))
    else:
        for key, code in TYPE[name]["body"]:
            offset = cursor.pos
            if offset == len(raw):
                # These arrays, unlike optional MPR.RTN_INDX, can be omitted only for a zero count.
                if (name == "MPR" and key in ("RTN_STAT", "RTN_RSLT")) or (name == "SDR" and key == "SITE_NUM"):
                    counter = _ARRAY_COUNT.get(name) or _OTHER_COUNTS[name][key]
                    if integers.get(counter):
                        raise FieldError(f"{name}.{key}: missing array for nonzero {counter}", decoded=tuple(fields))
                elif metadata_only:
                    break
            value: Value = None
            if cursor.pos < len(raw):
                try:
                    if code.startswith("K0"):
                        counter = _ARRAY_COUNT.get(name) or _OTHER_COUNTS[name][key]
                        count = integers[counter]
                        if name == "STR" and key in _STR_WIDTH and count:
                            width = integers[_STR_WIDTH[key]]
                            if width == 0 or (key != "USER_TXT" and width not in (1, 2, 4, 8)):
                                raise FieldError(f"Invalid array element width {width}")
                            code = ("K0C" if key == "USER_TXT" else "K0U") + str(width)
                        element = code[2:]
                        if metadata_only:
                            if element == "Cn":
                                for _ in range(count):
                                    cursor.take(cursor.unsigned(1))
                            else:
                                cursor.take((count + 1) // 2 if element == "N1" else count * int(element[1:]))
                            continue
                        value = cursor.array(element, count)
                    else:
                        value = cursor.scalar(code)
                        if isinstance(value, int):
                            integers[key] = value
                except FieldError as exc:
                    raise FieldError(f"{name}.{key}: {exc}", decoded=tuple(fields)) from exc
            fields.append(Field(key, code, value, offset))
    if cursor.pos < len(raw):
        fields.append(Field("Trailing bytes", "raw", raw[cursor.pos:], cursor.pos))
    return fields


def read_fields(index: RecordIndex, header: RecordHeader) -> list[Field]:
    return decode_fields(header.name, index.payload(header), index.cpu_type)


class Verdict(StrEnum):
    NONE = ""
    PASS = "Pass"
    FAIL = "Fail"
    UNKNOWN = "Unknown"
    NOT_RUN = "Not run"
    ABORTED = "Aborted"


def verdict(values: dict[str, Value]) -> Verdict:
    flags = values.get("PART_FLG")
    if isinstance(flags, int):
        if flags & 0x04:
            return Verdict.ABORTED
        if flags & 0x10:
            return Verdict.UNKNOWN
        return Verdict.FAIL if flags & 0x08 else Verdict.PASS
    flags = values.get("TEST_FLG")
    if isinstance(flags, int):
        if flags & 0x10:
            return Verdict.NOT_RUN
        if flags & 0x20:
            return Verdict.ABORTED
        if flags & 0x40:
            return Verdict.UNKNOWN
        return Verdict.FAIL if flags & 0x80 else Verdict.PASS
    return Verdict.NONE


def test_prefix(name: str, raw: bytes, cpu_type: int) -> dict[str, Value]:
    """Search fixed test fields without decoding strings or scan arrays."""
    # STR adds CONT_FLG before TEST_NUM and PSR_REF before TEST_FLG.
    scan = name == "STR"
    if len(raw) < (10 if scan else 7):
        raise FieldError(f"{name}: incomplete test header")
    fmt = ("<" if cpu_type != 1 else ">") + ("xIBB2xB" if scan else "IBBB")
    test, head, site, flags = unpack_from(fmt, raw)
    return {"TEST_NUM": test, "HEAD_NUM": head, "SITE_NUM": site, "TEST_FLG": flags}


# After TEST_FLG a PTR has only fixed-size values and length-prefixed strings.
_PTR_TAIL = tuple((key, 0 if code == "Cn" else int(code[1:])) for key, code in TYPE["PTR"]["body"][4:])


def test_metadata(name: str, raw: bytes, cpu_type: int) -> tuple[dict[str, Value], str]:
    """Validate stored test fields without expanding result arrays or losing a readable verdict."""
    values = test_prefix(name, raw, cpu_type)
    if name == "PTR":
        if len(raw) == 12:
            return values, ""
        pos = 7
        for key, width in _PTR_TAIL:
            if pos == len(raw):
                break
            end = pos + (width or 1 + raw[pos])
            if end > len(raw):
                return values, f"PTR.{key}: truncated field at body offset {pos}"
            if key == "TEST_TXT":
                values[key] = raw[pos + 1:end].decode("ascii", "backslashreplace")
            pos = end
        return values, ""

    warning = ""
    try:
        fields = _decode_fields(name, raw, cpu_type, metadata_only=True)
    except FieldError as exc:
        fields = list(exc.decoded)
        warning = str(exc)
    for field in fields:
        if field.name in ("TEST_TXT", "VECT_NAM"):
            values[field.name] = field.value
    return values, warning


@dataclass(frozen=True, slots=True)
class RecordRow:
    """Compact display row. Cached pages do not keep complete measurement arrays."""

    header: RecordHeader
    head_site: str = ""
    test: str = ""
    description: str = ""
    result: str = ""
    status: str = ""
    inherited_unit: tuple[str, int] | None = None

    @classmethod
    def from_fields(cls, header: RecordHeader, values: dict[str, Value],
                    inherited_unit: tuple[str, int] | None = None) -> "RecordRow":
        return RecordData.from_fields(header, values, inherited_unit).preview()


class Measurement(NamedTuple):
    value: Value
    unit: str
    valid: bool

    def preview(self) -> str:
        value = self.value
        if isinstance(value, float):
            text = f"{value:.7g}"
        elif isinstance(value, tuple) and value:
            text = ", ".join(f"{n:.7g}" if isinstance(n, float) else str(n) for n in value[:2])
            if len(value) > 2:
                text += f" (+{len(value) - 2})"
        else:
            return ""
        if not self.valid:
            return "Invalid"
        return f"{text} {self.unit}" if self.unit else text


@dataclass(frozen=True, slots=True)
class RecordData:
    """Resolved fields for one record, before display rounding or MPR truncation."""

    header: RecordHeader
    head: int | None
    site: int | tuple[Scalar, ...] | None
    test: int | None
    description: str
    result: str | Measurement
    status: str
    inherited_unit: tuple[str, int] | None

    @classmethod
    def from_fields(cls, header: RecordHeader, values: dict[str, Value],
                    inherited_unit: tuple[str, int] | None = None) -> "RecordData":
        head, site = values.get("HEAD_NUM"), values.get("SITE_NUM")
        test = values.get("TEST_NUM")
        description = next((str(values[key]) for key in (
            "TEST_TXT", "TEST_NAM", "VECT_NAM", "PART_ID", "LOT_ID", "WAFER_ID",
            "SEQ_NAME", "TEXT_DAT", "HBIN_NAM", "SBIN_NAM", "PSR_NAM", "CHAN_NAM",
        ) if values.get(key)), "")
        result: str | Measurement = ""
        if header.name == "PRR":
            result = "  ".join(f"{prefix}{values[key]}" for key, prefix in
                               (("HARD_BIN", "HB "), ("SOFT_BIN", "SB "))
                               if values.get(key) not in (None, 65535))
        elif header.name in ("PTR", "MPR"):
            flags, param = values.get("TEST_FLG"), values.get("PARM_FLG")
            value = values.get("RESULT") if header.name == "PTR" else values.get("RTN_RSLT")
            unit = inherited_unit[0] if inherited_unit else values.get("UNITS")
            valid = isinstance(flags, int) and isinstance(param, int) and not (flags & 0x3F or param & 7)
            result = Measurement(value, unit if isinstance(unit, str) and unit != "\x00" else "", valid)
        elif header.name == "FTR":
            text, count, opt = values.get("RSLT_TXT"), values.get("NUM_FAIL"), values.get("OPT_FLAG")
            if isinstance(text, str) and text:
                result = text
            elif isinstance(count, int) and isinstance(opt, int) and not opt & 8:
                result = f"{count} failed pin" + ("" if count == 1 else "s")
        return cls(header, head if isinstance(head, int) else None, site if isinstance(site, (int, tuple)) else None,
                   test if isinstance(test, int) else None, description, result, verdict(values).value, inherited_unit)

    def preview(self) -> RecordRow:
        location = ""
        if self.head is not None:
            location = f"{self.head}/{self.site}" if isinstance(self.site, int) else str(self.head)
        result = self.result.preview() if isinstance(self.result, Measurement) else self.result
        return RecordRow(self.header, location, "" if self.test is None else str(self.test),
                         self.description, result, self.status, self.inherited_unit)


class RecordSummaries:
    """Resolve units in original file order for both previews and full rows."""

    def __init__(self, index: RecordIndex) -> None:
        self._index = index
        self._units: dict[int, str] = {}

    def _inherited(self, header: RecordHeader, values: dict[str, Value]) -> tuple[str, int] | None:
        test = values.get("TEST_NUM")
        # A single NUL explicitly clears the default, unlike a zero-length C*n.
        if header.name not in ("PTR", "MPR") or values.get("UNITS") or not isinstance(test, int):
            return None
        number = self._index.first_test(header, test)
        if number is None or number >= header.number:
            return None
        if number not in self._units:
            try:
                fields = read_fields(self._index, self._index.record(number))
            except FieldError as exc:
                raise FieldError(f"Cannot inherit UNITS from {header.name} #{number}: {exc}") from exc
            unit = next(f.value for f in fields if f.name == "UNITS")
            self._units[number] = unit if isinstance(unit, str) and unit != "\x00" else ""
        return (self._units[number], number) if self._units[number] else None

    def _resolve(self, header: RecordHeader) -> RecordData:
        values = {f.name: f.value for f in read_fields(self._index, header)}
        if header.name == "PRR" and values.get("PART_FLG") is None:
            raise FieldError("PRR: missing PART_FLG")
        if header.name in ("PTR", "MPR", "FTR", "STR") and values.get("TEST_FLG") is None:
            raise FieldError(f"{header.name}: missing TEST_FLG")
        return RecordData.from_fields(header, values, self._inherited(header, values))

    def data(self, header: RecordHeader) -> RecordData:
        """Decode strictly: a bad record must not become an exportable error preview."""
        try:
            return self._resolve(header)
        except FieldError as exc:
            raise FieldError(f"Record #{header.number}: {exc}", decoded=exc.decoded) from exc

    def row(self, header: RecordHeader) -> RecordRow:
        if header.name not in ("MIR", "PIR", "PRR", "PTR", "FTR", "MPR", "STR", "TSR", "HBR",
                               "SBR", "SDR", "PCR", "PMR", "WIR", "WRR", "PSR", "BPS", "DTR"):
            return RecordRow(header)
        try:
            return self._resolve(header).preview()
        except FieldError as exc:
            return RecordRow(header, description=str(exc), status="Error")
