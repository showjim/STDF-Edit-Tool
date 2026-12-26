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

![The leakage filter returns failed PTRs on site 2 and keeps their original record numbers.](img/find-failures.png)

**Show in file** reveals nearby records. **Back to results** restores your
selection without repeating the search. **Clear** removes all filters.

## Inspect one DUT attempt

After indexing finishes, select a PIR, PRR, PTR, MPR, FTR or STR and click
**Show DUT**. The read-only dialog follows one head and site from PIR to
PRR, even when other sites are interleaved. **No test records logged** means
the file contains no detailed tests for that attempt, not that it passed.

- Select up to 10,000 rows and use `Ctrl+C`, `Ctrl+Insert` or **Copy rows**. A normal
  Excel paste keeps head/site pairs and part IDs as text, including leading
  zeros. Text editors receive tab-separated summaries. Both formats include
  headers and original record numbers.
- Double-click a row or choose **Show in file** to inspect its original
  fields. Press `Esc` instead to return without changing your selection.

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
