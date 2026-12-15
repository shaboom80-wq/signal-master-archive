# Stage 3B governance core v0.1

Standard library only. This is a local, noninteractive governance core, not an
interactive triage application, taxonomy engine, agent integration, or service.
No document operations are performed. Execution has not yet been authorized.

## Compatibility and explicit migration

`signal_registry_v01.py` and its tests remain unchanged. `signal_registry_v02.py`
uses the accepted module's manifest validation, IDs, provenance consistency,
legacy snapshots and idempotent insertion functions. Its CLI retains `--db`,
`--collector`, and `--inspector`. It accepts v1 and migrated v2 registries; new
registries still initialize at v1. Ingestion never upgrades automatically.

Explicit upgrade, when separately authorized for a chosen database:

```bash
python3 -B signal_governance_v01.py migrate --db /persistent/path/registry.sqlite
```

Migration requires an existing, branded Signal v1 database. It preserves the
application ID and all four Stage 3A table definitions and rows, adds two tables,
indexes and triggers, then sets `user_version=2` in the same `BEGIN IMMEDIATE`
transaction. It creates no governance items or decisions from existing labels.
Failure rolls back the upgrade; repeating a completed upgrade is harmless.
Unknown schema versions fail. The accepted v0.1 executable intentionally continues
to reject v2; use the new ingest entry point for upgraded databases.

Schema checks follow the existing trusted-local registry model; they are not
exhaustive validation against adversarial schema editing. New version checks
also require the governance immutability/creation triggers to be present.

## Two-table contract

`governance_items` contains a deterministic ID for an exact document/vocabulary
pair, foreign keys to both, creation time and actor attribution, and the creation
request ID/ordinal. The pair and creation reference are unique. A deferred foreign
key requires a corresponding creation event. An insert trigger checks that this
event belongs to the item, explicitly declares creation, and agrees with the
recorded creation actor and timestamp.

`governance_events` contains SQLite-controlled `sequence INTEGER PRIMARY KEY
AUTOINCREMENT`, a deterministic event ID, item FK, request ID, complete canonical
payload SHA-256, event count and ordinal, actor kind/name, state, reason, expected
previous human-event sequence, supporting assertion IDs as JSON, creation flag,
and timestamp. Request/ordinal and request/item are unique. Actor/state and
ordinal/count constraints reject invalid records. There is no mutable current-state
cache and no separate request table.

UPDATE/DELETE triggers protect both new tables and all four Stage 3A tables.
Existing Stage 3A ingestion uses INSERT and conflict-do-nothing, so its accepted
behavior remains supported. Corrections and reaffirmations append new events.
Tool connections enable recursive triggers so `INSERT OR REPLACE` also fires the
delete guards. External SQL clients must preserve these connection settings;
physical database owners can bypass protections through other settings or schema
changes. This is not an authentication boundary.

Existing vocabulary IDs and namespaces remain exact. Collector and Inspector
labels with the same spelling remain separate governed items. The core requires
an existing vocabulary term and creates no terms or four-facet assignments.
Confirming a legacy association does not transform its original assertion into
an authoritative taxonomy assignment or prove document integrity.

## Request interface

Library entry points in `signal_governance_v01.py`:

- `migrate(database)` explicitly upgrades an existing v1 database.
- `item_id(document_id, vocabulary_id)` computes the governed pair's identity.
- `submit_proposals(database, request)` accepts automated candidates only.
- `apply_human_decisions(database, request, human_authorized=True)` applies an
  explicitly operator-authorized decision batch; authorization defaults to false.
- `effective_state(database, item_id)` reads the latest human event, falling back
  to the latest automated candidate only when no human event exists.

Request JSON has exactly these fields:

```json
{
  "contract_version": 1,
  "request_id": "operator-chosen-stable-request-id",
  "actor": "operator-or-proposer-attribution",
  "operation": "proposal",
  "decisions": [
    {
      "item_id": "computed-document-vocabulary-pair-id",
      "document_id": "existing-internal-document-id",
      "vocabulary_id": "existing-exact-namespaced-vocabulary-id",
      "create_item": true,
      "state": "candidate",
      "reason": "Explicit supporting rationale",
      "expected_human_event_id": null,
      "evidence_assertion_ids": ["existing-assertion-id"]
    }
  ]
}
```

All fields are required; unknown fields, empty batches, duplicate items and
duplicate evidence IDs are rejected. `create_item=true` explicitly requests
creation; a different request cannot claim creation of an existing item.
Subsequent events use `create_item=false`. State is one of candidate, confirmed,
disputed, rejected; the last three are restricted to the human decision interface.
Human candidate events explicitly reopen an item. Actor text never grants authority.

Evidence may contain zero or more assertions from either producer or several
ingest runs, including conflicting labels. Every ID must exist and belong to the
governed internal document. A related sidecar has a different document ID, so its
assertions are not silently substituted as evidence for the body. Array references
are validated by Python under the write lock, without requiring SQLite JSON1.
Protected assertion rows cannot subsequently be deleted through normal SQL.

Each request is canonicalized with decisions sorted by item ID, evidence IDs
sorted, exact strings preserved, and explicit nulls. The locally computed hash
covers the version, request ID, actor, operation and every decision field.
Ordinals are zero-based in canonical order; timestamps are not part of the payload.

## Atomicity, retries, and ordering

Every batch uses foreign keys and one `BEGIN IMMEDIATE` transaction. Before any
write, all item creation/existence claims, document/vocabulary references, evidence
references and latest-human preconditions are checked. `expected_human_event_id`
is the latest human sequence or null when none exists. This applies to proposals
as well as decisions; a stale proposal fails safely rather than asking a mid-run
permission question. The operator/caller can prepare another explicit request
using current state. Later automated candidates never change a human effective state.

For an existing request ID, the core first checks the entire stored batch: exact
payload hash, event count, complete ordinals and corresponding event contents.
An identical retry returns the original event sequences without appending events
or rechecking now-stale preconditions. An altered/subset reuse fails. A partial or
inconsistent stored request is an integrity error, never silently resumed.
Use a new request ID for a deliberate reaffirmation; it appends audit history.
Replay returns the original operation result, not a claim that its state is still
current; query `effective_state` for current status.

SQLite allocates event sequences; timestamps do not decide order. Rollback or
interruption before commit leaves no partial request/items. After a successful
commit, a retry with the same full request is harmless, even if the caller lost
the response. This relies on SQLite transaction durability and intact storage;
there is no separate crash-recovery service or failed-request history table.

## Operator and automated boundaries

Minimal noninteractive commands (not a full review/export UI):

```bash
python3 -B signal_governance_v01.py propose --db REGISTRY.sqlite --request candidates.json
python3 -B signal_governance_v01.py decide --db REGISTRY.sqlite --request approved.json --human-approved
python3 -B signal_governance_v01.py status --db REGISTRY.sqlite --item ITEM_ID
```

Proposal requests must specify operation `proposal`. Decision requests specify
`decision` and require explicit operator acknowledgment. Batch files cannot grant
themselves a human role through an actor name or an extra field. No agent entry
point or automatic proposal-to-decision path is implemented; automated callers
must be given only the proposal interface.

The authorization argument/flag is an acknowledgment, **not authentication**.
The operator must control the decision interface, approved files and database
permissions outside this core. A process with the same unrestricted OS access
can invoke the operator interface or alter SQLite directly; actor identification
does not distinguish a human from such a process. Stronger access control is
outside this minimal local implementation. Exit code 0 means success, 1 a handled
validation/database failure, and 2 an argparse syntax failure. No interactive prompts.

## Source review and tests

`test_signal_governance_v01.py` supplies synthetic tests for migration preservation
and rollback, repeated migration, Stage 3A ingest compatibility, namespace
isolation, evidence references, authority constraints, creation audit, human
ordering, canonical whole-request retries/conflicts, stale decisions, partial
stored requests, atomic rollback, append-only protections and unknown versions.
It also subclasses the unchanged Stage 3A suite to exercise the new ingest path
on v1, and separately checks ingestion into migrated v2 with existing decisions.

When separately authorized:

```bash
python3 -B -m unittest -v test_signal_governance_v01
```

Implementation is source-only. No tests, migrations, governance requests, real
pilot databases, original manifests, or protected archives have been executed or
opened during implementation. Runtime behavior remains unverified.
