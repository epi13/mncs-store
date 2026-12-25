"""Tests for native store.projection.v1 session wiring and incremental commit_delta feed."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from mncs_store.embedded import EmbeddedStore
from mncs_store.errors import StoreError


def test_native_projection_encode_validate_and_is_current(tmp_path: Path) -> None:
    store = EmbeddedStore(tmp_path / "store")
    try:
        proj_id = hashlib.sha256(b"proj:demo").digest()
        ev_id = hashlib.sha256(b"ev:demo:g1").digest()

        current_raw = store.make_projection_state(
            projection=proj_id,
            canonical_generation=1,
            observed_generation=1,
            verification=1,
            status=0,
            evidence=ev_id,
        )
        assert len(current_raw) == 132
        assert current_raw[:4] == b"PJ\x01\x00"
        assert store.session.validate_projection(current_raw) == 0
        assert store.session.projection_is_current(current_raw) is True

        stale_raw = store.make_projection_state(
            projection=proj_id,
            canonical_generation=2,
            observed_generation=1,
            verification=1,
            status=1,
            evidence=ev_id,
        )
        assert store.session.validate_projection(stale_raw) == 0
        assert store.session.projection_is_current(stale_raw) is False

        # Reject zero projection identity natively
        with pytest.raises(StoreError):
            store.make_projection_state(
                projection=b"\x00" * 32,
                canonical_generation=1,
                observed_generation=1,
                verification=1,
                status=0,
                evidence=ev_id,
            )
    finally:
        store.close()


def test_commit_delta_and_commits_since_deliver_exact_per_generation_slices(tmp_path: Path) -> None:
    store = EmbeddedStore(tmp_path / "store")
    try:
        rel_type = hashlib.sha256(b"mncs.rel/depends-on").digest()
        prov_dig = hashlib.sha256(b"prov:1").digest()
        src_a = b"aaaaaaaaaaaa"
        tgt_b = b"bbbbbbbbbbbb"
        tgt_c = b"cccccccccccc"

        # Gen 1: add object + 1 MR v2 relation
        rel1 = store.make_relation(
            relation_type=rel_type,
            source=src_a,
            target=tgt_b,
            generation=1,
            provenance=prov_dig,
            ordinal=1,
        )
        r1 = store.put_bound_object(
            domain_schema=b"mncs.test/obj",
            domain_identity=b"obj-1",
            descriptor=b"obj",
            payload=b"payload-1",
            expected_generation=0,
            relations=[rel1],
        )
        assert r1.generation == 1

        # Gen 2: add PJ v1 projection state + 1 new MR v2 relation
        proj_id = hashlib.sha256(b"proj:partition-0").digest()
        ev_id = hashlib.sha256(b"ev:p0:g1").digest()
        rel2 = store.make_relation(
            relation_type=rel_type,
            source=src_a,
            target=tgt_c,
            generation=2,
            provenance=prov_dig,
            ordinal=2,
        )
        pj_raw, gen2, _lid = store.put_projection_state(
            projection=proj_id,
            canonical_generation=2,
            observed_generation=2,
            verification=1,
            status=0,
            evidence=ev_id,
            relations=[rel2],
            expected_generation=1,
        )
        assert gen2 == 2

        deltas = store.commits_since(0)
        assert [d["generation"] for d in deltas] == [1, 2]
        assert deltas[0]["relations"] == [rel1]
        assert deltas[0]["projections"] == []
        assert deltas[1]["relations"] == [rel2]
        assert deltas[1]["projections"] == [pj_raw]

        # Incremental catch-up from gen 1 returns only gen 2
        inc = store.commits_since(1)
        assert [d["generation"] for d in inc] == [2]
        assert store.commits_since(2) == []
    finally:
        store.close()
