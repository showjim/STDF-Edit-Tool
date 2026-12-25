# STDF Edit Tool

See the [new viewer design and feature plan](doc/viewer-design.md) for what
is ready, what comes next and how to verify each step.

## Run the viewer

From the project directory in a Python 3.10+ virtual environment:

```powershell
python -m pip install .
stdf-edit-tool
```

For development, use `python -m pip install -e .` instead. The viewer also
runs as `python -m stdf_edit_tool` with an optional STDF file path.

Use **Open STDF** (`Ctrl+O`) for another file. Select a record type to filter
the table. **Show in file** shows the surrounding records; use **Back** to
return to the filter. **Go** (`Ctrl+G`) uses the original record number.
Cancelling a scan leaves the records already indexed available to browse.

Open `.std`, `.stdf` or gzip-compressed STDF files. Gzip input is unpacked
in a local temporary file before indexing. Cancel during decompression to
discard it. Once open, the temporary file is needed for browsing and is
removed when you close the viewer or open another file. Offsets always
refer to uncompressed bytes.

Select a row to inspect its stored fields. Click a field to read or copy its
full value. **Not stored** means the field is absent, not zero. The viewer
does not fill in defaults from earlier records. Unknown records display as
raw hex. A field decoding error is shown alongside the original bytes.

**Find** (`Ctrl+F`, then Enter) combines case-insensitive text with the
selected type, test number, head, site, part ID, hard/soft bins and
**Failures only**. Leave any box blank to match all values. Numeric filters
and part IDs are exact. Part filters follow the matching PIR/PRR pair on
each head and site, so you can find tests by their part's final bins.
Aborted, unexecuted and unknown outcomes do not count as failures.
The left panel always counts all indexed records. **Clear** removes filters.

## Save text changes to a copy

1. Finish indexing, then click **Enable editing** and confirm. The table
   continues to show the original file.
2. Choose an editable description in MIR, MRR, WRR or PRR, or select a
   DTR to edit or delete its text record. **Add DTR after** inserts a
   new note after the selected record. Each field accepts up to 255
   printable ASCII bytes. Check DTR messages carefully before deletion.
3. Use **Undo** to remove the last pending action. **Review and save copy**
   shows the final changes before you choose a new filename. Use `.gz`
   for gzip output. The viewer checks the copy before publishing it to
   that filename and never overwrites an existing file.

Test values, limits, identifiers, bins and outcomes are read-only. No audit
record is added automatically.

## Tests

Run `python -m unittest discover -s tests` to check the viewer and index.

## Original PyQt5 app

The existing desktop app displays, splits, merges and edits STDF files.
![Tool Structure](/img/Screenshot_Tool_Structure.png "Tool Structure")

## Read-only record index

The Python backend indexes records without loading all test results into
memory. It is independent of the GUI.

```python
from pathlib import Path
from stdf_edit_tool.index import open_index

with open_index(Path("sample_stdf", "demofile.stdf")) as index:
    index.scan(12)  # Read the first 12 records.
    print(index.record(12))  # First PTR, byte offset 279.
    index.scan()  # Continue to the end.
    print(len(index), index.counts["PTR"])  # 59890 54123
```

Record numbers start at 1 and byte offsets at 0. Unknown types are counted
separately as `type/subtype`. A truncated header or body raises `StdfFormatError`
at the record's starting offset. Catch it inside the `with` block to inspect
the valid prefix. Counts are partial until `index.complete` is true. This
checks record boundaries, not field values or record ordering.

Run `python -m unittest discover -s tests -p test_stdf_index.py` to check the index.
