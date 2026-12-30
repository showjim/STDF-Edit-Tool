# STDF Edit Tool roadmap: v0.6.0 to v1.0.0

At wafer sort (CP) and final test (FT), an engineer should be able to trace
an unexpected bin to a test attempt and its original records, or see exactly
what evidence is missing. See the [user guide](../README.md) for current
features.

## v0.6.0 - Inspect one test attempt (released)

In [V0.6.0](https://github.com/showjim/STDF-Edit-Tool/releases/tag/V0.6.0),
**[Show DUT](v0.6.0.md)** follows one PIR to its PRR by `HEAD_NUM` and
`SITE_NUM`, even when sites interleave. It preserves wafer boundaries,
file order and original record numbers when copying rows to Excel.

**Check:** Interleave two sites and repeat a `PART_ID` or wafer position.
The view and copied rows belong only to the selected attempt. Flag broken
or ambiguous sequences instead of guessing which records belong together.

## v0.7.0 - Prioritize failures

[Specification and implementation plan](v0.7.0.md)

Summarize attempts by head, site, `HARD_BIN` and `SOFT_BIN`. Use the PRR
for the outcome. In the first-failure Pareto, count each failed attempt with
a logged failure once, against the first failing test in file order. This
is evidence, not proof of root cause. Drill down to **Show DUT** or explicitly
export filtered rows to a local CSV with original record numbers.

Keep aborted, unknown and incomplete attempts separate. Distinguish missing
test records from tests logged without a failure. Flag conflicting evidence
without changing the PRR outcome.

The table, clipboard and CSV share Qt-independent row formatting. The view
and clipboard keep seven columns. CSV has separate **Head**, **Site** and
**Unit** columns so a scalar measurement can be used as a number without
parsing a displayed result string.

**Check:** In the [demo](../sample_stdf/demofile.stdf), 241 of 1,619 attempts
failed. Of those, 108 have a recorded test failure and 133 have no test
records. The breakdown must account for all 241. A filtered CSV must contain
exactly the rows matching the filter, in display order.

## v0.8.0 - Understand measurements

Show valid sample count, minimum, maximum, mean and standard deviation by
test, head and site for PTR and MPR, alongside effective units and limits.
Keep identifiable MPR pins or sweep points separate. A record verdict is
not an individual result verdict.

**Check:** Verify known PTR statistics and two MPR series with values
`1, 3` and `9, 11`. Their means must be 2 and 10, not a pooled 6. Show
excluded readings and explain invalid values or ambiguous mappings.

## v0.9.0 - Compare two runs

Compare observed test inventories, units, limits and site/bin distributions
without pairing individual DUTs. Show unmatched and ambiguous tests
separately. An unobserved test does not prove a program change.

**Check:** Compare two synthetic runs with a changed limit, a test seen in
only one run, a bin shift and an ambiguous match. Report the differences
with links to the source records and leave the ambiguity unresolved.

## v1.0.0 - Prove release readiness

Stabilize the four workflows rather than introduce a new one. Release when:

- Known-answer CP and FT cases pass the milestone checks, including the
  path from a bin to an attempt with no logged test details.
- Reopening a saved copy confirms the reviewed edits, unchanged records
  (including unsupported types) and an untouched original.
- The portable app runs offline on a clean Windows PC without Python.
- On the [reference performance checks](viewer-design.md#performance-checks),
  plain files of 1 GiB and over 2 GiB show usable rows within 2 seconds
  and peak working set stays below 512 MiB during indexing and browsing.
  Measure analysis separately and verify that it can be cancelled.

## Show DUT follow-ups (not scheduled)

- Consider a non-blocking window for comparing a DUT with the main field
  panel. Specify how to handle file changes, pending edits and stale results
  before changing the current modal behavior.
- Let Enter activate a focused button without making Enter in the table
  copy, jump or close the dialog.
- Preserve negative measurements with less common units such as `dB(A)`
  in plain text without weakening protection for formula-like text.

## Rules across releases

- Count attempts, not unique physical DUTs. Never silently merge retests.
  For incomplete scans or unverified recovery, allow inspection and marked
  partial counts only. A complete file with missing test details remains
  usable; show the gap where it affects the result.
- Reuse the index and decoder. Keep analysis in Qt-independent Python so
  views, exports and comparisons share the same rules. Run expensive work
  on demand off the UI thread without retaining every measurement in memory.
- Keep the existing read-only default and reviewed, text-only edits to new
  copies. Defer automatic retest analysis, wafer maps, scan diagnosis,
  formatted reports, advanced charts and a standalone conformance checker.

**Spec-driven development:** When a milestone starts, write its short spec
with the engineering scenario, scope, exclusions and acceptance examples.
Resolve UI and implementation details then. Record the check results and
remaining gaps before moving to the next milestone.
