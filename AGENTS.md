# STDF Edit Tool

Keep this a lightweight, offline tool for ATE test engineers to browse, search,
count and safely edit STDF records.

Use clear, concise English in conversations and documentation. Keep STDF
record and field names exact.

## Work in small steps

- Pick one outcome and define how to check it before making a change.
- Make each step independently verifiable. Run the smallest relevant check
  and report the result and anything still unverified.

## STDF rules

- Use the STDF V4 specification for the base format and STDF V4-2007.1 for
  extensions such as scan records. Check the relevant vendor documentation
  for behavior specific to IG-XL or SmarTest.
- Open files read-only. Ask before enabling edits, show all proposed changes
  for confirmation and save only to a new file.
- Preserve unsupported records unchanged. If an edit would leave related
  records inconsistent, block it and explain why.
- When changing save behavior, reopen the output and verify the intended
  edits, unchanged records and untouched original.

## Private test data

Keep private STDF files and extracts local and outside the repository. Never
upload or commit them. Report only anonymous summaries, not file paths or
field values. Use synthetic data or existing repository samples for tests.
