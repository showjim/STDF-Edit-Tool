**English** | [简体中文](README_zh.md)
# STDF Edit Tool

Inspect STDF V4 and V4-2007.1 files offline. Find failed tests and edit
notes in a **new copy**. The original stays read-only.

![Record 13 selected: test 1100 failed on site 2. The panel on the right shows the stored result and flags.](img/viewer-overview.png)

*Synthetic example: test 1100 passed on site 1 and failed on site 2.*

## Start on Windows

**Portable ZIP:** Extract the whole folder and run `STDF-Edit-Tool.exe`.
Keep `_internal` beside it. No Python installation needed.

**From source:** Run in PowerShell with Python 3.11 or newer:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\stdf-edit-tool.exe
```

## Inspect and search

1. `Ctrl+O` opens `.std`, `.stdf` or `.gz`. Select a record to inspect its fields.
2. `Ctrl+G` jumps to an original record number, even when filtered.
3. `Ctrl+F` searches values. Enable **Include field names** to find names like `SITE_NUM`.

Hover over **Type** or **Count** in the left sidebar to see a record's full
name and purpose. Unrecognized types show `REC_TYP` and `REC_SUB` instead.

**Try it:** Open [demofile.stdf](sample_stdf/demofile.stdf), select **PTR**,
check **Failures only** and click **Find**. Expect 108 matches. Narrow them
by test, head, site, part ID or bin.

![Synthetic example: ten failed leakage PTRs on site 2, with Export CSV in the toolbar.](img/find-failures.png)

**Show in file** reveals nearby records. **Back to results** restores your
selection without repeating the search. **Clear** removes all filters.

## Export filtered records (v0.7.0 preview)

After a type filter or search finishes, click **Export CSV**. Check the
filter and row count, then click **Choose file**. Use a new `.csv` filename
in a local, non-synced folder. You can cancel without leaving a partial file.

![Export CSV confirms the ten matching PTRs before asking for a filename.](img/export-csv.png)

If the name is taken or the folder is blocked, click **Choose file** again.
You can scroll or copy long paths and error messages. On shared Windows PCs,
choose a folder with the right access permissions for your data.

![An existing file is protected. Choose file is available again for the same ten PTRs.](img/export-csv-retry.png)

The CSV includes **all matching original records** in table order, not just
the selected row. Pending edits stay pending. There is no 10,000-row limit.
Unfiltered **All**, **Show in file**, incomplete results and decoding errors
block export. After changing a search field, click **Find** again.

The nine columns keep the original record number, split Head and Site, and
put units in **Unit**. PTR measurements retain their stored precision. Each
MPR lists all readings in one cell, separated by semicolons. Missing values
are blank; invalid readings show `Invalid`.

**Excel:** CSV has no cell types. Use **Data > From Text/CSV** with automatic
type detection off. Import **Name / ID** as text to keep leading zeros.
Excel cells hold at most **32,767 characters**. The CSV keeps the full MPR
list. For longer lists, use a CSV reader that supports large fields; Excel
may split a record across rows and misplace its **P/F** value.

## Prioritize failures (v0.7.0 preview)

After a complete scan without a recovery warning, click **Failure Summary**.
It starts with the whole original file, even if the main table is filtered.
Each readable PRR counts as one attempt, not necessarily a unique device.
The attempt pass rate is `Pass / (Pass + Fail)`.

Choose a **Head/Site** and optionally one hard or soft bin. Click a count,
a first failure or an evidence gap to list the contributing PRRs in file
order. Sorting a column does not change the first-failure ranks.

![Failure Summary: selecting Core leakage lists six failed attempts on site 2.](img/failure-summary.png)

*Synthetic example: 12 of 16 failed attempts have a known first failure
(75% evidence coverage). Test 1100 failed first in six of the 16 (37.5%).
The first recorded failure is evidence, not proof of the cause.*

## Inspect one DUT attempt

After indexing finishes, select a PIR, PRR, PTR, MPR, FTR or STR and click
**Show DUT**. The read-only dialog follows one head and site from PIR to
PRR, even when other sites are interleaved. **No test records logged** means
the file contains no detailed tests for that attempt, not that it passed.

From **Failure Summary**, select an attempt and click **Show DUT** to start
at its first recorded failure, or at the PRR if none was logged. If the
pair is uncertain, use **Show in file** to inspect the PRR directly.

![Show DUT: PRR 25 on site 2 has its first failure at PTR 13.](img/summary-dut.png)

- Select up to 10,000 rows and use `Ctrl+C`, `Ctrl+Insert` or **Copy rows**. A normal
  Excel paste keeps head/site pairs and part IDs as text, including leading
  zeros. Text editors receive tab-separated summaries. Both formats include
  headers and original record numbers.
- Double-click a row or choose **Show in file** to inspect its original
  fields. Press `Esc` instead to return without changing your selection.

**Back to summary** restores your scope and selected attempt. Close the
summary to return to the previous search without losing pending edits.

![Record 13 in the original file with TEST_FLG and RESULT visible, and Back to summary at bottom right.](img/summary-in-file.png)

**Not stored** means absent, not zero. Inherited units show their source.
Partial scans and damaged gzip files are read-only. Recovered data is unverified.
**Show DUT** requires a complete scan without a recovery warning.

## Edit a copy

After indexing, confirm **Enable editing**. Edit descriptions in MIR, MRR,
WRR or PRR, or add, edit or delete a DTR note. Use up to 255 printable
ASCII characters. Measurements, limits, IDs, bins and outcomes stay locked.

![Edit mode on DTR 5, with two pending changes, Undo and Review and save copy.](img/edit-text.png)

The table still shows the original. Use **Undo** or **Review and save copy**.
Check DTRs for diagnostic messages before deleting them.

![Review showing the original and revised DTR text, a new note and the Save new copy button.](img/review-changes.png)

Choose **Save new copy** and enter a new filename (`.gz` for compression).
The viewer verifies the copy and never overwrites an existing file.

[Developer guide: design, Python example, tests and builds](doc/viewer-design.md)
