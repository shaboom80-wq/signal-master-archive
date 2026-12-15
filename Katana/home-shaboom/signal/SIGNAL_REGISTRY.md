# Signal Registry & Ingest Adapter v0.1

Standalone Python 3.9+ and its standard-library SQLite module (SQLite 3.24+).
Reads two JSON manifests; writes only the explicitly selected SQLite registry.
Does not import, modify, or run the Collector or Inspector. No staged-document
reads, document copies, taxonomy inference, full-text search, or governance UI.

```bash
python3 -B signal_registry_v01.py \
  --db /persistent/location/signal-registry.sqlite \
  --collector /path/to/collector-batch/manifest.json \
  --inspector /path/to/inspection.json
```

All three options are required. The database parent directory must already exist.
Choose a durable location; `/tmp` pilot paths are historical locators, not storage
guarantees. Database placement in either manifest path, Inbox, staging, or Backup
Bin is rejected. The adapter creates no directories. Success prints a JSON run ID,
document counts, and `already_ingested`; failures print an error and return 1.
Argument syntax errors use argparse's exit code 2.

## Import contract

Accepted inputs are Collector **v0.1 / report_version 2 / collect** and Inspector
**v0.1 / report_version 1**. Unsupported versions, malformed JSON, duplicate JSON
keys, nonfinite numeric values, and manifests exceeding 32 MiB are rejected.

The following checks occur before database access:

- Batch names must agree. The staging batch path must agree between manifests,
  end with that batch name, and agree with the Inspector's manifest reference.
- The Inspector's `collector_manifest_sha256` must equal SHA-256 of the supplied
  Collector manifest's **exact bytes**, and `collector_manifest_unchanged` must
  be true. There is no reliance on the input manifest file's current location.
- Relative paths must be unique and canonical. Collector `collected_paths` must
  match its selected records, and Inspector records must match that exact set.
  Explicit `not_selected` records are retained in the complete Collector snapshot
  and checked against Inspector omissions, rather than silently discarded.
- Original and staged path claims, filenames, and relative paths must agree.
  The Inspector's preserved Collector finding must match the supplied Collector.
- Each selected record must have Collector staging status `verified` and
  Inspector integrity status `verified`. Original, copy, expected, and actual
  SHA-256 claims must agree; recorded byte sizes must agree. A single failed or
  unverified integrity record rejects the whole import. Unexpected Inspector
  file records also reject the import.
- Provenance references must point to selected matching-stem `.source.json`
  records. Examined provenance metadata and its hash must agree with the sidecar's
  Inspector findings. External IDs, titles, and URLs must be nonempty strings.
  Unavailable/malformed provenance may remain an explicit unavailable relationship;
  it does not become a successful identity examination.

This is **validation of recorded evidence**, not another integrity scanner. The
adapter does not reopen the staged files or verify remote provenance authenticity.
It cannot detect coordinated falsification of both manifests. Content deferral,
uncertainty, disagreement, and content parsing errors do not alone reject an
otherwise integrity-consistent batch; they are preserved as producer findings.

## Schema version 1

SQLite `application_id = 0x53475231` (`SGR1`) and `user_version = 1` identify this
registry. An empty, unversioned database may be initialized. Foreign/unversioned
nonempty databases, unsupported versions, or missing/unexpected application table
names are rejected. There are no migrations or general-purpose schema repairs.
Version/table checks assume the schema has not been manually altered while retaining
its version and application ID; they are not an exhaustive schema authentication.

| Table | Stored data and constraints |
|---|---|
| `documents` | Internal ID primary key; batch ID and relative path with a unique pair; source/provenance kind; recorded content SHA-256; optional declared external document ID; optional foreign key to a distinct provenance document; provenance examination status. Hashes are not unique. |
| `vocabulary` | Primary key; exact label and namespace with a unique pair. Import creates only `legacy/collector` and `legacy/inspector` labels. |
| `tag_assertions` | Primary key; foreign keys to document, vocabulary and ingest run; producer; status constrained to `legacy_unreviewed`; full producer file record as JSON. Unique per run/document/producer. |
| `ingest_runs` | Primary key; batch ID; unique pair of manifest SHA-256 hashes; historical input paths; complete original Collector and Inspector bytes as BLOBs; ingestion timestamp. |

All IDs and required columns are non-null. Foreign keys are enabled before each
write transaction. A document's sidecar foreign key is deferred until commit so
source/sidecar insertion order is irrelevant. Primary keys and unique constraints
create SQLite indexes; no content-search indexes are added.

Internal document IDs are deterministic UUIDv5 values over a domain-prefixed,
unambiguous JSON tuple of **Collector batch name plus relative path**. Different
paths with identical bytes remain different documents. A later collection batch
also has different file identities. External provenance `document_id` values are
stored separately, retain their original strings, and are not assumed unique.

Each source document's `provenance_sidecar_id` explicitly links to a separate
provenance file record. Several source records can reference the same sidecar.
The source and sidecar may carry the same external ID while retaining different
internal IDs. The reverse relationship is available by joining `documents`.

Collector and Inspector categories, evidence, uncertainty, comparison outcomes,
errors, paths and other fields remain in **separate producer assertion records**.
The complete manifests also preserve run-level errors and relationship findings.
These are immutable legacy snapshots, not authoritative taxonomy assignments.
No agreement, `verified` integrity status, or producer claim promotes a category
into an approved fact. The new four-facet names/terms were not supplied: this
adapter neither defines them nor maps legacy labels into them.

## Transactions and repeated imports

A run ID derives from the pair of exact manifest hashes. Importing those bytes
again, even from different input paths, returns the existing run without inserting
documents, assertions, vocabulary, or another run record. Reformatting a manifest
changes its hash and constitutes a new snapshot; the Inspector-to-Collector hash
binding must still be valid.

A new Inspector report for the same batch may add a new run and findings while
reusing unchanged document rows. v0.1 treats a document row's recorded content,
external ID and provenance relationship/status as immutable. Conflicting values
for the same batch/path reject the transaction rather than overwriting history.
Provenance corrections that change those values are not reconciled automatically.

One `BEGIN IMMEDIATE` transaction covers schema initialization, the run record,
documents, vocabulary and assertions. Every error rolls back all changes from
that import, including schema creation when initializing. No `executescript` or
partial-batch commit is used. Connections close on success and failure. A failed
attempt may leave a newly created empty database file, but no committed partial
batch or durable failed-run record. Existing results remain unchanged on failure.

The registry retains manifest bytes and findings after temporary inputs disappear.
It does **not** preserve the actual source/staged documents; durable file retention
remains the operator's responsibility. Historical file paths may later be stale.

## Regression inventory and implementation status

`test_signal_registry_v01.py` supplies synthetic, isolated tests for:

- Initial 20-record ingestion and schema/FK metadata.
- Idempotence, including relocated manifest files.
- Distinct stable identities for files with identical bytes.
- Separate producer findings, uncertainty and legacy-only vocabulary.
- Sidecar relationships and distinct internal/external IDs.
- Missing/duplicate/unsafe/inconsistent records and provenance references.
- Manifest hash, batch/stability, size and failed-integrity rejection.
- Rollback after a forced insertion failure inside a transaction.
- New Inspector snapshot history and conflicting document rollback.
- Malformed JSON and unsupported input/database versions.
- Deferred analysis remaining legacy without an integrity rejection.

Fixtures create only synthetic manifests and temporary SQLite databases when
tests are explicitly run; they do not invoke either existing tool or use pilots.
When separately authorized:

```bash
python3 -B -m unittest -v test_signal_registry_v01
```

Implementation received static source review only. Tests and real ingestion
have not been run; no registry database was created during implementation.
