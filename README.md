# STDF Edit Tool

Open an STDF file, find a failing test, and compare it with the records
around it. You can also correct a description or add a note to a **new
copy**. The original file stays read-only.

Works offline with STDF V4 and V4-2007.1 records in `.std`, `.stdf` and
gzip-compressed files.

![Record 13 selected: test 1100 failed on site 2. The panel on the right shows the stored result and flags.](img/viewer-overview.png)

*In this training example, test 1100 passed on site 1 (record 12) and
failed on site 2 (record 13). The screenshots use synthetic data.*

## Start on Windows

**Have the portable ZIP?** Extract the whole folder and double-click
`STDF-Edit-Tool.exe`. Keep the `_internal` folder beside the executable.
You do not need a separate Python installation.

**Have the source code?** With Python 3.11 or newer, open PowerShell in
the project folder and run:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\stdf-edit-tool.exe
```

## Open and inspect a file

1. Click **Open STDF** (`Ctrl+O`). You can browse while the viewer counts records.
2. Select a record type on the **left**, or choose **All** for the original file order.
3. Select a row in the **middle**. The **right** panel shows field names,
   types and values. Click a field to read or copy its full value below the table.

**Try the included sample:** Open [demofile.stdf](sample_stdf/demofile.stdf),
press `Ctrl+G`, enter `12` and press Enter. You should see a parametric test
record (PTR) for test `1000`, head `1`, site `0`, at byte offset `279`.

## Find failures on one site

In the training example, we want to see only failed leakage measurements
on site 2:

1. Select **PTR** on the left.
2. Press `Ctrl+F`, enter `leakage`, and enter `2` in **Site**.
3. Check **Failures only** and click **Find**.

![The leakage filter returns failed PTRs on site 2 and keeps their original record numbers.](img/find-failures.png)

Select a match and click **Show in file** to see what happened before and
after it. **Back to results** returns to the same match. **Clear** removes
all filters.

| To find... | Use... |
| --- | --- |
| A field name or part of a value | Text search, which ignores uppercase and lowercase |
| A specific test on one tester site | **Test #**, **Head** and **Site** together |
| A device's tests by its final bin | **Part ID**, **Hard bin** or **Soft bin**. The viewer pairs part start and result records by head and site. |
| Only confirmed failures | **Failures only**. Aborted, unexecuted and unknown outcomes are excluded. |

Leave unused boxes blank. The counts on the left cover the whole indexed
file. The bottom bar tells you how many records match.

## Edit text without changing the original

After indexing finishes, click **Enable editing** and confirm. Select a
record, then choose the field and click **Edit text**.

| Record | What you can change |
| --- | --- |
| MIR | Lot user text (`USER_TXT`) |
| MRR or WRR | Lot or wafer descriptions (`USR_DESC`, `EXC_DESC`) |
| PRR | Part description (`PART_TXT`) |
| DTR | Datalog text (`TEXT_DAT`). You can also insert or delete a DTR. |

![Edit mode on DTR 5, with two pending changes, Undo and Review and save copy.](img/edit-text.png)

Use **Add DTR after** to add a note after the selected record. Check the
message before using **Delete DTR**: it may contain diagnostic information.
Each field accepts up to 255 printable ASCII characters.

The table still shows the original data. **Undo** removes the last pending
action. Click **Review and save copy** to check the changes by record number.

![Review showing the original and revised DTR text, a new note and the Save new copy button.](img/review-changes.png)

Choose **Save new copy** and enter a new filename. Use `.gz` for compressed
output. The viewer checks the original content, reopens the copy and verifies
record counts, changed fields and unchanged bytes. It never overwrites an
existing file. If the original changed, reopen it and review the edits again.

The copy is verified in local temporary storage, not beside the destination.
Choose a destination on the same drive as that storage. To use another
drive, move the verified copy afterward.

**Protected:** Measurements, limits, identifiers, bins and pass/fail results
cannot be edited. The viewer does not add an audit record automatically.

## What a message means

| Message | What to do |
| --- | --- |
| **Not stored** | The field is absent, not zero. The viewer shows stored fields rather than filling in defaults from earlier records. |
| **Partial counts** | Indexing was cancelled or a record was cut short. You can inspect earlier records, but editing is disabled. |
| **Unknown type** (for example `201/7`) | Select the record to inspect its raw bytes. Unknown records are preserved when saving. |
| **Decompressing STDF** | A local temporary file is being prepared. Cancel to discard it. Otherwise it is removed when you close or switch files. Offsets refer to uncompressed data. |

<details>
<summary>For developers: install, test and read the index from Python</summary>

Use `python -m pip install -e .` for an editable install. Start with
`python -m stdf_edit_tool` and an optional file path. Run
`python -m unittest discover -s tests` to check the viewer and backend.

See the [design and feature plan](doc/viewer-design.md) for verification
steps and packaging instructions.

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

</details>
