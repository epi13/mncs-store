# Store consumer contracts

`mncs-store` is a reusable persistence substrate, not a domain database. A
consumer should declare the smallest contracts it uses and keep its domain
meaning in its own repository.

## Contract inventory

| Contract | Current representation | Consumer capability | Store does not decide |
|---|---|---|---|
| `persistent-object/1` | supported `mncs_store.EmbeddedStore` over the current content tree, descriptor, binding, generation, publication, recovery, typed-record, and commit-feed paths | immutable typed object, current generation, integrity-bound reopen, typed compare-and-transition outcomes | application lifecycle or business meaning |
| `scalable-content/1` | bounded 64 KiB chunks, 31-way structural nodes, one manifest/root, and streaming `mncs.std.sha256.v1` state | payloads larger than one MNCS value, deterministic root identity, corruption/missing/reorder/truncation rejection | application serialization semantics |
| `durable-publication/1` | retained Store session plus local lock, immutable staging, fsync, atomic head publication, and evidence-based recovery | old-or-new process-crash outcome and stale-generation rejection | retry policy and domain workflow |
| `typed-relations/2` | current generic relation vocabulary: type identity, endpoints, generation, provenance, ordinal, optional typed metadata identities | generic structure | what the relation type means |
| `provenance/1` | `store.provenance.v1` | source, producer, transformation, generation, evidence and ancestry identities | evidence sufficiency or authority |
| `commit-feed/1` | `store.commit_feed.v1` | deterministic Store-to-Index generation/count/root feed | query ranking or domain projections |
| `semantic-state/1` | `store.semantic_state.v1` | producer-supplied identity-bound codes and set identities | Commons lifecycle/severity ontology |
| `projection-state/1` | `store.projection.v1` | durable per-projection canonical/observed generations, verification and status codes | reconciliation policy (mncs-automation) |
| `publication-receipt/1` | `store.receipt.v1` | durable artifact/target/external publication facts with identity dedup | publication policy and target registry |
| `adaptive-representations/1` | `store.envelope/representation/intent/block/plan/codec/canonical.v1` plus v3 manifests and sidecars | inspectable envelopes, multi-representation selection under generic intents, verified selective reads, validated plans | relevance, ranking, retention, or task-satisfaction judgments |

`persistent-object/1` is now an executable family contract through the
supported embedded adapter. The former aggregate `persistent-state/1` is no
longer advertised. Ingest remains an optional import/migration dependency;
native producers may bind directly to Store.

## Consumer bindings

Forge is the first shipped binding. The remaining rows are pressure targets,
not claims that their persistence migrations have shipped:

| Consumer | Smallest expected Store contracts | Domain authority retained by consumer |
|---|---|---|
| Forge | `persistent-object/1`, `scalable-content/1`, `durable-publication/1`, `provenance/1` | candidate lifecycle, assurance, repair, evidence interpretation |
| Fabric | `persistent-object/1`, `typed-relations/2`, `provenance/1`, `commit-feed/1` | placement, scheduling, worker admission, trust, reconciliation |
| RAVEL | `persistent-object/1`, `typed-relations/2`, `provenance/1` | verification planning, candidate/experience semantics, retention policy |
| Doctor | `persistent-object/1`, `provenance/1` | inventory meaning and invalidation policy; cold-cache rebuild |
| Test / Debug / Actions | `persistent-object/1`, `typed-relations/2`, `provenance/1` | test, diagnosis, workflow and external protocol semantics |
| Index | `commit-feed/1`, relation/object fields | disposable discovery and query acceleration |
| Service | bounded projections of object/generation/relation/feed state | serving, cancellation and transport lifecycle |

Consumers must not declare a contract merely because a future mapping appears
convenient. The manifest update belongs with the consumer's differential
implementation and proof. A JSON receipt or artifact may remain at an external
boundary while its internal canonical evidence is a Store object.

## Version discipline

The current Store path has one active generic relation representation. Historical
v1 relation bytes are no longer accepted by normal Store execution; any future
legacy import must be an explicit external migration adapter. Store may inspect
generic identity fields for indexing and recovery, but the owning consumer
supplies relation vocabulary, lifecycle transitions, and sufficiency decisions.

## Compare-and-transition ownership

`mncs.std.store.v1.cas` is the reusable abstract compare-and-transition law:
an expected base either advances the state or returns the observed generation
without mutation. `store.generation.v1.cas_decide` is the Store application
projection of that same law with Store generation widths and conflict-token
encoding. It is not a second retry or transaction model. The embedded adapter
only serializes the platform publication mechanism, asks the native Store
decision, and maps the bounded result; retry policy remains with the consumer.

The next pressure source is Fabric's controller/worker/bundle state. See
[Fabric pressure after the Forge cutover](fabric-pressure-next.md) for the
bounded batch-generation, snapshot, and retention capability that should be
added before a Fabric migration.


## Committed binding observations

`EmbeddedStore.domain_bindings_at(generation)` returns verified committed
binding identities for event replay. It checks generation and binding metadata,
rejects future/invalid generations, and does not materialize payloads. Identity
appearance is a notification, not payload-validity or domain-evidence authority.
Consumers must use `find_bound_objects`/owning read APIs before admitting payloads.

A read-only Store handle neither recovers nor publishes. Environment uses this
existing boundary for warm reads, then opens a writable handle over the same
admitted native session when effects are needed. Writable recovery, object
verification and CAS remain mandatory at that mutation boundary.

## Read-only embedded views

On POSIX the four read descriptors use the existing provider transport.
An operator authorizes **one trusted, initialized Store directory** by setting
`MNCS_STORE_READ_ROOT` to its absolute path for the provider process.
Leave it unset by default. Any caller granted these views can inspect records
within that Store, so use a dedicated export or fixture when the consumer may
see only a subset. Do not forward this variable to unrelated sessions.
The operator also supplies a trusted PATH with `mncs-gen10` resolving to
the selected Language build and its adjacent `libmncs_embed.so`.

Each manifest descriptor fixes the operation. Supply only `--query` followed
by a UTF-8 JSON object of at most 65,536 bytes. Neither arbitrary file
inputs nor output paths are accepted. A successful response carries the
existing `mncs.store.provider-result/1` envelope and execution metrics.
Byte strings in the result are objects with a single `hex` field. Errors
exit 2 without a result. The adapter opens Store read-only without recovery,
requires committed generations, and limits each JSON result to 48 KiB.

| Operation | Example query | Result |
|---|---|---|
| `persistent-object` | `{"schema_hex":"64656d6f","identity_hex":"6f6e65"}` | Verified current bound object including payload, capped at 16 KiB before tree reads |
| `commit-feed` | `{"generation":2}` | Native 56-byte MC v1 record for that committed generation |
| `projection-state` | `{"identity_hex":"706a3a373037303730373037303730373037303730373037303730373037303730373037303730373037303730373037303730373037303730373037303730373037303a67323a6f31"}` | Validated 132-byte PJ v1 record and native current verdict. Supply the hex-encoded domain identity returned for the projection binding |
| `binding-observation` | `{"generation":2,"offset":0,"limit":16}` | Ordered pairs of schema and identity with total count, from one generation. Limit ranges from 1 to 64 |

Keep the generation fixed while paging. Binding observations verify metadata
only. Read the object before trusting its payload. Use the embedded API for
writes, large objects or retained sessions. Substrate availability alone
does not authorize Store access or demonstrate a working compiler pair.

### Reusing an admitted session for a writer

A caller with separate write authority may use
`writer, generation = reader.open_writable_companion()` on an open,
read-only EmbeddedStore. Close the writer before closing its reader.
The reader remains read-only. The writer runs normal writable recovery
with eager payload scrubbing disabled. Use the separate full verification
operation when an exhaustive payload check is required.

A returned integer identifies the only generation eligible for reuse of
a directory derived from the reader's verified domain bindings. Check the
generation on every subsequent lookup. The writer checks the same Store
meta inode, compares the complete decoded generation and rereads each
binding, including its publication stamp. A changed head or absent full
index returns a writer and `None`, requiring normal lookup. Contradictory
records fail closed. Mutable lookup containers are independent. Selected
objects still undergo the usual verification. No write permission,
payload validation result or publication decision is transferred.

## Reader residency and admission

An ordinary unconfigured read-only handle validates the generation at open.
It retains fixed-width generation rows in their existing wire representation.
The first binding enumeration validates the bindings and builds the lookup
tables. The schema and ordinal tables refer to the same immutable rows.
A full enumeration still scales with the number of committed bindings.

The existing static digest verifier can check a selected payload without
opening a VM session. Typed records, native calls, provenance requests and
writer promotion still require admission. A supplied runtime, executor or
session binds at construction. Introducing a toolchain override between a
default open and first admission fails closed. Close releases the reader's
indexes and owned VM handle. Keep a reader alive until its companion closes.

POSIX uses no-follow opens and flock. Windows checks the opened handle for
reparse points, denies delete sharing and locks one byte at offset 2^32
outside the metadata. Every cooperating client must use the same guard.
This process-crash coverage does not certify hardware power-loss durability.

For isolated Environment backup and replay tests, set MNCS_ENVIRONMENT_ROOT
to the selected operational checkout containing mncs_env/session_store.py.
A native-only sibling does not supply the embedded compatibility consumer.
