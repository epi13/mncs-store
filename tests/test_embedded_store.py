"""Bounded local-realization tests for the supported embedded Store API.

These tests use a deterministic semantic-session double to exercise filesystem
publication and recovery quickly. The retained-artifact proof and independent
SHA oracle live in ``measure_embedded_store.py`` and the Store native corpus.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import os
import struct
from pathlib import Path

import pytest

from mncs_store import BoundObjectInput, EmbeddedStore, StoreError, StoreResultCode
from mncs_store.embedded import CrashInjected, StoreIntegrityError


class SemanticSessionDouble:
    backend = "test-semantic-session"
    artifact_sha256 = "test-artifact"
    toolchain = "test-double"

    def __init__(self) -> None:
        self.call_count = 0
        self.hash_count = 0
        self.semantic_seconds = 0.0

    @staticmethod
    def _integer(value: int) -> dict[str, object]:
        return {"integer": {"value": value}}

    def sha256(self, value: bytes) -> bytes:
        self.hash_count += 1
        return hashlib.sha256(value).digest()

    def encode_relation(
        self,
        relation_type: bytes,
        source: bytes,
        target: bytes,
        generation: int,
        provenance: bytes,
        ordinal: int,
        metadata_type: bytes | None = None,
        metadata_root: bytes | None = None,
    ) -> bytes:
        return (
            b"MR\x02\x00"
            + bytes(relation_type)
            + bytes(source)
            + bytes(target)
            + int(generation).to_bytes(8, "big")
            + bytes(provenance)
            + int(ordinal).to_bytes(8, "big")
            + bytes(metadata_type or bytes(32))
            + bytes(metadata_root or bytes(32))
        )

    def validate_relation(self, raw: bytes, *, expected_generation: int | None = None) -> int:
        assert len(raw) == 172
        assert raw[:4] == b"MR\x02\x00"
        if expected_generation is not None:
            assert int.from_bytes(raw[60:68], "big") <= expected_generation
        return int.from_bytes(raw[60:68], "big")

    def encode_provenance(
        self,
        source: bytes,
        producer: bytes,
        transformation: bytes,
        generation: int,
        evidence: bytes,
        ancestry: bytes,
    ) -> bytes:
        return (
            b"MP\x01\x00"
            + bytes(source)
            + bytes(producer)
            + bytes(transformation)
            + int(generation).to_bytes(8, "big")
            + bytes(evidence)
            + bytes(ancestry)
        )

    def validate_provenance(self, raw: bytes, *, expected_generation: int | None = None) -> int:
        assert len(raw) == 112
        assert raw[:4] == b"MP\x01\x00"
        if expected_generation is not None:
            assert int.from_bytes(raw[40:48], "big") <= expected_generation
        return int.from_bytes(raw[40:48], "big")

    def encode_commit_feed(
        self,
        generation: int,
        objects: int,
        relations: int,
        provenance: int,
        root: bytes,
    ) -> bytes:
        return struct.pack(">2sBBQIII32s", b"MC", 1, 0, generation, objects, relations, provenance, root)

    @staticmethod
    def recovery_decide(previous_valid: bool, candidate_class: int) -> int:
        if candidate_class == 0:
            return 1
        return 0 if previous_valid else 2

    @staticmethod
    def retention_floor(head: int, window: int, interval: int, oldest_pin: int | None) -> int:
        if window == 0 or interval == 0 or window >= head:
            return 0
        floor = ((head - window) // interval) * interval
        return min(floor, (oldest_pin // interval) * interval) if oldest_pin is not None else floor

    @staticmethod
    def prune_decide(referenced: bool) -> int:
        return int(referenced)

    def call(self, _module: str, function: str, arguments: list[dict[str, object]], **_kwargs: object):
        self.call_count += 1
        if function == "cas_decide":
            observed = int(arguments[0]["integer"]["value"])
            expected = int(arguments[1]["integer"]["value"])
            return {"status": "returned", "returned": [self._integer(0 if observed == expected else 1)]}
        if function == "conflict_token":
            observed = int(arguments[0]["integer"]["value"])
            expected = int(arguments[1]["integer"]["value"])
            token = observed.to_bytes(8, "big") + expected.to_bytes(8, "big")
            return {"status": "returned", "returned": [{"sequence": {"values": [{"byte": {"value": item}} for item in token]}}]}
        raise AssertionError(f"unexpected semantic function: {function}")

    def close(self) -> None:
        return None


def _session() -> SemanticSessionDouble:
    return SemanticSessionDouble()


def _commit(path: Path, identity: bytes, payload: bytes, *, expected: int = 0) -> str:
    with EmbeddedStore(path, session=_session()) as store:
        return store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=identity,
            descriptor=b"test-descriptor/1",
            payload=payload,
            expected_generation=expected,
        ).code.value


def _worker_command(*args):
    # A fresh interpreter avoids inheriting the Store and re-importing the
    # Fabric pytest launcher as the multiprocessing main module on Windows.
    return [sys.executable, str(Path(__file__).resolve()), *args]


def _worker_env():
    return {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "python")}


def test_large_object_uses_bounded_tree_geometry(tmp_path: Path) -> None:
    payload = bytes((index * 13) % 256 for index in range(4_000_000))
    with EmbeddedStore(tmp_path, session=_session()) as store:
        result = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"four-megabytes",
            descriptor=b"test-descriptor/1",
            payload=payload,
            expected_generation=0,
        )
        metrics = store.object_metrics(b"test.domain/1", b"four-megabytes")
        assert result.code is StoreResultCode.COMMITTED
        assert metrics["chunk_count"] == 62
        assert metrics["tree_depth"] == 1
        assert metrics["tree_node_count"] == 3
        assert metrics["content_bytes"] == 4_000_000
        assert metrics["stored_chunk_bytes"] <= metrics["content_bytes"]
        assert metrics["structural_bytes"] < 10_000
        reopened_object = store.get_bound_object(b"test.domain/1", b"four-megabytes")
        assert reopened_object.payload == payload
        assert reopened_object.generation == 1


@pytest.mark.parametrize("size", [0, 1, 1024, 1025, 65536, 65537])
def test_content_and_single_chunk_share_digest_work_without_changing_identity(tmp_path, size):
    session = _session()
    payload = bytes((index * 29) % 256 for index in range(size))
    hashed = []
    original = session.sha256
    def measured(value):
        hashed.append(value)
        return original(value)
    session.sha256 = measured
    with EmbeddedStore(tmp_path, session=session, verify_on_open=False) as store:
        result = store.put_bound_object(domain_schema=b"test.domain/1", domain_identity=b"once",
                                        descriptor=b"digest-work/1", payload=payload,
                                        expected_generation=0)
        assert result.code is StoreResultCode.COMMITTED
        assert hashed.count(payload) == 1
        assert result.content_id == hashlib.sha256(payload).digest()
        assert store.get_bound_object(b"test.domain/1", b"once").payload == payload
    with EmbeddedStore(tmp_path, session=_session()) as reopened:
        assert reopened.get_bound_object(b"test.domain/1", b"once").payload == payload


def test_store_verification_streams_without_retaining_payload_projection(
    tmp_path: Path,
) -> None:
    with EmbeddedStore(
        tmp_path, session=_session(), verify_on_open=False
    ) as store:
        for index in range(8):
            result = store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=f"stream-{index}".encode(),
                descriptor=b"test-descriptor/1",
                payload=bytes([index]) * 65_537,
                expected_generation=index,
            )
            assert result.code is StoreResultCode.COMMITTED

        result = store.verify()
        assert result["objects"] == 8
        assert store._verified_generation == store.current_generation
        assert store._projection_generation is None
        assert store.resident_status()["verified_object_projection_entries"] == 0

    with EmbeddedStore(tmp_path, session=_session()) as reopened:
        assert reopened._verified_generation == reopened.current_generation
        assert reopened._projection_generation is None
        assert reopened.verify()["objects"] == 8
        assert reopened.resident_status()["verified_object_projection_entries"] == 0


def test_publication_extends_verified_projection_without_rereading_old_objects(
    tmp_path: Path,
) -> None:
    session = _session()
    with EmbeddedStore(tmp_path, session=session) as store:
        store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"first",
            descriptor=b"test-descriptor/1",
            payload=b"first-payload",
            expected_generation=0,
        )
        store.current_objects()
        store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"second",
            descriptor=b"test-descriptor/1",
            payload=b"second-payload",
            expected_generation=1,
        )
        after_publication = session.hash_count
        assert [item.domain_identity for item in store.current_objects()] == [b"first", b"second"]
        assert session.hash_count == after_publication


def test_domain_prefix_query_verifies_only_matching_payloads(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        store.put_bound_object(
            domain_schema=b"session.snapshot/1",
            domain_identity=b"session-a:snap:0001",
            descriptor=b"test-descriptor/1",
            payload=b"selected snapshot",
            expected_generation=0,
        )
        store.put_bound_object(
            domain_schema=b"unrelated.record/1",
            domain_identity=b"other",
            descriptor=b"test-descriptor/1",
            payload=b"unrelated payload",
            expected_generation=1,
        )

    unrelated_chunk = tmp_path / "chunks" / f"{hashlib.sha256(b'unrelated payload').hexdigest()}.chunk"
    unrelated_chunk.write_bytes(b"corrupted payload")

    with EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as reopened:
        matches = reopened.find_bound_objects(b"session.snapshot/1", b"session-a:snap:")
        assert [(item.domain_identity, item.payload) for item in matches] == [
            (b"session-a:snap:0001", b"selected snapshot")
        ]
        with pytest.raises(StoreIntegrityError):
            reopened.current_objects()


def test_publication_validates_selectively_without_rereading_unrelated_payloads(
    tmp_path: Path,
) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"first",
            descriptor=b"test-descriptor/1",
            payload=b"first-payload",
            expected_generation=0,
        )
        store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"second",
            descriptor=b"test-descriptor/1",
            payload=b"second-payload",
            expected_generation=1,
        )

    unrelated_chunk = tmp_path / "chunks" / f"{hashlib.sha256(b'first-payload').hexdigest()}.chunk"
    unrelated_chunk.write_bytes(b"corrupted payload")

    with EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as reopened:
        result = reopened.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"third",
            descriptor=b"test-descriptor/1",
            payload=b"third-payload",
            expected_generation=2,
        )
        assert result.code is StoreResultCode.COMMITTED
        matches = reopened.find_bound_objects(b"test.domain/1", b"third")
        assert [(item.domain_identity, item.payload) for item in matches] == [
            (b"third", b"third-payload")
        ]
        with pytest.raises(StoreIntegrityError):
            reopened.verify()


def test_generation_scoped_domain_index_advances_across_small_publications(
    tmp_path: Path,
) -> None:
    """Exact lookups after publication reuse the verified metadata prefix."""
    with EmbeddedStore(
        tmp_path, session=_session(), verify_on_open=False
    ) as store:
        first = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"first",
            descriptor=b"test-descriptor/1",
            payload=b"first-payload",
            expected_generation=0,
        )
        assert first.code is StoreResultCode.COMMITTED
        assert store._domain_index_generation == 1
        assert len(store._domain_index) == 1

        assert [item.domain_identity for item in store.find_bound_objects(
            b"test.domain/1", b"first"
        )] == [b"first"]
        cached_index = store._domain_index
        cached_keys = store._domain_entries_by_key

        second = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"second",
            descriptor=b"test-descriptor/1",
            payload=b"second-payload",
            expected_generation=1,
        )
        assert second.code is StoreResultCode.COMMITTED
        assert store._domain_index_generation == 2
        assert len(store._domain_index) == 2
        assert store._domain_index is cached_index
        assert store._domain_entries_by_key is cached_keys
        assert (b"test.domain/1", b"second") in cached_keys
        assert [item.domain_identity for item in store.find_bound_objects(
            b"test.domain/1", b"second"
        )] == [b"second"]

        batch = store.put_bound_objects(
            [
                BoundObjectInput(b"test.domain/1", b"third", b"test-descriptor/1", b"third-payload"),
                BoundObjectInput(b"test.domain/1", b"fourth", b"test-descriptor/1", b"fourth-payload"),
            ],
            expected_generation=2,
        )
        assert batch.code is StoreResultCode.COMMITTED
        assert store._domain_index_generation == 3
        assert len(store._domain_index) == 4
        assert store._domain_index is cached_index
        assert store._domain_entries_by_key is cached_keys
        assert (b"test.domain/1", b"fourth") in cached_keys
        assert [item.domain_identity for item in store.find_bound_objects(
            b"test.domain/1", b"fourth"
        )] == [b"fourth"]


def test_exact_bound_lookup_reads_only_the_selected_binding(tmp_path: Path) -> None:
    with EmbeddedStore(
        tmp_path, session=_session(), verify_on_open=False
    ) as store:
        for index in range(40):
            result = store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=f"record-{index}".encode(),
                descriptor=b"test-descriptor/1",
                payload=f"payload-{index}".encode(),
                expected_generation=index,
            )
            assert result.code is StoreResultCode.COMMITTED

        original_read_binding = store._read_binding
        binding_reads = 0

        def count_binding_reads(*args, **kwargs):
            nonlocal binding_reads
            binding_reads += 1
            return original_read_binding(*args, **kwargs)

        store._read_binding = count_binding_reads
        selected = store.get_bound_object(b"test.domain/1", b"record-17")
        assert selected.payload == b"payload-17"
        # The selected binding is checked directly, then checked again when
        # its payload tree is opened; no other record's binding is read.
        assert binding_reads == 2
        assert store._entry_index_generation == store.current_generation


def test_resident_publications_reuse_bounded_generation_parts_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _session()
    relation_records: list[bytes] = []
    provenance_records: list[bytes] = []
    with EmbeddedStore(
        tmp_path, session=session, verify_on_open=False,
    ) as store:
        original_parse = store._generation_parts_from_bytes
        original_full_diff = store._generation_publication_bytes
        parse_count = 0
        full_diff_count = 0

        def count_generation_parses(generation: int, raw: bytes):
            nonlocal parse_count
            parse_count += 1
            return original_parse(generation, raw)

        def count_full_diffs(*args, **kwargs):
            nonlocal full_diff_count
            full_diff_count += 1
            return original_full_diff(*args, **kwargs)

        monkeypatch.setattr(
            store, "_generation_parts_from_bytes", count_generation_parses,
        )
        monkeypatch.setattr(
            store, "_generation_publication_bytes", count_full_diffs,
        )
        for index in range(8):
            generation = index + 1
            source = f"source-{index}".encode().ljust(12, b"-")
            target = f"target-{index}".encode().ljust(12, b"-")
            provenance = store.make_provenance(
                source=source,
                producer=b"producer-id".ljust(12, b"-"),
                transformation=b"transform-id".ljust(12, b"-"),
                generation=generation,
                evidence=hashlib.sha256(f"evidence-{index}".encode()).digest(),
                ancestry=hashlib.sha256(f"generation-{index}".encode()).digest(),
            )
            relation = store.make_relation(
                relation_type=hashlib.sha256(b"test-relation/1").digest(),
                source=source,
                target=target,
                generation=generation,
                provenance=hashlib.sha256(provenance).digest(),
                ordinal=index,
            )
            result = store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=f"resident-{index}".encode(),
                descriptor=b"test-descriptor/1",
                payload=f"payload-{index}".encode(),
                expected_generation=index,
                relations=[relation],
                provenance=[provenance],
            )
            assert result.code is StoreResultCode.COMMITTED
            relation_records.append(relation)
            provenance_records.append(provenance)

        # The initial exact generation is parsed once; after each successful
        # publication the derived cache advances with the committed head.
        assert parse_count == 1
        assert full_diff_count == 0
        assert (tmp_path / "generations" / "0000000000000008").read_bytes()[:2] == b"MD"
        assert store.typed_records("relations") == relation_records
        assert store.typed_records("provenance") == provenance_records

    with EmbeddedStore(
        tmp_path, session=_session(), verify_on_open=False,
    ) as reopened:
        assert reopened.current_generation == 8
        assert reopened.typed_records("relations") == relation_records
        assert reopened.typed_records("provenance") == provenance_records
        assert len(reopened.current_objects()) == 8


def test_generation_cache_misses_after_an_external_head_advance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as reader,
        EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as writer,
    ):
        reader._read_generation_parts(0)
        first = writer.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"external-first",
            descriptor=b"test-descriptor/1",
            payload=b"first",
            expected_generation=0,
        )
        assert first.code is StoreResultCode.COMMITTED

        original_parse = reader._generation_parts_from_bytes
        parse_count = 0

        def count_generation_parses(generation: int, raw: bytes):
            nonlocal parse_count
            parse_count += 1
            return original_parse(generation, raw)

        monkeypatch.setattr(
            reader, "_generation_parts_from_bytes", count_generation_parses,
        )
        second = reader.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"external-second",
            descriptor=b"test-descriptor/1",
            payload=b"second",
            expected_generation=1,
        )
        assert second.code is StoreResultCode.COMMITTED
        assert parse_count == 1
        assert [item.payload for item in reader.current_objects()] == [
            b"first", b"second",
        ]


def test_store_scrub_reloads_generation_bytes_after_cache_hits(
    tmp_path: Path,
) -> None:
    with EmbeddedStore(
        tmp_path, session=_session(), verify_on_open=False,
    ) as store:
        result = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"scrub-cache",
            descriptor=b"test-descriptor/1",
            payload=b"payload",
            expected_generation=0,
        )
        assert result.code is StoreResultCode.COMMITTED
        assert store._read_generation_parts(1)[0]

        generation_path = tmp_path / "generations" / "0000000000000001"
        generation_path.write_bytes(generation_path.read_bytes()[:-1])

        with pytest.raises(StoreIntegrityError, match="torn record tail"):
            store.verify()


def test_domain_binding_replay_compares_two_snapshots(tmp_path: Path) -> None:
    with EmbeddedStore(
        tmp_path, session=_session(), verify_on_open=False
    ) as store:
        for index in range(4):
            result = store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=f"record-{index}".encode(),
                descriptor=b"test-descriptor/1",
                payload=f"payload-{index}".encode(),
                expected_generation=index,
            )
            assert result.code is StoreResultCode.COMMITTED

        original_read_binding = store._read_binding
        binding_reads = 0
        original_read_generation = store._read_generation
        generation_reads = 0

        def count_binding_reads(*args, **kwargs):
            nonlocal binding_reads
            binding_reads += 1
            return original_read_binding(*args, **kwargs)

        store._read_binding = count_binding_reads
        def count_generation_reads(*args, **kwargs):
            nonlocal generation_reads
            generation_reads += 1
            return original_read_generation(*args, **kwargs)

        store._read_generation = count_generation_reads
        assert store.domain_bindings_since(2) == (
            (3, b"test.domain/1", b"record-2"),
            (4, b"test.domain/1", b"record-3"),
        )
        assert binding_reads == 2
        assert generation_reads == 2

        with pytest.raises(StoreError):
            store.domain_bindings_since(0, max_generations=2)


def test_generation_bound_lookup_maps_follow_publication_and_recovery(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        first = store.put_bound_object(
            domain_schema=b"schema/a",
            domain_identity=b"shared",
            descriptor=b"test-descriptor/1",
            payload=b"first",
            expected_generation=0,
        )
        second = store.put_bound_object(
            domain_schema=b"schema/b",
            domain_identity=b"shared",
            descriptor=b"test-descriptor/1",
            payload=b"second",
            expected_generation=1,
        )
        assert store.object_for_binding(first.binding_id).payload == b"first"
        assert store.object_for_binding(second.binding_id).payload == b"second"
        assert store.logical_id_for_domain(b"schema/a", b"shared") == first.logical_id
        assert store.logical_id_for_domain(b"schema/b", b"shared") == second.logical_id
        assert store.logical_ids_for_domain_identity(b"shared") == (
            first.logical_id,
            second.logical_id,
        )

    with EmbeddedStore(tmp_path, session=_session()) as reopened:
        assert reopened.object_for_binding(first.binding_id).logical_id == first.logical_id
        assert reopened.logical_id_for_domain(b"schema/b", b"shared") == second.logical_id
        assert reopened.logical_ids_for_domain_identity(b"shared") == (
            first.logical_id,
            second.logical_id,
        )


def test_objects_at_returns_verified_historical_generation(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        store.put_bound_object(
            domain_schema=b"history/1",
            domain_identity=b"first",
            descriptor=b"history-descriptor/1",
            payload=b"first payload",
            expected_generation=0,
        )
        first_generation = store.current_generation
        store.put_bound_object(
            domain_schema=b"history/1",
            domain_identity=b"second",
            descriptor=b"history-descriptor/1",
            payload=b"second payload",
            expected_generation=first_generation,
        )

        historical = store.objects_at(first_generation)
        assert [(item.domain_identity, item.payload) for item in historical] == [
            (b"first", b"first payload")
        ]
        assert [item.domain_identity for item in store.objects_at(store.current_generation)] == [
            b"first",
            b"second",
        ]
        with pytest.raises(StoreError) as future:
            store.objects_at(store.current_generation + 1)
        assert future.value.code is StoreResultCode.DENIED


def test_batch_publication_commits_all_objects_in_one_generation(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        result = store.put_bound_objects(
            [
                BoundObjectInput(
                    b"batch/1",
                    b"one",
                    b"descriptor/1",
                    b"payload-one",
                ),
                BoundObjectInput(
                    b"batch/1",
                    b"two",
                    b"descriptor/1",
                    b"payload-two",
                ),
            ],
            expected_generation=0,
        )
        assert result.code is StoreResultCode.COMMITTED
        assert result.generation == 1
        assert len(result.commits) == 2
        assert {item.generation for item in store.current_objects()} == {1}
        assert [item.domain_identity for item in store.current_objects()] == [b"one", b"two"]


def test_delta_generations_preserve_snapshots_with_bounded_checkpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mncs_store import embedded as embedded_module

    monkeypatch.setattr(embedded_module, "GENERATION_CHECKPOINT_INTERVAL", 4)
    with EmbeddedStore(tmp_path, session=_session()) as store:
        for index in range(1, 6):
            result = store.put_bound_object(
                domain_schema=b"fixture/1",
                domain_identity=f"object-{index}".encode(),
                descriptor=b"fixture-descriptor/1",
                payload=f"payload-{index}".encode(),
                expected_generation=index - 1,
            )
            assert result.committed

        generations = tmp_path / "generations"
        assert (generations / f"{1:016x}").read_bytes()[:2] == b"MD"
        assert (generations / f"{4:016x}").read_bytes()[:2] == b"MG"
        delta = (generations / f"{5:016x}").read_bytes()
        assert delta[:2] == b"MD"
        entries, relations, provenance = store._read_generation_parts(5)
        full = store._generation_bytes(5, entries, relations, provenance)
        assert len(delta) < len(full) // 2
        assert store.domain_bindings_at(2) == (
            (b"fixture/1", b"object-1"),
            (b"fixture/1", b"object-2"),
        )
        assert [item.domain_identity for item in store.objects_at(3)] == [
            b"object-1", b"object-2", b"object-3"]
        assert len(store.commit_feed(5)) > 0

    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reopened:
        assert reopened.current_generation == 5
        assert [item.domain_identity for item in reopened.current_objects()] == [
            b"object-1", b"object-2", b"object-3", b"object-4", b"object-5"]
        assert reopened.domain_bindings_at(1) == ((b"fixture/1", b"object-1"),)


def test_typed_relations_and_provenance_are_generation_bound(tmp_path: Path) -> None:
    session = _session()
    with EmbeddedStore(tmp_path, session=session) as store:
        provenance = store.make_provenance(
            source=b"source-id"[:12].ljust(12, b"-"),
            producer=b"producer-id"[:12].ljust(12, b"-"),
            transformation=b"transform-id"[:12].ljust(12, b"-"),
            generation=1,
            evidence=hashlib.sha256(b"payload").digest(),
            ancestry=hashlib.sha256(b"gen-0").digest(),
        )
        relation = store.make_relation(
            relation_type=hashlib.sha256(b"test-relation/1").digest(),
            source=b"source-id"[:12].ljust(12, b"-"),
            target=b"target-id"[:12].ljust(12, b"-"),
            generation=1,
            provenance=hashlib.sha256(provenance).digest(),
            ordinal=0,
        )
        result = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"typed",
            descriptor=b"test-descriptor/1",
            payload=b"payload",
            expected_generation=0,
            relations=[relation],
            provenance=[provenance],
        )
        assert result.code is StoreResultCode.COMMITTED
        assert store.typed_records("relations") == [relation]
        assert store.typed_records("provenance") == [provenance]
        assert store.verify()["relations"] == 1
        assert store.verify()["provenance_records"] == 1

    with EmbeddedStore(tmp_path, session=_session()) as reopened:
        assert reopened.typed_records("relations") == [relation]
        assert reopened.typed_records("provenance") == [provenance]


def test_interior_chunk_corruption_fails_closed(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"corrupt",
            descriptor=b"test-descriptor/1",
            payload=b"x" * 140_000,
            expected_generation=0,
        )
    interior = sorted((tmp_path / "chunks").glob("*.chunk"))[1]
    original = interior.read_bytes()
    interior.write_bytes(b"z" * len(original))
    try:
        with EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as reopened:
            with pytest.raises(StoreError) as issue:
                reopened.verify()
            assert issue.value.code is StoreResultCode.INTEGRITY_FAILURE
    finally:
        interior.write_bytes(original)


ALL_TRANSACTION_FAILPOINTS = [
    "before_artifact_preparation",
    "during_chunk_staging",
    "after_content_durability",
    "during_structural_metadata_staging",
    "after_staging_dir_created",
    "after_staged_generation_write",
    "after_binding_durability",
    "before_generation_publication",
    "after_generation_replace_before_journal_state_1",
    "after_generation_publication",
    "before_head_replace",
    "after_head_replace_before_directory_sync",
    "during_head_publication",
    "after_head_publication",
    "during_cleanup",
    "after_journal_unlink_before_rmdir",
]


@pytest.mark.parametrize("failpoint", ALL_TRANSACTION_FAILPOINTS)
def test_fault_points_recover_old_or_new(tmp_path: Path, failpoint: str) -> None:
    def inject(name: str) -> None:
        if name == failpoint:
            raise CrashInjected(name)

    with pytest.raises(CrashInjected):
        with EmbeddedStore(tmp_path, session=_session(), failpoint=inject) as store:
            store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=b"fault",
                descriptor=b"test-descriptor/1",
                payload=b"fault" * 300,
                expected_generation=0,
            )

    with EmbeddedStore(tmp_path, session=_session()) as recovered:
        assert recovered.current_generation in {0, 1}
        assert recovered.recovery_result in {
            StoreResultCode.RECOVERED_OLD,
            StoreResultCode.RECOVERED_NEW,
        }
        assert list((tmp_path / "staging").iterdir()) == []
        if recovered.current_generation == 1:
            assert recovered.current_objects()[0].payload == b"fault" * 300
        else:
            assert recovered.current_objects() == []
            assert not (tmp_path / "generations" / f"{1:016x}").exists()
        followup = recovered.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"after-recovery",
            descriptor=b"test-descriptor/1",
            payload=b"recovered-ok",
            expected_generation=recovered.current_generation,
        )
        assert followup.code is StoreResultCode.COMMITTED
        assert recovered.verify()["ok"] is True


def test_orphan_manifest_does_not_block_new_content_for_same_logical_identity(
    tmp_path: Path,
) -> None:
    def interrupt_before_publication(name: str) -> None:
        if name == "before_generation_publication":
            raise CrashInjected(name)

    with pytest.raises(CrashInjected):
        with EmbeddedStore(
            tmp_path, session=_session(), failpoint=interrupt_before_publication
        ) as store:
            store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=b"retry-after-orphan",
                descriptor=b"test-descriptor/1",
                payload=b"first attempted payload",
                expected_generation=0,
            )

    with EmbeddedStore(tmp_path, session=_session()) as recovered:
        assert recovered.current_generation == 0
        assert recovered.current_objects() == []
        objects_dir = tmp_path / "objects"
        orphan_manifests = sorted(
            [*objects_dir.glob("*.physical"), *objects_dir.glob("*.manifest")]
        )
        assert len(orphan_manifests) == 1
        orphan_path = orphan_manifests[0]
        orphan_bytes = orphan_path.read_bytes()

        retried = recovered.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"retry-after-orphan",
            descriptor=b"test-descriptor/1",
            payload=b"replacement payload after restart",
            expected_generation=0,
        )

        assert retried.code is StoreResultCode.COMMITTED
        assert retried.representation_root.hex() != orphan_path.stem
        assert orphan_path.read_bytes() == orphan_bytes
        assert (
            tmp_path / "objects" / f"{retried.representation_root.hex()}.physical"
        ).is_file()
        current = recovered.current_objects()
        assert [item.payload for item in current] == [
            b"replacement payload after restart"
        ]
        assert current[0].representation_root == retried.representation_root


@pytest.mark.parametrize("failpoint", ALL_TRANSACTION_FAILPOINTS)
def test_batch_fault_points_recover_old_or_new(tmp_path: Path, failpoint: str) -> None:
    def inject(name: str) -> None:
        if name == failpoint:
            raise CrashInjected(name)

    batch = [
        BoundObjectInput(b"batch/1", b"one", b"descriptor/1", b"payload-one"),
        BoundObjectInput(b"batch/1", b"two", b"descriptor/1", b"payload-two"),
    ]
    with pytest.raises(CrashInjected):
        with EmbeddedStore(tmp_path, session=_session(), failpoint=inject) as store:
            store.put_bound_objects(batch, expected_generation=0)

    with EmbeddedStore(tmp_path, session=_session()) as recovered:
        assert recovered.current_generation in {0, 1}
        assert recovered.recovery_result in {
            StoreResultCode.RECOVERED_OLD,
            StoreResultCode.RECOVERED_NEW,
        }
        assert list((tmp_path / "staging").iterdir()) == []
        if recovered.current_generation == 1:
            assert [item.payload for item in recovered.current_objects()] == [
                b"payload-one",
                b"payload-two",
            ]
        else:
            assert recovered.current_objects() == []
            assert not (tmp_path / "generations" / f"{1:016x}").exists()
        followup = recovered.put_bound_objects(
            [BoundObjectInput(b"batch/1", b"three", b"descriptor/1", b"payload-three")],
            expected_generation=recovered.current_generation,
        )
        assert followup.code is StoreResultCode.COMMITTED
        assert recovered.verify()["ok"] is True


def test_real_processes_allow_one_expected_generation_commit(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()):
        pass
    processes = [
        subprocess.Popen(_worker_command("race", str(tmp_path), str(index)),
                         env=_worker_env(), stdout=subprocess.PIPE, text=True)
        for index in range(2)
    ]
    results = []
    try:
        for process in processes:
            stdout, _ = process.communicate(timeout=30)
            assert process.returncode == 0
            results.append(stdout.strip())
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
    assert sorted(results) == ["COMMITTED", "STALE_GENERATION"]
    with EmbeddedStore(tmp_path, session=_session()) as reopened:
        assert reopened.current_generation == 1
        assert len(reopened.current_objects()) == 1


def test_binding_identity_feed_reads_committed_history_without_payload_materialization(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        store.put_bound_object(domain_schema=b'fixture/1', domain_identity=b'first',
            descriptor=b'fixture-descriptor/1', payload=b'first payload', expected_generation=0)
        first = store.current_generation
        store.put_bound_object(domain_schema=b'fixture/1', domain_identity=b'second',
            descriptor=b'fixture-descriptor/1', payload=b'second payload', expected_generation=first)
    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reader:
        reader._read_entry = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('feed read payload'))
        assert reader.domain_bindings_at(first) == ((b'fixture/1', b'first'),)
        assert reader.domain_bindings_at(reader.current_generation) == ((b'fixture/1', b'first'), (b'fixture/1', b'second'))
        for invalid in (True, -1, reader.current_generation + 1):
            with pytest.raises(StoreError):
                reader.domain_bindings_at(invalid)


def test_binding_identity_feed_cannot_hide_corrupt_binding_metadata(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        result = store.put_bound_object(domain_schema=b'fixture/1', domain_identity=b'first',
            descriptor=b'fixture-descriptor/1', payload=b'first payload', expected_generation=0)
    binding = next((tmp_path / 'bindings').iterdir())
    binding.write_bytes(b'corrupt binding')
    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reader:
        with pytest.raises(StoreIntegrityError):
            reader.domain_bindings_at(reader.current_generation)


def test_root_addressed_write_reads_legacy_logical_name_manifest(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"legacy-manifest-read",
            descriptor=b"test-descriptor/1",
            payload=b"legacy object payload",
            expected_generation=0,
        )
        written = store.get_bound_object(
            b"test.domain/1", b"legacy-manifest-read"
        )

    root_manifest = (
        tmp_path / "objects" / f"{written.representation_root.hex()}.physical"
    )
    legacy_manifest = tmp_path / "objects" / f"{written.logical_id.hex()}.manifest"
    root_manifest.rename(legacy_manifest)

    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reader:
        restored = reader.get_bound_object(
            b"test.domain/1", b"legacy-manifest-read"
        )
        assert restored.payload == b"legacy object payload"
        assert restored.representation_root == written.representation_root


def test_generation_prune_reclaims_below_checkpoint_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mncs_store import embedded as embedded_module

    monkeypatch.setattr(embedded_module, "GENERATION_CHECKPOINT_INTERVAL", 4)
    with EmbeddedStore(tmp_path, session=_session()) as initializer:
        assert initializer.current_generation == 0
    with EmbeddedStore(tmp_path, session=_session(), maintenance=True) as store:
        for index in range(1, 11):
            result = store.put_bound_object(
                domain_schema=b"fixture/1",
                domain_identity=f"object-{index}".encode(),
                descriptor=b"fixture-descriptor/1",
                payload=f"payload-{index}".encode(),
                expected_generation=index - 1,
            )
            assert result.committed
        assert store.current_generation == 10
        generations = tmp_path / "generations"
        assert (generations / f"{4:016x}").read_bytes()[:2] == b"MG"

        # Retention floor is the checkpoint at or below head - keep_last.
        assert store.retention_floor(keep_last=4) == 4
        inventory = store.generation_inventory(keep_last=4)
        assert inventory["head"] == 10
        assert inventory["floor"] == 4
        assert inventory["floor_is_checkpoint"] is True
        assert inventory["prunable_files"] == 3
        assert inventory["prunable_bytes"] > 0

        # Dry runs classify without deleting.
        preview = store.prune_generations(keep_last=4, dry_run=True)
        assert preview["removed_files"] == 0
        assert preview["prunable_files"] == 3
        assert (generations / f"{1:016x}").exists()

        pruned = store.prune_generations(
            keep_last=4, dry_run=False, policy_id="isolated-fixture",
            audit_path=tmp_path.parent / "prune-audit.jsonl",
        )
        assert pruned["removed_files"] == 3
        assert pruned["removed_bytes"] == inventory["prunable_bytes"]
        assert pruned["floor"] == 4
        assert pruned["head"] == 10
        # The genesis anchor survives; only (genesis, floor) is reclaimed.
        assert (generations / f"{0:016x}").exists()
        for generation in range(1, 4):
            assert not (generations / f"{generation:016x}").exists()
        for generation in range(4, 11):
            assert (generations / f"{generation:016x}").exists()

        # The retained window still replays: floor reads, cursor reads read,
        # and the bounded delta feed covers (cursor, head].
        assert [item.domain_identity for item in store.objects_at(4)] == [
            f"object-{index}".encode() for index in range(1, 5)]
        assert [item.domain_identity for item in store.objects_at(10)] == [
            f"object-{index}".encode() for index in range(1, 11)]
        assert store.domain_bindings_since(6) == tuple(
            (generation, b"fixture/1", f"object-{generation}".encode())
            for generation in range(7, 11)
        )
        assert store.generation_inventory(keep_last=4)["prunable_files"] == 0

    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reopened:
        assert reopened.current_generation == 10
        assert len(reopened.current_objects()) == 10
        with pytest.raises(StoreError):
            reopened.prune_generations(keep_last=4, dry_run=False)


def test_generation_prune_is_noop_inside_retention_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mncs_store import embedded as embedded_module

    monkeypatch.setattr(embedded_module, "GENERATION_CHECKPOINT_INTERVAL", 4)
    with EmbeddedStore(tmp_path, session=_session()) as initializer:
        assert initializer.current_generation == 0
    with EmbeddedStore(tmp_path, session=_session(), maintenance=True) as store:
        store.put_bound_object(
            domain_schema=b"fixture/1",
            domain_identity=b"only",
            descriptor=b"fixture-descriptor/1",
            payload=b"payload",
            expected_generation=0,
        )
        assert store.retention_floor(keep_last=4096) == 0
        pruned = store.prune_generations(keep_last=4096, dry_run=False, policy_id="isolated-fixture")
        assert pruned["removed_files"] == 0
        assert (tmp_path / "generations" / f"{0:016x}").exists()
        for invalid in (True, 0, -1):
            with pytest.raises(StoreError):
                store.prune_generations(keep_last=invalid, dry_run=True)


def _abrupt_kill_worker(path_text: str, failpoint: str, identity: str) -> None:
    import os

    def inject(name: str) -> None:
        if name == failpoint:
            os._exit(137)

    with EmbeddedStore(Path(path_text), session=_session(), failpoint=inject) as store:
        store.put_bound_object(
            domain_schema=b"crash.subprocess/1",
            domain_identity=identity.encode("utf-8"),
            descriptor=b"crash-descriptor/1",
            payload=(identity.encode("utf-8") * 200),
            expected_generation=store.current_generation,
        )


def test_journalless_and_truncated_staging_transactions_recover_cleanly(
    tmp_path: Path,
) -> None:
    """Reproduce production incidents prs_9817006094b395c3 and prs_bbef8493aa6f56d5."""
    with EmbeddedStore(tmp_path, session=_session()) as store:
        committed = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"anchored",
            descriptor=b"test-descriptor/1",
            payload=b"anchored-payload",
            expected_generation=0,
        )
        assert committed.code is StoreResultCode.COMMITTED

    # Case 1: staging/0000000000000001-0000000000000002 with truncated generation.stage and no journal.
    tx = tmp_path / "staging" / f"{1:016x}-{2:016x}"
    tx.mkdir(mode=0o700)
    (tx / "generation.stage").write_bytes(b"MD\x01\x00truncated")
    with EmbeddedStore(tmp_path, session=_session()) as recovered:
        assert recovered.recovery_result is StoreResultCode.RECOVERED_OLD
        assert recovered.current_generation == 1
        assert not tx.exists()

    # Case 2: staging/0000000000000001-0000000000000002 with truncated journal prefix.
    tx.mkdir(mode=0o700)
    (tx / "generation.stage").write_bytes(b"MD\x02\x00truncated")
    (tx / "journal").write_bytes(b"SJ\x02\x00")
    with EmbeddedStore(tmp_path, session=_session()) as recovered:
        assert recovered.recovery_result is StoreResultCode.RECOVERED_OLD
        assert recovered.current_generation == 1
        assert not tx.exists()

    # Case 3: Corrupt journal header magic still fails closed.
    tx.mkdir(mode=0o700)
    (tx / "journal").write_bytes(b"XX\x99\x00" + bytes(48))
    with pytest.raises(StoreIntegrityError, match="unknown Store recovery journal"):
        EmbeddedStore(tmp_path, session=_session())
    (tx / "journal").unlink()
    tx.rmdir()


def test_torn_uncommitted_artifacts_and_bindings_do_not_poison_retries(
    tmp_path: Path,
) -> None:
    """Interrupted writes leaving torn uncommitted files or .stage files must not poison retries."""
    with EmbeddedStore(tmp_path, session=_session()) as store:
        first = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"first",
            descriptor=b"desc-first/1",
            payload=b"first-committed-payload",
            expected_generation=0,
        )
        assert first.code is StoreResultCode.COMMITTED
        retry_binding = store._binding_id(b"test.domain/1", b"retry-target")

    payload = b"retry-target-payload" * 4000  # multi-chunk payload (> 64 KiB)
    chunk0 = payload[:65536]
    chunk0_digest = hashlib.sha256(chunk0).hexdigest()
    desc = b"desc-retry/1"
    desc_digest = hashlib.sha256(desc).hexdigest()

    # Simulate pre-commit torn/0-byte uncommitted chunk, descriptor, binding, and leftover .stage files.
    (tmp_path / "chunks" / f"{chunk0_digest}.chunk").write_bytes(b"torn")
    (tmp_path / "descriptors" / f"{desc_digest}.desc").write_bytes(b"")
    (tmp_path / "bindings" / f"{retry_binding.hex()}.bind").write_bytes(b"MB\x01")
    (tmp_path / "chunks" / ".orphan.1234.5678.stage").write_bytes(b"partial-stage")
    (tmp_path / ".head.1234.5678.stage").write_bytes(b"MH\x01")

    with EmbeddedStore(tmp_path, session=_session()) as reopened:
        assert not (tmp_path / "chunks" / ".orphan.1234.5678.stage").exists()
        assert not (tmp_path / ".head.1234.5678.stage").exists()
        second = reopened.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"retry-target",
            descriptor=desc,
            payload=payload,
            expected_generation=1,
        )
        assert second.code is StoreResultCode.COMMITTED
        assert reopened.get_bound_object(b"test.domain/1", b"retry-target").payload == payload
        assert reopened.verify()["ok"] is True

        # Conversely, corrupting a COMMITTED chunk must still fail closed on write and verify.
        committed_chunk = tmp_path / "chunks" / f"{hashlib.sha256(b'first-committed-payload').hexdigest()}.chunk"
        committed_chunk.write_bytes(b"corrupted-committed-chunk")
        with pytest.raises(StoreIntegrityError):
            reopened.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=b"shares-corrupted-chunk",
                descriptor=b"desc-other/1",
                payload=b"first-committed-payload",
                expected_generation=2,
            )


@pytest.mark.parametrize("failpoint", ALL_TRANSACTION_FAILPOINTS)
def test_same_instance_retry_after_interrupted_transaction_recovers_automatically(
    tmp_path: Path, failpoint: str
) -> None:
    """A resident EmbeddedStore instance must recover pending staging state on its next write."""
    tripped = False

    def inject_once(name: str) -> None:
        nonlocal tripped
        if not tripped and name == failpoint:
            tripped = True
            raise CrashInjected(name)

    with EmbeddedStore(tmp_path, session=_session(), failpoint=inject_once) as store:
        with pytest.raises(CrashInjected):
            store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=b"resident-retry",
                descriptor=b"test-descriptor/1",
                payload=b"resident-payload",
                expected_generation=0,
            )
        # Retry on the SAME store instance without reopening.
        result = store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"resident-retry",
            descriptor=b"test-descriptor/1",
            payload=b"resident-payload",
            expected_generation=store.current_generation,
        )
        assert result.code in {StoreResultCode.COMMITTED, StoreResultCode.DUPLICATE}
        assert store.current_generation == 1
        assert store.get_bound_object(b"test.domain/1", b"resident-retry").payload == b"resident-payload"
        assert list((tmp_path / "staging").iterdir()) == []
        assert store.verify()["ok"] is True


def test_missing_head_during_staged_transaction_recovers_nonzero_generation(
    tmp_path: Path,
) -> None:
    """When head is missing during a non-zero generation transaction, _initialize_files must not reset head to 0."""
    with EmbeddedStore(tmp_path, session=_session()) as store:
        for gen in range(3):
            res = store.put_bound_object(
                domain_schema=b"test.domain/1",
                domain_identity=f"obj-{gen}".encode(),
                descriptor=b"desc/1",
                payload=f"payload-{gen}".encode(),
                expected_generation=gen,
            )
            assert res.committed

    def stop_after_gen_pub(name: str) -> None:
        if name == "after_generation_publication":
            raise CrashInjected(name)

    with (
        pytest.raises(CrashInjected),
        EmbeddedStore(tmp_path, session=_session(), failpoint=stop_after_gen_pub) as store,
    ):
        store.put_bound_object(
            domain_schema=b"test.domain/1",
            domain_identity=b"obj-3",
            descriptor=b"desc/1",
            payload=b"payload-3",
            expected_generation=3,
        )

    # Simulate head missing right before head replacement while transaction 3->4 is valid in staging.
    (tmp_path / "head").unlink()
    with EmbeddedStore(tmp_path, session=_session()) as recovered:
        assert recovered.recovery_result is StoreResultCode.RECOVERED_NEW
        assert recovered.current_generation == 4
        assert len(recovered.current_objects()) == 4
        assert recovered.verify()["ok"] is True


def test_checkpoint_boundary_fault_points_recover_and_advance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mncs_store import embedded as embedded_module

    monkeypatch.setattr(embedded_module, "GENERATION_CHECKPOINT_INTERVAL", 4)
    with EmbeddedStore(tmp_path, session=_session()) as store:
        for gen in range(3):
            assert store.put_bound_object(
                domain_schema=b"checkpoint/1",
                domain_identity=f"item-{gen}".encode(),
                descriptor=b"desc/1",
                payload=f"data-{gen}".encode(),
                expected_generation=gen,
            ).committed

    for failpoint in (
        "after_staged_generation_write",
        "after_generation_publication",
        "after_head_replace_before_directory_sync",
        "after_journal_unlink_before_rmdir",
    ):
        tripped = False

        def inject_once(name: str, target: str = failpoint) -> None:
            nonlocal tripped
            if not tripped and name == target:
                tripped = True
                raise CrashInjected(name)

        with (
            pytest.raises(CrashInjected),
            EmbeddedStore(tmp_path, session=_session(), failpoint=inject_once) as store,
        ):
            store.put_bound_object(
                domain_schema=b"checkpoint/1",
                domain_identity=f"checkpoint-{failpoint}".encode(),
                descriptor=b"desc/1",
                payload=f"payload-{failpoint}".encode(),
                expected_generation=store.current_generation,
            )

        with EmbeddedStore(tmp_path, session=_session()) as recovered:
            assert recovered.verify()["ok"] is True
            if recovered.current_generation == 3:
                assert recovered.put_bound_object(
                    domain_schema=b"checkpoint/1",
                    domain_identity=f"checkpoint-{failpoint}".encode(),
                    descriptor=b"desc/1",
                    payload=f"payload-{failpoint}".encode(),
                    expected_generation=3,
                ).committed
            assert (tmp_path / "generations" / f"{4:016x}").read_bytes()[:2] == b"MG"


@pytest.mark.parametrize(
    "failpoint",
    [
        "after_staged_generation_write",
        "before_generation_publication",
        "after_generation_publication",
        "after_head_replace_before_directory_sync",
        "after_journal_unlink_before_rmdir",
    ],
)
def test_abrupt_subprocess_kill_across_transaction_lifecycle(
    tmp_path: Path, failpoint: str
) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        assert store.put_bound_object(
            domain_schema=b"crash.subprocess/1",
            domain_identity=b"seed",
            descriptor=b"crash-descriptor/1",
            payload=b"seed-payload",
            expected_generation=0,
        ).committed

    proc = subprocess.run(
        _worker_command("crash", str(tmp_path), failpoint, f"killed-{failpoint}"),
        env=_worker_env(), timeout=30,
    )
    assert proc.returncode == 137

    with EmbeddedStore(tmp_path, session=_session()) as recovered:
        assert recovered.current_generation in {1, 2}
        assert list((tmp_path / "staging").iterdir()) == []
        assert recovered.verify()["ok"] is True
        next_commit = recovered.put_bound_object(
            domain_schema=b"crash.subprocess/1",
            domain_identity=b"post-kill",
            descriptor=b"crash-descriptor/1",
            payload=b"post-kill-payload",
            expected_generation=recovered.current_generation,
        )
        assert next_commit.code is StoreResultCode.COMMITTED
        assert recovered.verify()["ok"] is True


def test_get_bound_objects_batches_unindexed_and_preserves_order_and_errors(tmp_path: Path) -> None:
    batch_calls: list[int] = []

    class BatchCapableSession(SemanticSessionDouble):
        def call_batch(self, calls: list[dict[str, object]]) -> list[dict[str, object]]:
            batch_calls.append(len(calls))
            results: list[dict[str, object]] = []
            for call in calls:
                seq = call["args"][0]["sequence"]["values"]
                payload = bytes(item["byte"]["value"] for item in seq)
                digest = self.sha256(payload)
                results.append(
                    {
                        "status": "returned",
                        "returned": [
                            {"sequence": {"values": [{"byte": {"value": b}} for b in digest]}}
                        ],
                    }
                )
            return results

    with EmbeddedStore(tmp_path, session=BatchCapableSession()) as store:
        assert store.get_bound_objects([]) == []
        for idx in range(5):
            assert store.put_bound_object(
                domain_schema=b"batch.domain/1",
                domain_identity=f"item-{idx}".encode(),
                descriptor=b"test-descriptor/1",
                payload=f"payload-{idx}".encode(),
                expected_generation=idx,
            ).committed

    with EmbeddedStore(tmp_path, session=BatchCapableSession(), read_only=True) as reader:
        requested = [
            (b"batch.domain/1", b"item-3"),
            (b"batch.domain/1", b"item-0"),
            (b"batch.domain/1", b"item-3"),
            (b"batch.domain/1", b"item-4"),
        ]
        objs = reader.get_bound_objects(requested)
        assert [obj.domain_identity for obj in objs] == [b"item-3", b"item-0", b"item-3", b"item-4"]
        assert [obj.payload for obj in objs] == [b"payload-3", b"payload-0", b"payload-3", b"payload-4"]
        # Unindexed batch deduplicates unique keys and computes their binding IDs in one batch.
        assert batch_calls == [3]

        # Repeated queries hit the bounded binding-id cache without issuing another call_batch.
        again = reader.get_bound_objects(requested)
        assert [obj.payload for obj in again] == [b"payload-3", b"payload-0", b"payload-3", b"payload-4"]
        assert batch_calls == [3]

        # Missing object fails atomically with the exact current-binding denial.
        with pytest.raises(StoreError, match="not current") as exc_info:
            reader.get_bound_objects([(b"batch.domain/1", b"item-0"), (b"batch.domain/1", b"missing")])
        assert exc_info.value.code is StoreResultCode.DENIED


def test_get_bound_objects_uses_domain_index_and_detects_corruption(tmp_path: Path) -> None:
    session = _session()
    with EmbeddedStore(tmp_path, session=session) as store:
        for idx in range(6):
            schema = b"schema.a/1" if idx % 2 == 0 else b"schema.b/1"
            assert store.put_bound_object(
                domain_schema=schema,
                domain_identity=f"obj-{idx}".encode(),
                descriptor=b"test-descriptor/1",
                payload=f"body-{idx}".encode(),
                expected_generation=idx,
            ).committed

    read_session = _session()
    with EmbeddedStore(tmp_path, session=read_session, read_only=True) as reader:
        bindings = reader.domain_bindings_at(reader.current_generation)
        assert len(bindings) == 6
        sha_calls = 0
        binding_id_calls = 0
        orig_sha = read_session.sha256
        orig_binding_id = reader._binding_id

        def count_sha(payload: bytes) -> bytes:
            nonlocal sha_calls
            sha_calls += 1
            return orig_sha(payload)

        def count_binding_id(schema: bytes, identity: bytes) -> bytes:
            nonlocal binding_id_calls
            binding_id_calls += 1
            return orig_binding_id(schema, identity)

        read_session.sha256 = count_sha  # type: ignore[method-assign]
        read_session.sha256_buffer = orig_sha  # type: ignore[attr-defined]
        reader._binding_id = count_binding_id  # type: ignore[method-assign]
        batch = reader.get_bound_objects([(b"schema.a/1", b"obj-0"), (b"schema.b/1", b"obj-3")])
        assert [o.payload for o in batch] == [b"body-0", b"body-3"]
        single = reader.get_bound_object(b"schema.a/1", b"obj-4")
        assert single.payload == b"body-4"
        assert binding_id_calls == 0
        assert sha_calls == 0

        found_b = reader.find_bound_objects(b"schema.b/1")
        assert [o.domain_identity for o in found_b] == [b"obj-1", b"obj-3", b"obj-5"]

    # Corrupt one chunk on disk -> get_bound_objects must fail with StoreIntegrityError.
    chunk_file = next((tmp_path / "chunks").iterdir())
    chunk_file.write_bytes(b"corrupt")
    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reader:
        with pytest.raises(StoreIntegrityError):
            reader.get_bound_objects(
                [(b"schema.a/1", f"obj-{i}".encode()) for i in (0, 2, 4)]
                + [(b"schema.b/1", f"obj-{i}".encode()) for i in (1, 3, 5)]
            )


def test_get_bound_objects_preserves_binding_tamper_detection_and_bounded_cache(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as store:
        store.put_bound_object(
            domain_schema=b"tamper/1",
            domain_identity=b"target",
            descriptor=b"test-descriptor/1",
            payload=b"payload",
            expected_generation=0,
        )
        # Re-write the existing binding file's domain_identity in place without changing header length.
        bid = store._binding_id(b"tamper/1", b"target")
        bpath = store._binding_path(bid)
        bpath.write_bytes(bpath.read_bytes().replace(b"target", b"forged"))

    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reader:
        # Even after building domain_bindings_at, requesting original key must detect tamper, not report missing.
        reader.domain_bindings_at(reader.current_generation)
        with pytest.raises(StoreIntegrityError):
            reader.get_bound_objects([(b"tamper/1", b"target")])
        with pytest.raises(StoreIntegrityError):
            reader.get_bound_object(b"tamper/1", b"target")


def test_get_bound_objects_pins_single_generation_across_concurrent_publish(tmp_path: Path) -> None:
    with EmbeddedStore(tmp_path, session=_session()) as writer:
        writer.put_bound_object(
            domain_schema=b"pin/1",
            domain_identity=b"k1",
            descriptor=b"test-descriptor/1",
            payload=b"v1",
            expected_generation=0,
        )
        writer.put_bound_object(
            domain_schema=b"pin/1",
            domain_identity=b"k2",
            descriptor=b"test-descriptor/1",
            payload=b"v2",
            expected_generation=1,
        )

        with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reader:
            reader.domain_bindings_at(reader.current_generation)
            # External writer commits k3 at gen 3 AFTER reader cached gen 2 index.
            writer.put_bound_object(
                domain_schema=b"pin/1",
                domain_identity=b"k3",
                descriptor=b"test-descriptor/1",
                payload=b"v3",
                expected_generation=2,
            )
            # Reader observes gen 3 atomically via incremental index / lookup.
            objs = reader.get_bound_objects([(b"pin/1", b"k1"), (b"pin/1", b"k3")])
            assert [o.payload for o in objs] == [b"v1", b"v3"]
            assert [o.generation for o in objs] == [3, 3]


def test_binding_id_cache_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mncs_store import embedded as embedded_module

    monkeypatch.setattr(embedded_module, "_BINDING_ID_CACHE_MAX", 4)
    with EmbeddedStore(tmp_path, session=_session()) as store:
        for i in range(6):
            store._binding_id(b"bound/1", f"k-{i}".encode())
        assert len(store._binding_id_cache) == 4


def test_environment_sized_generation_reuses_parts_and_evicts_at_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full entry's repeated reads must not decode the same large head."""
    from mncs_store import embedded

    with EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as store:
        # Repeat an immutable entry reference to exercise accounting without
        # allocating a production-sized Store in the unit suite.
        item = embedded._Entry(b"x" * 12, b"a" * 32, b"b" * 32, b"c" * 32, 0, 1)
        entries = [item] * 195737
        store._cache_generation_parts(7, entries, (), ())
        entries.clear()
        first, _, _ = store._read_generation_parts(7)
        assert len(first) == 195737
        first.clear()
        assert len(store._read_generation_parts(7)[0]) == 195737
        assert store._generation_parts_cache_generation == 7
        # An extension across the cap must drop the derived cache. A fresh
        # load above the same bound must also leave no resident generation.
        monkeypatch.setattr(embedded, "GENERATION_PARTS_CACHE_MAX_BYTES",
                            embedded.GENERATION_HEADER.size + 195737 * embedded.GENERATION_ENTRY.size)
        store._extend_generation_parts_cache(7, 8, [item], (), ())
        assert store._generation_parts_cache is None
        store._cache_generation_parts(8, [item] * 195738, (), ())
        assert store._generation_parts_cache_generation is None
        assert store._generation_parts_cache is None


def test_recovery_filters_stage_names_before_metadata_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as store:
        chunks = tmp_path / "chunks"
        ordinary = chunks / "live.chunk"
        other = chunks / "generation.stage"
        hidden = chunks / ".keep"
        staged = chunks / ".orphan.stage"
        directory = chunks / ".keep.stage"
        directory.mkdir()
        for path in (ordinary, other, hidden, staged):
            path.write_bytes(b"test")
        original = Path.is_file

        def guarded(path: Path) -> bool:
            assert path not in (ordinary, other, hidden), "unrelated metadata probe"
            return original(path)

        monkeypatch.setattr(Path, "is_file", guarded)
        store._sweep_stage_files()
        assert not staged.exists()
        assert directory.is_dir()
        for path in (ordinary, other, hidden):
            assert path.read_bytes() == b"test"


def _companion_fixture(path: Path) -> EmbeddedStore:
    with EmbeddedStore(path, session=_session()) as writer:
        writer.put_bound_object(domain_schema=b"companion", domain_identity=b"target",
                                descriptor=b"test", payload=b"first", expected_generation=0)
    owner = EmbeddedStore(path, session=_session(), read_only=True)
    assert owner.domain_bindings_at(1) == ((b"companion", b"target"),)
    return owner


def test_companion_validates_again_without_rebuilding_and_keeps_reader_isolated(tmp_path, monkeypatch):
    with _companion_fixture(tmp_path) as owner:
        seen = []
        read = EmbeddedStore._read_binding

        def observed(store, *args, **kwargs):
            seen.append(store)
            return read(store, *args, **kwargs)

        monkeypatch.setattr(EmbeddedStore, "_read_binding", observed)
        writer, generation = owner.open_writable_companion()
        with writer:
            assert generation == 1 and seen == [writer]
            assert writer.session is owner.session and not writer.read_only and owner.read_only
            assert writer.domain_bindings_at(1) == owner.domain_bindings_at(1)
            assert seen == [writer]
            writer.put_bound_object(domain_schema=b"companion", domain_identity=b"second",
                                    descriptor=b"test", payload=b"more", expected_generation=1)
            assert len(writer.domain_bindings_at(2)) == 2
            assert len(owner.domain_bindings_at(1)) == 1
            assert owner.domain_bindings_at(1) == ((b"companion", b"target"),)
            assert len(owner._domain_entries_by_key) == 1
        assert owner.get_bound_object(b"companion", b"target").payload == b"first"


def test_companion_drops_hint_on_concurrent_publication(tmp_path):
    with _companion_fixture(tmp_path) as owner:
        with EmbeddedStore(tmp_path, session=_session()) as other:
            other.put_bound_object(domain_schema=b"companion", domain_identity=b"second",
                                   descriptor=b"test", payload=b"more", expected_generation=1)
        writer, generation = owner.open_writable_companion()
        with writer:
            assert generation is None
            assert len(writer.domain_bindings_at(2)) == 2


@pytest.mark.parametrize("damage", ["identity", "generation", "truncated", "missing"])
def test_companion_rejects_changed_binding(tmp_path, damage):
    with _companion_fixture(tmp_path) as owner:
        path = next((tmp_path / "bindings").glob("*.bind"))
        raw = path.read_bytes()
        if damage == "missing":
            path.unlink()
        elif damage == "identity":
            path.write_bytes(raw.replace(b"target", b"forged"))
        elif damage == "generation":
            path.write_bytes(raw[:-8] + bytes(8))
        else:
            path.write_bytes(raw[:-1])
        with pytest.raises((StoreIntegrityError, FileNotFoundError)):
            owner.open_writable_companion()


def test_companion_refuses_replaced_store_and_invalid_lifetime(tmp_path):
    with _companion_fixture(tmp_path) as owner:
        meta = tmp_path / "meta"
        if os.name == "nt":
            # The lifetime handle denies FILE_SHARE_DELETE on Windows.
            with pytest.raises(PermissionError) as refused:
                meta.rename(tmp_path / "old-meta")
            assert refused.value.winerror == 32
            assert meta.is_file() and not (tmp_path / "old-meta").exists()
        else:
            meta.rename(tmp_path / "old-meta")
            meta.write_bytes((tmp_path / "old-meta").read_bytes())
            with pytest.raises(StoreError):
                owner.open_writable_companion()
    with pytest.raises(StoreError):
        owner.open_writable_companion()
    with EmbeddedStore(tmp_path, session=_session()) as writer:
        with pytest.raises(StoreError):
            writer.open_writable_companion()


def test_companion_does_not_transfer_payload_verification(tmp_path):
    with _companion_fixture(tmp_path) as owner:
        next((tmp_path / "chunks").iterdir()).write_bytes(b"corrupt")
        writer, generation = owner.open_writable_companion()
        with writer:
            assert generation == 1
            with pytest.raises(StoreIntegrityError):
                writer.get_bound_object(b"companion", b"target")


def test_companion_checks_generation_even_when_head_number_matches(tmp_path):
    with _companion_fixture(tmp_path) as owner:
        generation = tmp_path / "generations" / f"{1:016x}"
        raw = generation.read_bytes()
        content = owner._domain_index[0][0].content_id
        assert content in raw
        generation.write_bytes(raw.replace(content, bytes(len(content))))
        with pytest.raises(StoreIntegrityError):
            owner.open_writable_companion()


def test_companion_without_cold_index_still_recovers_and_loads_normally(tmp_path):
    with _companion_fixture(tmp_path):
        pass
    with EmbeddedStore(tmp_path, session=_session(), read_only=True) as owner:
        stale = tmp_path / "staging" / ".interrupted.stage"
        stale.write_bytes(b"discard")
        writer, generation = owner.open_writable_companion()
        with writer:
            assert generation is None and not stale.exists()
            assert writer.domain_bindings_at(1) == ((b"companion", b"target"),)


def test_default_reader_admits_only_on_semantic_demand(tmp_path, monkeypatch):
    import mncs_store.embedded as embedded

    _commit(tmp_path, b"one", b"payload")
    opened = []
    monkeypatch.setattr(EmbeddedStore, "_explicit_runtime", staticmethod(lambda: False))

    class Admission(SemanticSessionDouble):
        sha256_buffer = staticmethod(embedded.StoreSession.sha256_buffer)

        def __init__(self, **kwargs):
            super().__init__()
            opened.append(self)

    monkeypatch.setattr(embedded, "StoreSession", Admission)
    with EmbeddedStore(tmp_path, read_only=True) as reader:
        assert reader.domain_bindings_at(1) == ((b"test.domain/1", b"one"),)
        assert reader.get_bound_object(b"test.domain/1", b"one").payload == b"payload"
        assert not opened
    assert not opened and not reader._domain_index
    assert reader._generation_parts_cache is None
    with pytest.raises(StoreError):
        _ = reader.session
    with EmbeddedStore(tmp_path, read_only=True) as reader:
        assert reader.provenance["backend"] == Admission.backend
        assert reader.session is opened[0]
        assert len(opened) == 1


def test_reader_does_not_adopt_late_runtime_or_ignore_explicit_artifact(tmp_path, monkeypatch):
    _commit(tmp_path, b"one", b"payload")
    selected = False
    monkeypatch.setattr(EmbeddedStore, "_explicit_runtime", staticmethod(lambda: selected))
    with EmbeddedStore(tmp_path, read_only=True) as reader:
        selected = True
        with pytest.raises(StoreError, match="runtime changed"):
            _ = reader.session
    monkeypatch.setenv("MNCS_STORE_ARTIFACT", str(tmp_path / "absent"))
    with pytest.raises(StoreError):
        EmbeddedStore(tmp_path, read_only=True)


def test_generation_row_preserves_wire_fields_and_rejects_truncation():
    from mncs_store.embedded import GENERATION_ENTRY, _Entry

    fields = (b"a"*12, b"b"*32, b"c"*32, b"d"*32, 2**63 + 1, 2**64 - 1)
    encoded = GENERATION_ENTRY.pack(*fields)
    row = _Entry.from_record(b"prefix" + encoded, 6)
    assert row == _Entry(*fields)
    assert (row.logical_id, row.binding_id, row.representation_root,
            row.content_id, row.total_length, row.ordinal) == fields
    with pytest.raises(StoreIntegrityError):
        _Entry.from_record(encoded[:-1], 0)
    with pytest.raises(StoreIntegrityError):
        _Entry(b"short", *fields[1:])


def test_platform_guard_excludes_maintenance_and_releases(tmp_path):
    _commit(tmp_path, b"one", b"data")
    with EmbeddedStore(tmp_path, read_only=True, session=_session()) as first:
        with EmbeddedStore(tmp_path, read_only=True, session=_session()):
            with pytest.raises(StoreError, match="busy"):
                EmbeddedStore(tmp_path, maintenance=True, session=_session())
        assert first.current_generation == 1
    with EmbeddedStore(tmp_path, maintenance=True, session=_session()):
        with pytest.raises(StoreError, match="busy"):
            EmbeddedStore(tmp_path, read_only=True, session=_session())

if __name__ == "__main__":
    if sys.argv[1] == "race":
        index = int(sys.argv[3])
        print(_commit(Path(sys.argv[2]), f"race-{index}".encode(), bytes([index]) * 97))
    elif sys.argv[1] == "crash":
        _abrupt_kill_worker(*sys.argv[2:])
    else:
        raise SystemExit("unknown Store test worker")


def test_reader_advance_retains_revalidatable_stamps_and_shares_only_base(tmp_path):
    with _companion_fixture(tmp_path) as reader:
        with EmbeddedStore(tmp_path, session=_session()) as other:
            other.put_bound_object(domain_schema=b"companion", domain_identity=b"second",
                                    descriptor=b"test", payload=b"two", expected_generation=1)
        assert len(reader.domain_bindings_at(2)) == 2
        writer, generation = reader.open_writable_companion()
        with writer:
            assert generation == 2
            assert writer._domain_entries_by_key.slots is reader._domain_entries_by_key.slots
            writer.put_bound_object(domain_schema=b"companion", domain_identity=b"third",
                                    descriptor=b"test", payload=b"three", expected_generation=2)
            assert writer._domain_entries_by_key.slots is not reader._domain_entries_by_key.slots
            assert (b"companion", b"third") not in reader._domain_entries_by_key
            assert len(reader.domain_bindings_at(2)) == 2
            assert len(reader.domain_bindings_at(3)) == 3
            assert writer.get_bound_object(b"companion", b"target").payload == b"first"


def test_large_batch_refreshes_resident_directory_on_head_race(tmp_path, monkeypatch):
    schema = b"race/1"
    pairs = [(schema, str(i).encode()) for i in range(65)]
    with EmbeddedStore(tmp_path, session=_session()) as writer:
        writer.put_bound_objects(
            [BoundObjectInput(s, k, b"v", k) for s, k in pairs[:-1]],
            expected_generation=0)
        with EmbeddedStore(tmp_path, session=_session(), read_only=True) as reader:
            assert len(reader.domain_bindings_at(1)) == 64
            writer.put_bound_object(domain_schema=schema, domain_identity=b"64",
                                    descriptor=b"v", payload=b"64", expected_generation=1)
            monkeypatch.setattr(reader, "_binding_ids",
                                lambda _: pytest.fail("rehashing existing directory"))
            selected = [pairs[-1], *pairs[::-1]]
            result = reader.get_bound_objects(selected)
            assert [item.payload for item in result] == [key for _, key in selected]
            assert reader._domain_index_generation == 2
            record = reader._domain_entries_by_key[pairs[0]]
            reader._binding_path(record.binding_id).write_bytes(b"torn")
            with pytest.raises(StoreIntegrityError):
                reader.get_bound_objects(selected)


def test_bounded_domain_lookup_collision_fork_and_scan(monkeypatch):
    from mncs_store import embedded
    monkeypatch.setattr(embedded, "hash", lambda key: 3, raising=False)
    monkeypatch.setattr(embedded._DomainLookup, "MAX_SLOTS", 8)
    rows = [(i, b"s", bytes([i])) for i in range(9)]
    base = embedded._DomainLookup(rows[:5])
    assert len(base.slots) == 8
    assert base.select([r[1:] for r in rows]) == {r[1:]: r[0] for r in rows[:5]}
    writer = base.fork(base.rows.copy())
    writer.extend(rows[5:6])
    assert writer.slots is None and len(base.slots) == 8
    writer.extend(rows[6:])
    assert writer.select([r[1:] for r in rows]) == {r[1:]: r[0] for r in rows}
    assert writer.get((b"s", b"absent")) is None
    assert rows[5][1:] not in base
    for n in (3, 8):
        with pytest.raises(StoreIntegrityError, match="repeats a domain binding"):
            embedded._DomainLookup(rows[:n] + [rows[0]])


def test_batch_delta_skips_full_diff_and_rejects_logical_collision(tmp_path, monkeypatch):
    with EmbeddedStore(tmp_path, session=_session(), verify_on_open=False) as store:
        def item(k):
            return BoundObjectInput(b"s", k, b"d", k)
        monkeypatch.setattr(store, "_generation_publication_bytes",
                            lambda *args: pytest.fail("diffing entire append-only parent"))
        first = store.put_bound_objects([item(b"a"), item(b"b")], expected_generation=0)
        store.put_bound_objects([item(b"c")], expected_generation=1)
        monkeypatch.setattr(store, "_logical_id", lambda _: first.commits[0].logical_id)
        with pytest.raises(StoreIntegrityError, match="repeats a logical object"):
            store.put_bound_objects([item(b"d")], expected_generation=2)
        assert store.current_generation == 2
    with EmbeddedStore(tmp_path, session=_session()) as store:
        assert [v.payload for v in store.find_bound_objects(b"s")] == [b"a", b"b", b"c"]


def test_retired_reader_releases_directory_without_closing_vm_or_snapshot(tmp_path):
    with _companion_fixture(tmp_path) as owner:
        expected = owner.domain_bindings_at(1)
        writer, proof = owner.open_writable_companion()
        with writer:
            assert proof == 1
            with pytest.raises(StoreError):
                owner.release_companion_reader(writer)
            with pytest.raises(StoreError):
                writer.release_companion_reader(writer)
            with EmbeddedStore(tmp_path, session=_session(), read_only=True) as other:
                with pytest.raises(StoreError):
                    writer.release_companion_reader(other)
            writer.release_companion_reader(owner)
            assert not owner._domain_index and owner._generation_parts_cache is None
            assert owner._lifetime_lock_fd is not None and owner.session is writer.session
            assert writer.get_bound_object(*expected[0]).payload == b"first"
            writer.put_bound_object(domain_schema=b"companion", domain_identity=b"second",
                                    descriptor=b"v", payload=b"two", expected_generation=1)
            assert owner.domain_bindings_at(1) == expected
            assert len(writer.domain_bindings_at(2)) == 2
        assert owner.get_bound_object(b"companion", b"second").payload == b"two"


def test_multiple_companions_share_only_revalidated_prefix(tmp_path):
    with _companion_fixture(tmp_path) as owner:
        first, g = owner.open_writable_companion()
        second, h = owner.open_writable_companion()
        with first, second:
            assert g == h == 1
            for writer in (first, second):
                assert writer._domain_index.base is owner._domain_index
                for rows, original in zip(writer._generation_parts_cache,
                                          owner._generation_parts_cache):
                    assert rows.base is original and not rows.tail
            first.release_companion_reader(owner)
            first.put_bound_object(domain_schema=b"companion", domain_identity=b"new",
                                   descriptor=b"v", payload=b"two", expected_generation=1)
            assert first._domain_index[-1][2] == b"new"
            assert len(first._generation_parts_cache[0].tail) == 1
            assert not second._generation_parts_cache[0].tail
            assert second.domain_bindings_at(1) == ((b"companion", b"target"),)
            assert second.domain_bindings_at(2) == first.domain_bindings_at(2)
            assert owner.domain_bindings_at(1) == ((b"companion", b"target"),)
