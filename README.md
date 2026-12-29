# mncs-store

<!-- MNCS:generated:begin -->
## Project entry

Machine-native persistent storage for MNCS: typed objects, graphs, tensors, model state, provenance, versioned data, and zero-copy structures without reducing machine state to documents or tables.

```bash
python3 -m pytest tests -q
```

Declared capabilities (declarations do not establish execution health):

- `adaptive-add-representation/1` — storage-operation (experimental)
- `adaptive-admit/1` — storage-operation (experimental)
- `adaptive-inspect-envelope/1` — storage-operation (experimental)
- `adaptive-list-representations/1` — storage-operation (experimental)
- `adaptive-materialize/1` — storage-operation (experimental)
- `adaptive-materialize-plan/1` — storage-operation (experimental)
- `adaptive-read-blocks/1` — storage-operation (experimental)
- `adaptive-read-synopsis/1` — storage-operation (experimental)
- `adaptive-representations/1` — storage-contract (experimental)
- `adaptive-select/1` — storage-operation (experimental)
- `adaptive-status/1` — storage-operation (experimental)
- `binding-observation/1` — read-only-committed-binding-feed (experimental)
- Full inventory: `.mncs/project-view.json`.

Semantic sources and ownership: `.mncs/projections.json`.
<!-- MNCS:generated:end -->

Machine-native persistent storage for MNCS: typed objects, graphs, tensors, model state, provenance, versioned data, and zero-copy structures without reducing machine state to documents or tables.

> **Status:** Store now exposes a supported local embedded consumer boundary.
> Native producers persist through `mncs_store.EmbeddedStore`, which retains
> one admitted Store application session and publishes immutable objects through
> bounded 64 KiB chunks, 31-way content-tree nodes, generations, atomic head
> publication, and evidence-based recovery. The supported path is not capped at
> the historical 992-byte Phase-2 test-driver ceiling. Its current generic
> relationship representation is `store.relationship` (172 bytes); the old
> relation source implementations are no longer active.

Default embedded writers admit `store.resident.v1` for ordinary content,
generation and recovery calls. A broader batch requires matching source
and runtime identities before the full application takes over. Full
application admission may transiently overlap the smaller VM. Custom
executors and explicit artifacts keep their original admission rules.

A writable companion revalidates the generation and binding files before
sharing the reader's immutable checkpoint and ordinal lists. Each writer
keeps a private append tail. Refreshing or closing the reader replaces
its references without changing a companion's view. The generation table
and domain enumeration still scale with history. This optimization does
not coordinate independent processes or impose a machine memory limit.

`store.provenance.v1` (112 bytes) and `store.commit_feed.v1` (56 bytes) remain
versioned native records stored separately from object payload chunks.
`store.semantic_state.v1` adds a 164-byte identity-bound payload for
producer-supplied lifecycle, severity, evidence-set, supersession-set,
generation, and completeness fields without making Store the authority for
their meanings. The historical Phase-2 driver remains only as a differential
oracle for its frozen 992-byte representation; it is not the supported object
path. See [docs/pressure-reconciliation.md](docs/pressure-reconciliation.md)
and
[docs/machine-native-substrate.md](docs/machine-native-substrate.md).

Store additionally supports **adaptive physical representations**
([RFC 0019](rfcs/0019-adaptive-representations.md),
[model guide](docs/adaptive-representations.md)): one logical object may
own several representations (base chunks, coded blobs, synopses) with a
256-byte inspectable semantic envelope, semantic block tables for
selective materialization, generic access intents for cost-aware
selection, and validated external materialization plans. Physical form
is replaceable (identity + windowed RLE codecs today) while logical
identity stays stable; objects stored without adaptive parameters keep
their v2 bytes and synthesize the same view at read time.

Store's existing generation pruning also supports bounded, explicitly governed
maintenance and optional verified v2 orphan-chunk reclamation. Normal handles
hold shared reader/writer leases; destructive maintenance requires an exclusive
handle, explicit policy and external audit. Dry-run remains the default.
See [retention and production preparation](docs/retention.md) and
[RFC 0021](rfcs/0021-bounded-retention-maintenance.md). No production retention
window or automatic deletion is enabled by this facility.

## Why this exists

MNCS components increasingly need durable state, but repeatedly reducing machine state to JSON, rows, documents, or application-specific blobs throws away information the machine already knows: type, layout, alignment, shape, provenance, relations, generation, placement, integrity, and hardware affinity.

`mncs-store` starts from a different question:

> What is the smallest useful unit of machine state, and how can MNCS persist it without translating it into a human-oriented document model first?

JSON, SQL, CSV, Parquet, protobuf, filesystems, and object stores remain useful interoperability boundaries. They are not the canonical internal model.

## Core model

A persistent MNCS object has a stable logical identity and one or more immutable representations. A representation is described by native type/layout metadata and is rooted in content-addressed chunks. Objects can reference other objects, carry provenance, participate in committed generations, and exist in multiple placements or durability classes.

Conceptually:

```text
logical object
  ├─ identity
  ├─ native type + representation descriptor
  ├─ generation-visible root
  │    └─ content-addressed chunks
  ├─ relationships
  ├─ provenance / lineage
  ├─ capabilities
  ├─ integrity evidence
  └─ placements: RAM / NVMe / GPU / remote / archive
```

The model is designed so useful representations can eventually be memory-mapped or viewed directly instead of deserialized through an intermediate document graph.

## Architectural boundaries

```text
external data
     │
     ▼
 mncs-ingest
     │
     ▼
 mncs-store ◀────▶ mncs-index
     │               │
     │               └─ discovery / ranking / traversal / learned indices
     │
     ├─ mncs-memory   learned / experiential semantics
     ├─ mncs-learn    datasets / checkpoints / training lineage
     ├─ mncs-fabric   placement / movement / distributed execution
     ├─ mncs-language typed access and query expressions
     └─ compiler / engine / agents / applications
```

`mncs-store` owns durable representation, identity, generations, integrity, and placement metadata. `mncs-index` owns finding, ranking, relating, and traversing stored state. `mncs-memory` owns higher-level memory behavior. `mncs-ingest` turns external information into machine-native structures suitable for persistence.

## Design invariants

1. **Machine state is not canonically a document.** Boundary formats must not dictate internal representation.
2. **Types and representations are explicit.** Shape, scalar type, layout, alignment, encoding, and version are preserved when known.
3. **Committed content is immutable.** Mutation creates new content and a new committed generation rather than rewriting history in place.
4. **Identity and content identity are distinct.** A logical object can evolve while immutable chunks remain content-addressed.
5. **Relationships are first-class.** References are not hidden inside opaque application blobs.
6. **Provenance is part of state.** Producer, inputs, transformations, verification, and ancestry can travel with an object.
7. **Placement is observable but not identity.** The same object may exist on NVMe, in RAM, on an accelerator, or remotely.
8. **Integrity is verifiable.** Stored roots and chunks have deterministic integrity evidence.
9. **Indices are replaceable derivatives.** Losing an index must not destroy canonical data.
10. **Zero-copy is a design target, not a promise.** Compatible representations should permit direct views; incompatible ones require explicit transformation.

See [docs/invariants.md](docs/invariants.md) for the normative form.

## Repository layout

```text
.
├── AGENTS.md
├── CONTRIBUTING.md
├── ROADMAP.md
├── SECURITY.md
├── docs/
│   ├── architecture.md
│   ├── ecosystem-boundaries.md
│   ├── invariants.md
│   └── terminology.md
├── rfcs/
│   ├── README.md
│   └── 0001 ... 0015
├── pressure/
│   └── README.md
├── src/
│   └── README.md
└── tests/
    └── README.md
```

## RFC map

| RFC | Topic |
|---|---|
| 0001 | Machine-native storage model and project charter |
| 0002 | Persistent object identity |
| 0003 | Native type and representation descriptors |
| 0004 | Content-addressed chunks and manifests |
| 0005 | Generations, snapshots, and atomic commits |
| 0006 | Object relationships and references |
| 0007 | Provenance and lineage |
| 0008 | Placement, durability, and storage classes |
| 0009 | Zero-copy and memory-mapped access |
| 0010 | Index provider interface |
| 0011 | Query execution interface |
| 0012 | Replication and distributed stores |
| 0013 | Capability and security model |
| 0014 | Import/export and compatibility boundaries |
| 0015 | Recovery, corruption detection, and verification |
| 0016 | Phase-1 canonical encodings v1 (frozen) |
| 0017 | Multi-chunk objects, generation commits, recovery (implemented) |

The RFCs are initial architectural decisions, not declarations that implementation is complete.

## Implementation (current Store boundary plus frozen reference oracle)

| Area | Where | Notes |
|---|---|---|
| Current semantic admission, generations, publication, typed records, and streaming integrity | `src/store/application.mncs`, `src/store/content.mncs`, `src/store/generation.mncs`, `src/store/publication.mncs`, `src/store/relationship.mncs`, `src/store/provenance.mncs`, `src/store/commit_feed.mncs` | mncs-language; the retained application artifact imports only the current Store path |
| Frozen Phase-1 codecs and historical verification vocabulary | `src/store/descriptor.mncs`, `src/store/chunk.mncs`, `src/store/manifest.mncs`, `src/store/read_verify.mncs` | reference/differential execution only; not imported by `store.application.v1` or consumers |
| Canonical encodings v1 (frozen) | `rfcs/0016-phase1-canonical-encodings.md` | single-chunk classes unchanged, still tested |
| Historical Phase-2 driver | `rfcs/0017-phase2-multichunk-generations-recovery.md` | frozen differential vocabulary; current consumers use the bounded content tree and supported embedded boundary |
| Lifecycle driver (host transport) | `tests/store_phase1a.py` | files/fsync/rename only; semantics always MNCS |
| Phase-2 driver (transport + decisions) | `tests/store_phase2.py` | multi-chunk put/get, CAS, snapshots, recovery, reclaim, fault injection |
| Semantic corpora (300+ cases) | `tests/corpora/*.json` | independent oracles; pure suites all backends, hash suites bytecode (P1-B02) |
| Lifecycle + corruption tests | `tests/test_lifecycle.py` | close/reopen, torn/corrupt rejection |
| Generation/recovery/fault tests | `tests/test_phase2.py` | boundaries, CAS, snapshots, 7-point fault matrix, reclamation |
| Typed relations/provenance/feed | `src/store/relationship.mncs`, `src/store/provenance.mncs`, `src/store/commit_feed.mncs` | one current generic relation plus separate generation-bound native records |
| Supported embedded boundary | `python/mncs_store/` | retained Store application session; Python supplies transport and durable filesystem mechanics only |
| Historical differential oracle | `tests/store_phase1a.py`, `tests/store_phase2.py` | frozen encodings and legacy 992-byte behavior; not imported by consumers |
| Language pressure (23 P1 + 8 P2) | `pressure/` | re-baselined pressure records with stale claims reconciled |

Run the suite: `cd tests && python3 -m pytest . -q`
(`MNCS_BACKENDS` narrows the backend matrix; `MNCS_BIN` overrides the
compiler path.)

## Initial proof target

The first executable milestone should remain deliberately small:

```text
MNCS native value
    ↓
representation descriptor
    ↓
content-addressed chunks
    ↓
logical object + generation commit
    ↓
close / reopen
    ↓
typed read or mmap-compatible view
```

That proof should establish deterministic identity, crash-safe commits, integrity validation, and a real typed round trip before distributed replication or sophisticated query planning is attempted.

## Language policy

The intended implementation is **MNCS language first**. If `mncs-language` cannot express a required storage primitive safely or efficiently, record the pressure explicitly under `pressure/` rather than silently moving the core design into another implementation language.

## License

Apache-2.0. See [LICENSE](LICENSE).

## Environment/provider entry

Adaptive Store operations are callable through provider-owned descriptors. The
local `.mncs/environment.json` selects Environment, Language, and Store; see
[the provider contract](docs/provider.md) for entry, requests, selected runtime
identity, read-only retrieval, and explicit physical inventory evolution. Run
`python3 scripts/adaptive_store_proof.py` from `mncs-environment` for a real
consumer/persistence/selective-retrieval proof.

## Disposable compiled-artifact cache

The retained-session bootstrap cache is separate from durable Store data.
Publication and explicit maintenance retain at most 2 GiB of unique payloads
and manifests, 32 admission entries, and 14 days since a successful cache read.
Configure these with `MNCS_STORE_ARTIFACT_CACHE_MAX_BYTES`,
`MNCS_STORE_ARTIFACT_CACHE_MAX_ENTRIES`, and
`MNCS_STORE_ARTIFACT_CACHE_MAX_AGE_SECONDS`. Invalid values use the defaults;
zero entries or bytes disables persistence. Oversized artifacts still execute
without being retained. Complete identical payloads share hard links when
supported; every admission key, source/compiler identity and checksum remains
independent. Readers and writers coordinate through a process file lock.

Run owner maintenance without opening a durable Store:

```bash
python3 python/mncs_store/artifact_cache.py --directory /absolute/compiled-cache
```

Only recognized `mncs-store-artifact-cache/1` entries and the publisher's
abandoned temporary directories are removed. Unrecognized data, symlinks and
entries containing extra files are preserved. Canonical chunks, generations,
bindings and history are outside this cache contract. Cache loss causes
recompilation and does not change native Store admission or integrity checks.
