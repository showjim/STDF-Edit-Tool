# STDF viewer design and feature plan

An ATE engineer should be able to open a file, find a test and inspect its
surrounding records without changing the file. The viewer currently counts
records by type. See the [v0.6.0 to v1.0.0 roadmap](roadmap.md) for planned
workflows and release checks.

## Window

```text
Open   [ Search records ... ]   Filters   Show DUT   Show in file   Go to #
----------------------------------------------------------------------
Type   Count  | #   Type  Head/Site  Test  Name  Result  P/F | Fields
All   59,890  | 12  PTR   ...        ...   ...   ...     ... | Offset: 279
PTR   54,123  | ...                                          | Name Type Value
----------------------------------------------------------------------
Records scanned                  Progress                    Cancel
```

Select a type on the left to filter the middle table. Select one record
to see its fields on the right. Record numbers start at 1 and stay the
same when filtered. Byte offsets start at 0. **Show in file** keeps the
current match positions and search progress. **Back to results** reuses
them. Only a new search, clearing the filters or changing files resets them.
Text searches match values by default; field names are opt-in.

**Show DUT** opens a separate read-only table. The worker locates one
attempt in the original index and retains its record numbers, not all
measurements. The dialog requests pages and copies selected rows through
the same summary decoder. Closing it cancels outstanding requests without
discarding the main search or pending edits.

## How it works

- **Ready:** The [Python index](../stdf_edit_tool/index.py) checks the first
  File Attributes Record (FAR) for STDF V4 and byte order. It scans headers
  in batches and fingerprints the uncompressed stream without keeping the
  bodies in memory. Each index entry holds a 64-bit offset,
  length, type and subtype. Above 8 MiB the index moves to a temporary file
  that closes with the index. It stores no measurement values.
- **Incomplete files:** A truncated header or body stops the scan at that
  record. Earlier records remain visible with partial counts. If gzip fails
  after a readable FAR, the viewer offers only the complete records recovered
  before the break. A persistent warning marks them unverified. Even a full
  MRR cannot enable editing after a failed gzip integrity check.
- **Ready:** A worker owns the index and sends batches to a Qt 6 table
  using PySide6 Essentials. The table requests summaries for visible rows.
  The [field decoder](../stdf_edit_tool/fields.py) leaves stored fields intact.
  PTR and MPR summaries use the first record's unit for the same record type
  and test number when omitted. An explicit override affects only its record.
  The detail panel identifies the source record separately from `UNITS`.
  MPR rows preview multiple results. FTR rows show result text or a valid
  failing-pin count, with pass/fail in its own column.

## Small steps and checks

| Status | Feature | Independent check |
| --- | --- | --- |
| Ready | Index uncompressed `.std` and `.stdf` files | Run the [index tests](../tests/test_stdf_index.py) or the [Python example](#read-only-record-index). The demo has 59,890 records and 54,123 PTRs. Its first PTR is record 12 at byte 279. |
| Ready | Read-only record table and type counts | Browse during indexing. Select PTR, jump to record 12 and verify its offset. Cancel a scan and check that counts are marked partial. |
| Ready | Local pip installation | Build the source archive and wheel, check neither contains STDF samples, install the wheel and run `stdf-edit-tool` from outside the project. No public release yet. |
| Ready | Inspect fields on demand | Demo record 12 has TEST_NUM 1000, head 1, site 0. Check missing versus zero, packed nibbles and scan array widths in [field tests](../tests/test_fields.py). |
| Ready | Search and filter | On the demo, PTR plus **Failures only** returns 108 records. **Show in file** on the first match shows record 463. Check interleaved sites and **Back to results** in the [viewer tests](../tests/test_viewer.py). |
| Ready | [Show DUT and copy rows](v0.6.0.md) | On the demo, **Show DUT** at record 463 shows PIR 410, 51 test records and PRR 464. At PRR 409 it shows **No test records logged**. |
| Ready | Gzip input | Compare record counts, offsets and payloads with the plain file. Check that cancelling decompression, a bad archive and closing the file release temporary data. |
| Ready | Text edits and copy verification in Python | [Edit tests](../tests/test_edits.py) also reject a writer that ignores edits and a source changed without changing its size or modification time. |
| Ready | Confirm, undo and save in the window | Decline editing, then enable it. Stage a deletion, undo it, edit a DTR and cancel the review. Confirm no file exists until the reviewed change is saved. |
| Built locally | Portable Windows app | With Python removed from PATH, the packaged executable opened all 59,890 demo records on Windows 11. The [Show DUT and Excel paste checks](v0.6.0.md#local-verification) also passed. A clean PC test without Python installed is still needed before distribution. |

## Editing scope

The [edit backend](../stdf_edit_tool/edits.py) allows `MIR.USER_TXT`,
`MRR` and `WRR` descriptions (`USR_DESC`, `EXC_DESC`), `PRR.PART_TXT`
and `DTR.TEXT_DAT`. Only DTR records can be added or deleted. Text is
limited to 255 printable ASCII bytes per field. No audit record is added.
Test results, limits, identifiers, bins and pass/fail flags stay protected.

The GUI and backend use the same record sequence checks. The worker keeps
the reviewed edits and rejects a different plan at save time. It stages
the file in a private local directory on the destination volume, reindexes
it independently, checks record counts, insertions, deletions and edited
fields, and compares all unchanged byte ranges. It also rereads the original
and compares its content fingerprint with the one from indexing.

Small indexes and search results stay in memory. When disk space is needed,
the viewer checks the local temp directory and falls back to the Windows
local app data temp directory. It rejects network paths and known sync
folders. Use a non-synced local temp directory for private work.

## Performance checks

On a local SSD, test an uncompressed 1 GiB file and one larger than 2 GiB.
Measure from opening the file until the first rows are usable (target:
at most 2 seconds) and peak app memory while indexing and browsing (target:
under 512 MiB). These are not file size limits.

Local Windows measurements with dense synthetic files (80 bytes per PTR):

| Input | Records | First PTR and fields | Full scan, editing enabled | Peak working set |
| --- | ---: | ---: | ---: | ---: |
| 1 GiB | 13,421,572 | 0.30 s | 29.89 s | 93.6 MiB |
| 2.25 GiB | 30,198,532 | 0.29 s | 97.69 s | 95.0 MiB |

These are single runs, not guarantees for production files. The first
measurement includes painting the table. The full scan includes computing
the source fingerprint. Neither measures gzip decompression or text search.

## Read-only record index

Use `python -m pip install -e .` for development. Run the app with
`python -m stdf_edit_tool` and the tests with `python -m unittest discover -s tests`.

```python
from pathlib import Path
from stdf_edit_tool.index import open_index

with open_index(Path("sample_stdf", "demofile.stdf")) as index:
    index.scan(12)
    print(index.record(12))  # First PTR, byte offset 279.
    index.scan()
    print(len(index), index.counts["PTR"])  # 59890 54123
```

Unknown types are counted as `type/subtype` and shown as raw bytes.
Catch `StdfFormatError` inside the `with` block to inspect a partial scan.
Counts are partial until `index.complete` is true. Offsets refer to
uncompressed bytes, even for gzip input.

## Local builds

The [package configuration](../pyproject.toml) defines the runtime
dependency and the `stdf-edit-tool` command. The Windows bundler is optional.
From the project root in a Windows virtual environment:

```powershell
python -m pip install -e ".[portable]" build
python -m build
$icon = (Resolve-Path .\stdf_edit_tool\icon.ico).Path
python -m PyInstaller --onedir --windowed --noupx --name STDF-Edit-Tool `
  --icon $icon --add-data "$icon;stdf_edit_tool" `
  --copy-metadata PySide6-Essentials --copy-metadata shiboken6 `
  --specpath build .\stdf_edit_tool\__main__.py
```

The wheel and source archive go into `dist`. Zip the whole
`dist\STDF-Edit-Tool` directory for a portable Windows test. Check archive
contents for test data and local files before sharing. These commands do
not publish anything.

## GitHub Actions

- **[Pull request tests](../.github/workflows/test.yml)** run only on PRs.
  `requires-python = ">=3.11"` sets the minimum. With 3.15 as the latest
  stable Python, the Windows jobs test **3.11, 3.12, 3.13, 3.14 and 3.15**.
  Each job installs the package and runs the Qt and backend tests.
  New stable versions are included automatically if the package allows them.
- **[Windows release](../.github/workflows/release.yml)** runs separately
  on uppercase version tags such as `V1.2.3`. Git tags do not identify a
  branch, so the workflow checks that the tagged commit is in `master`'s
  history. Otherwise it skips the build and publication. The build uses
  Python 3.14 x64 and attaches `STDF-Edit-Tool-V1.2.3-win64.zip` to the
  matching GitHub release, creating it if needed. Reruns replace the same
  ZIP. No tests run on tag pushes, and neither workflow uploads to PyPI.
