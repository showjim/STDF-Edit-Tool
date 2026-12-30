"""Qt-independent projections of STDF records for display, clipboard and CSV."""

import re
from collections.abc import Iterable
from html import escape
from math import isfinite

from .fields import FieldError, Measurement, RecordData, RecordRow


DISPLAY_COLUMNS = ("Record #", "Type", "Head/Site", "Test #", "Name / ID", "Result / Bin", "P/F")
CSV_COLUMNS = ("Record #", "Type", "Head", "Site", "Test #", "Name / ID", "Result / Bin", "Unit", "P/F")
_CELL_ESCAPES = str.maketrans({"\t": r"\t", "\r": r"\r", "\n": r"\n", "\0": r"\0"})
_DECIMAL = r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
_MEASUREMENT = re.compile(rf"{_DECIMAL}(?:, {_DECIMAL}(?: \(\+\d+\))?)?(?: [A-Za-z%][A-Za-z0-9%./^ _-]*)?")


def display_cells(row: RecordRow) -> tuple[int | str, ...]:
    return (row.header.number, row.header.name, row.head_site, row.test,
            row.description, row.result, row.status)


def _protect_text(text: str) -> str:
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def _clipboard_cell(value: str | int, numeric: bool) -> tuple[str, str]:
    text = str(value).translate(_CELL_ESCAPES)
    number = re.fullmatch(_DECIMAL, text)
    if numeric and number:
        return text, f"<td>{text}</td>"
    plain = text
    if not number and not (numeric and _MEASUREMENT.fullmatch(text)):
        plain = "'" + text if text.lstrip().startswith('"') else _protect_text(text)
    # Excel otherwise converts head/site to a date and drops leading zeros from PART_ID.
    content = escape(text).replace(" ", "&#32;")
    return plain, rf"""<td style='mso-number-format:"\@"'>{content}</td>"""


def clipboard_formats(rows: Iterable[RecordRow]) -> tuple[str, str]:
    lines = ["\t".join(DISPLAY_COLUMNS)]
    headers = "".join(f"<th>{escape(name)}</th>" for name in DISPLAY_COLUMNS)
    table = [f"<table><tr>{headers}</tr>"]
    for row in rows:
        numeric = (0, 3, 5) if row.header.name in ("PTR", "MPR") else (0, 3)
        cells = [_clipboard_cell(value, col in numeric) for col, value in enumerate(display_cells(row))]
        lines.append("\t".join(text for text, _ in cells))
        table.append("<tr>" + "".join(cell for _, cell in cells) + "</tr>")
    table.append("</table>")
    return "\n".join(lines), "".join(table)


def _csv_measurement(measurement: Measurement, number: int) -> str:
    value = measurement.value
    if value is None:
        return ""
    values = value if isinstance(value, tuple) else (value,)
    results = []
    for reading in values:
        if not isinstance(reading, float):
            raise FieldError(f"Record #{number}: expected numeric R*4 data; raw VAX values cannot be exported.")
        if not measurement.valid:
            return "Invalid"
        results.append(format(reading, ".9g") if isfinite(reading) else "Invalid")
    return ";".join(results)


def csv_cells(record: RecordData) -> tuple[str, ...]:
    """Return nine unquoted cells for a CSV writer, without parsing the displayed row."""
    site = record.site
    if isinstance(site, tuple):
        sites = ";".join(str(n) for n in site)
    else:
        sites = "" if site is None else str(site)
    if isinstance(record.result, Measurement):
        result = _csv_measurement(record.result, record.header.number)
        unit = _protect_text(record.result.unit)
    else:
        result = _protect_text(record.result)
        unit = ""
    return (str(record.header.number), record.header.name, "" if record.head is None else str(record.head),
            sites, "" if record.test is None else str(record.test), _protect_text(record.description),
            result, unit, record.status)
