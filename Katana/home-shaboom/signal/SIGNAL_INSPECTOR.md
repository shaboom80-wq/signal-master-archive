# The Inspector v0.1

Standalone Python 3.9+ tool using the standard library. Keep
`signal_inspector_v01.py`; no Collector import, model, service, installation,
database, or active conversation is required.

```bash
python3 -B signal_inspector_v01.py /path/to/Mode2_Staging/BATCH \
  --report /path/to/reports/new-inspection.json
```

The batch must contain Collector v0.1 `manifest.json` with `report_version: 2`,
`mode: collect`, and a `files/` tree. `--report` is mandatory; its parent must
exist and the file must not exist. Reports must be outside the selected batch
and the original Inbox/Backup Bin roots declared in the Collector manifest.
The only output is this one JSON file. No directories, copies, archives, or
modified staging manifests are produced. No downstream verifier is launched.

## Processing order and integrity

The Inspector reads the manifest to obtain paths and expected hashes, without
using its categories, classification evidence, or embedded rules as assessment
inputs. It derives staged paths from `files/` plus canonical relative paths;
it never opens absolute Inbox, backup, provenance, or destination paths stored
in the manifest. This also permits a batch to be relocated.

It independently streams SHA-256 hashes of every expected copy and compares
them with the original and available staging hash/size claims. Missing files,
mismatches, permissions failures, symlinks, special files, and changes during
reading are explicit errors. Files marked `not_selected` by the Collector are
not expected; all other staging records are accounted for. Unexpected files
inside `files/` are flagged and not content-examined. Extra top-level batch
entries are reported without entering or examining them. Paths that escape `files/`
and symlinks are rejected. The Collector manifest is hashed at the start and
again before comparison; changes withhold category comparisons.

Only files that pass integrity checks receive content examination. Independent
hash agreement means consistency with this manifest, not proof of authorship
or that both the manifest and file were never altered together. The original
Collector copy status is also checked; disagreement is flagged even if the
Inspector independently verifies the bytes. Failures never become successful
classifications. Use a stable, trusted batch: this is not protection against
hostile concurrent filesystem replacement.

## Supported examination

- UTF-8 (optionally BOM-prefixed) text: `.txt`, `.md`, `.markdown`, `.rst`, `.log`,
  `.py`, `.sh`, `.bash`, `.js`, `.css`, `.html`. Full text is decoded, counted and
  assessed; source code is never executed. HTML is examined as raw text, not
  rendered or interpreted as a DOM.
- JSON: strict parsing, rejecting nonfinite values including numeric overflow;
  records root type and top-level keys. Classification uses parsed string values.
- JSONL: parses every nonblank line and records the number of values.
- CSV/TSV: standard-library parsing with strict quoting and consistent nonblank
  row widths; records dimensions and assesses decoded cell text. It does not
  validate a domain schema or execute formulas.
- `.source.json`: additionally requires nonempty string `document_id`, `title`,
  and `source_url`. Preserves the entire parsed metadata. Matched source documents
  reference the independently checked sidecar; original title whitespace and IDs
  are retained. Provenance records receive OTHER as structural metadata, rather
  than being classified as the document body. Remote authenticity is not checked.

Other formats, non-UTF-8 text, NUL-containing data, and recognized unsupported
binary headers produce `analysis_deferred`. PDF/image/audio content is not
extracted or understood. Suffixes route examination; they do not establish that
a purported PDF, image, or audio file is valid. Small signature checks only flag
known headers for deferral, including PDFs disguised with a text suffix.
Malformed supported structured files produce explicit content errors while
retaining separate successful integrity results.

Default full-content limit is 2 MiB (`--max-text-bytes N`); larger files are fully
hashed but content analysis is deferred. Manifest limit is 32 MiB
(`--max-manifest-bytes N`); oversized or malformed manifests fail setup.

## Independent classification and relationships

Classification is `paragraph-domain-v1`, with its vocabulary and parameters
recorded in the inspection report. It does not read Collector rules or labels.
Two distinct domain terms in a paragraph provide one support point; a matching
first nonempty line adds two heading points when paragraph support exists.
A unique winner must have at least 1.5 times the next score. Otherwise results
are NEEDS_REVIEW for mixed support, or OTHER when no positive support exists.
Two or more command-shaped lines making up at least 60% of nonempty lines, or
two distinct prompt-section headings, identify Commands & Prompts. These are
heuristics with limited/moderate confidence, not semantic correctness guarantees.
Examples, matched terms, scores, heading terms, and uncertainty are retained.
No summaries or automatic source edits are produced.

Relationships are independent of Collector observations:

- Exact duplicates group independently checked SHA-256 hashes.
- Possible overlap requires two shared normalized lines of at least six words,
  covering at least 30% of the shorter document's eligible lines. Case and
  punctuation are normalized. Exact duplicate pairs are excluded. This is literal
  overlap, not semantic similarity; paraphrases and reflowed lines can be missed.
- Shared explicit URLs are direct textual evidence with only tentative topical
  significance. Matching provenance stems and repeated declared document IDs
  are reported without merging files or claiming duplicate contents.

Only after these assessments does a separate pass access Collector categories.
It preserves the original Collector category, reason and evidence, then records
agreement, disagreement, insufficient evidence, deferred analysis, or integrity
failure. Agreement never marks either classification correct. A changed Collector
manifest causes comparisons to be withheld. Disagreements and unresolved results
require human review, but do not by themselves mean the program failed.

## Manifest, exits and limitations

The versioned JSON contains batch/manifest identity and hash, original source
references, existing staged paths, expected/actual hashes, content results,
independent classifications, original Collector conclusions, comparisons,
provenance, duplicates, overlaps, relationships, deferred operations, errors and
human-review reasons. Integrity status and classification confidence are separate.
`correctness_verified` remains false for every classification. No manifest is
overwritten; output is flushed and fsynced before success is printed.

Exit **0**: report written without operational errors (review/deferred results
may remain). Exit **1**: report written with integrity/content/other errors.
Exit **2**: invalid arguments, manifest/setup failure, or report-writing failure.
An interrupted run or disk failure can leave a partial report, which must not be
treated as complete. This is not an atomic snapshot of a concurrently edited tree.
All-pairs relationships take quadratic time; retained text is bounded per file,
not across the entire batch. Unreadable directories can prevent enumerating all
unexpected files; those traversal failures are recorded.

Focused synthetic regression checks are supplied in `test_signal_inspector_v01.py`.
They have **not been executed**. When execution is separately authorized:

```bash
python3 -B -m unittest -v test_signal_inspector_v01
```

Implementation and review did not run the Inspector, regression tests, or pilot
processing, and did not create any inspection reports or additional source copies.
