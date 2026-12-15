# Shane's Clerical Chaos Collector v0.1

Standalone Python 3.9+ tool; standard library only. No service, model, database,
installation, or running chat is required. Keep `chaos_collector.py` and the
editable `chaos_collector_rules.json` together, or provide `--rules PATH`.

## Interface

```bash
python3 chaos_collector.py inspect /path/to/input --report /path/outside/input/inspection.json
python3 chaos_collector.py collect /path/to/Inbox --backup /path/to/Backup_Bin --staging /path/to/Mode2_Staging --report /path/to/reports/collection.json
```

`--report` is mandatory, must be outside the input tree, must not already exist,
and its parent directory must exist. `collect` requires both `--backup` and
`--staging`. Inbox, staging, and Backup Bin roots must be mutually disjoint:
none may equal or contain another, including through resolved symlinks. Selecting
their common parent as the Inbox is rejected before creating outputs. Report
files must be outside the Inbox and cannot be an output root or its ancestor.

`inspect` may also receive `--backup` and `--staging` to validate these boundaries,
but creates neither directory. Pass the configured output roots when inspecting
to catch an accidentally selected common parent. No forbidden folder names or
output-discovery scan is used. A deliberately selected archive may be inspected
if the current report and configured destinations do not overlap it. Previously
generated files copied into an Inbox by an operator are ordinary inputs; the
Collector does not infer their origin.

Each collection creates a batch named `YYYY-MM-DD_HHMMSS_<UUID>` in both roots.
The timestamp uses the operator's local time; the full random UUID distinguishes
runs in the same second. The report also records timestamps with timezone offsets.
Batch directories and files are created exclusively. Existing archives, staging
files, and reports are never overwritten. Typical layout:

```text
Backup_Bin/2026-11-02_081500_<UUID>/<source-relative paths>
Mode2_Staging/2026-11-02_081500_<UUID>/files/<source-relative paths>
Mode2_Staging/2026-11-02_081500_<UUID>/manifest.json
```

The staging `files/` directory prevents an Inbox file named `manifest.json` from
colliding with the handoff manifest. Staging and backup copies are independently
read from the Inbox; neither set uses the other as its source. No hard links are
used between the two sets. Mode 2 is not implemented.

Collect defaults to all inventoried, hashable regular files, **including binaries,
prompts, responses, and metadata**. To select particular files, repeat `--select`
with exact relative paths using `/` separators. Selection controls both copy sets;
inventory and analysis always cover the selected Inbox. Associated provenance
sidecars are automatically included with selected documents:

```bash
python3 chaos_collector.py collect /path/to/input \
  --backup /path/to/Backup_Bin --staging /path/to/Mode2_Staging \
  --report /path/outside/input/selected.json --select pilot-01/katana_bash.txt
```

Nothing is executed from input files. No originals are opened for writing,
moved, renamed, or deleted. Symbolic links and special files are reported and
skipped. Directory traversal failures are reported. Reading may update filesystem
access timestamps; preservation means original bytes, names, and locations.
Use a trusted, stable source tree; this is not a sandbox for hostile concurrent
filesystem changes.

## Identification and rules

All readable regular files receive streamed SHA-256 hashes. Text analysis supports
the editable suffix list in the rules file, UTF-8 only. Other formats (including
PDF, office documents, images, and audio) are inventoried, hashed, marked
NEEDS_REVIEW with `analysis_status: deferred_to_verifier`, and copied to both
destinations when selected. Unsupported content alone is not a processing error.
Non-UTF-8 text, NUL-containing content, and text above the configured analysis
limit are likewise deferred without a content-analysis error. Actual read,
permission, malformed companion metadata, and copy failures remain errors.
There is no OCR or binary
content extraction. `content_type: text/utf-8` describes the supported analysis
type, not a validated MIME format. Sizes are bytes.

Default text analysis limit: 2 MiB per file (`--max-text-bytes N`). Larger files
are fully hashed and eligible for backup, but explicitly excluded from text
classification and similarity. Text is never silently truncated. Matching
`<stem>.source.json` companions are recognized for any source extension (for
example, `scan.pdf` and `scan.source.json`), except sidecars themselves. They are
read as JSON objects before copying, including for deferred documents. Successfully
parsed metadata and its hash are retained in the report. JSON parsing rejects
nonfinite values at every nesting level, including numeric overflow (`1e999`),
before metadata is stored in report records. Malformed metadata is explicitly
marked `metadata_status: invalid`, produces an error, and is not represented as
successfully parsed. Its original bytes can still be preserved in both copy sets;
they are not silently corrected or discarded. Standalone structured files are
analyzed as text, not validated against their format schemas.

Rules inspect complete supported text and descriptive companion metadata
(`title`, `description`, `tags`), never filenames or pilot IDs. Each distinct
matching regex contributes one point to its category. A unique highest score
wins; a tie becomes NEEDS_REVIEW; no match becomes OTHER. Unsupported/unreadable
content or invalid companions become NEEDS_REVIEW. Cross-topic documents may
still have a unique highest score: evidence is a rule result, not a claim of
semantic certainty. Each match and rule is recorded. No tags are generated.
The exact rules and their SHA-256 are embedded in every report for repeatability.
Treat editable regular expressions as trusted operator configuration.

## Duplicates and overlap

Exact duplicates share a SHA-256 hash; no deletion or merging occurs. Possible
overlap uses sets of three consecutive Unicode-casefolded `\w+` tokens. Jaccard
score = shared unique trigrams / all unique trigrams across both documents.
Defaults require score >= 0.5 and at least five shared trigrams, configurable with
`--similarity-threshold` and `--min-shared-trigrams`. Exact duplicate pairs are
excluded from the overlap list. Shared examples and counts explain every hit.
This detects lexical similarity, not semantic relationships. Short documents,
paraphrases, and a short passage inside a long document may not match. All eligible
pairs are compared, so this simple v0.1 approach takes quadratic comparison time.

## Backup verification and reports

Copies are checked against inventory fingerprints, a hash computed while copying,
and a fresh read-back hash. Ordinary source changes cause explicit failures.
Failed/partial copies are retained and marked failed; never treat them as verified.
An analysis deferral or metadata interpretation failure does not prevent a
byte-verified copy of readable original data.
Original file permissions and timestamps are not promised for copies.

The JSON report includes every encountered file, paths, suffixes, sizes, hashes,
source fingerprints, preserved companion metadata, classification evidence,
duplicate groups, overlap candidates, structured errors, backup destinations and
verification statuses, run parameters and summaries. Report format version 2 adds
per-file staging results, analysis/metadata statuses, explicit
`classification_verification: not_independently_verified`, selected paths after
sidecar expansion, and staging-manifest status. The handoff manifest includes
the original Collector categories and evidence, source identities and hashes,
both sets of copy results, rules, and errors. Backup hash verification is not
independent classification verification. Only copies with `status: verified`
passed byte verification; failed or missing copies must not be treated as usable.

Both the staging manifest and operator-designated report are flushed and fsynced.
Staging and backup are attempted independently so failure of one does not suppress
the other. Manifest-write failure is recorded in the operator report when that
report can still be written. No verifier is implemented. Inventory is not an atomic filesystem
snapshot. An interrupted process or storage failure can leave an incomplete
report or unreported partial collection; do not treat such a run as successful.

Exit codes: **0** completed without errors; **1** report written with per-file or
operation errors; **2** setup/report-writing failure or invalid command arguments.
`-h` / `--help` lists all options. Inspect mode writes only the explicitly requested
report and makes no source copies. No existing Signal scripts or databases are
used or changed.

## Regression checks

`test_chaos_collector.py` contains standard-library checks for original byte and
metadata preservation, content-based rules, exact duplicates versus lexical
similarity, collision-free repeated collections, refusal to overwrite reports,
selection, unsafe output locations, unsupported/unreadable content, symlink
skipping, rule ties, source-change detection, nested nonfinite metadata,
timestamped independent copy batches, sidecar selection, input/output boundaries,
deliberate archive inspection, and deferred binary content. Fixtures live in temporary
directories. Run explicitly when authorized:

```bash
python3 -B -m unittest -v test_chaos_collector
```

These checks have been supplied but have not been executed during implementation.
