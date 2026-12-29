"""Admission and batch transport only. Native behavior is tested separately."""
import json

import pytest

from mncs_store import EmbeddedStore, StoreError
from mncs_store.session import StoreSession


class Library:
    def __init__(self):
        self.closed = []
        self.executed = []

    def mncs_session_open(self, raw, size):
        assert len(raw) == size
        return raw

    def mncs_session_info(self, handle):
        return None

    def mncs_session_close(self, handle):
        self.closed.append(handle)

    def mncs_session_call_batch(self, handle, raw):
        self.executed.append(handle)
        return json.dumps([{} for _ in json.loads(raw)]).encode()

    def mncs_response_text(self, response):
        return response

    def mncs_response_free(self, response):
        pass


@pytest.fixture
def admission(monkeypatch):
    library = Library()

    def compile_input(self):
        self._closure = {"tree": "same"}
        return b"resident" if self._resident else b"full"

    monkeypatch.setattr(StoreSession, "_compile_artifact", compile_input)
    monkeypatch.setattr(StoreSession, "_load_library", lambda self: library)
    monkeypatch.setattr(EmbeddedStore, "_explicit_runtime", staticmethod(lambda: False))
    return library


def test_expand_once_before_whole_batch(admission):
    with StoreSession(_resident=True) as session:
        small = {"module": "store.generation.v1", "function": "cas_decide"}
        broad = {"module": "store.application.v1", "function": "provider_version"}
        session.call_batch([small])
        before = session.artifact_sha256
        session.call_batch([small, broad])
        assert session.artifact_sha256 != before
        session.call_batch([small])
        assert admission.executed == [b"resident", b"full", b"full"]
        assert admission.closed == [b"resident"]
    assert admission.closed == [b"resident", b"full"]


def test_changed_source_refuses_before_execution(admission):
    with StoreSession(_resident=True) as session:
        session._closure = {"tree": "other"}
        with pytest.raises(StoreError, match="inputs changed"):
            session.call("store.plan.v1", "plan_validate", [])
        assert admission.closed == [b"full"]
        assert not admission.executed
        assert session._handle == b"resident"


def test_changed_runtime_refuses_without_admission(admission, monkeypatch):
    with StoreSession(_resident=True) as session:
        monkeypatch.setattr(EmbeddedStore, "_explicit_runtime", staticmethod(lambda: True))
        with pytest.raises(StoreError, match="runtime changed"):
            session.call("store.plan.v1", "plan_validate", [])
        assert not admission.executed and not admission.closed


def test_streamed_compiler_digest(tmp_path):
    import hashlib
    path = tmp_path / "compiler"
    path.write_bytes(b"abc" * 200000)
    assert StoreSession._file_digest(path) == hashlib.sha256(path.read_bytes()).hexdigest()


def test_checkpoint_shares_only_identical_rows():
    from mncs_store.embedded import _Entry

    store = object.__new__(EmbeddedStore)

    def row(i, root=b"r"):
        return _Entry(bytes([i]) * 12, b"b" * 32, root * 32, b"c" * 32, 100, i)

    prior = [row(1), row(2), row(3)]
    disk = [row(1), row(3, b"s")]
    raw = store._generation_bytes(3, disk, [], [])
    observed, _, _ = store._generation_parts_from_bytes(3, raw, prior)
    assert observed == disk
    assert observed[0] is prior[0]
    assert observed[1] != prior[2]


def test_complete_selection_survives_restored_environment(admission, tmp_path, monkeypatch):
    module = tmp_path / "src/store/resident.mncs"
    module.parent.mkdir(parents=True)
    module.touch()
    with monkeypatch.context() as scoped:
        for key in ("MNCS_LANGUAGE_ROOT", "MNCS_STORE_ROOT", "MNCS_BIN", "MNCS_EMBED_LIB"):
            scoped.setenv(key, str(tmp_path))
        scoped.delenv("MNCS_STORE_ARTIFACT", raising=False)
        scoped.setenv("MNCS_PROFILE", "pinned")
        scoped.setenv("UNRELATED", "not an admission input")
        session = StoreSession()
    with session:
        assert session._selection["MNCS_PROFILE"] == "pinned"
        assert "UNRELATED" not in session._selection
        session.call("store.generation.v1", "cas_decide", [])
        session.call("store.application.v1", "provider_version", [])
        assert admission.executed == [b"resident", b"full"]


def test_explicit_input_and_runner_keep_full_session(admission, monkeypatch, tmp_path):
    module = tmp_path / "src/store/resident.mncs"
    module.parent.mkdir(parents=True)
    module.touch()
    for key in ("MNCS_LANGUAGE_ROOT", "MNCS_STORE_ROOT", "MNCS_BIN", "MNCS_EMBED_LIB"):
        monkeypatch.setenv(key, str(tmp_path))
    with StoreSession(command_executor=object()) as s:
        assert not s._resident
    monkeypatch.setenv("MNCS_STORE_ARTIFACT", str(tmp_path / "custom"))
    with StoreSession() as s:
        assert not s._resident and s._selection is None


def test_external_advance_shares_only_matching_rows():
    from mncs_store.embedded import _Entry
    store = object.__new__(EmbeddedStore)
    base = _Entry(b"a"*12, b"b"*32, b"r"*32, b"c"*32, 1, 1)
    addition = _Entry(b"d"*12, b"e"*32, b"f"*32, b"g"*32, 1, 2)
    store._generation_parts_cache = ([base], [], [])
    disk = store._generation_bytes(2, [base, addition], [], [])
    entries, _, _ = store._generation_parts_from_bytes(2, disk)
    assert entries == [base, addition] and entries[0] is base

def test_compact_keys_survive_append_boundary_and_reject_duplicates():
    from mncs_store.embedded import _Entry, _EntryKeys, StoreIntegrityError

    def row(i):
        return _Entry(i.to_bytes(12, "big"), (2049-i).to_bytes(32, "big"),
                      b"r"*32, b"c"*32, 1, i)
    rows = [row(i) for i in range(2049)]
    for field in (_Entry.binding_id.fget, _Entry.logical_id.fget):
        index = _EntryKeys(rows[:1], field)
        for offset in range(1, len(rows), 32):
            index.extend(rows[offset:offset+32])
            assert index.get(field(rows[offset])) is rows[offset]
        assert len(index) == len(rows) and not index.pending
        assert index.get(b"missing") is None
        assert all(index.get(field(item)) is item for item in rows)
        with pytest.raises(StoreIntegrityError, match="repeats"):
            _EntryKeys([rows[0], rows[-1], rows[0]], field)


def test_delta_overlay_preserves_physical_update_and_refuses_rewrite(tmp_path):
    from mncs_store.embedded import _Entry, StoreIntegrityError

    store = object.__new__(EmbeddedStore)
    store.path = tmp_path
    directory = tmp_path / "generations"
    directory.mkdir()

    def row(i, root=b"r", content=b"c"):
        return _Entry(bytes([i])*12, bytes([i])*32, root*32, content*32, 1, i)

    base = store._generation_bytes(1, [row(1), row(3)], [], [])
    (directory / f"{1:016x}").write_bytes(base)
    second = store._generation_delta_bytes(2, 1, [row(2), row(3, b"x")], [], [])
    (directory / f"{2:016x}").write_bytes(second)
    third = store._generation_delta_bytes(3, 2, [row(2, b"y")], [], [])
    assert store._generation_parts_from_bytes(3, third)[0] == [
        row(1), row(2, b"y"), row(3, b"x")]
    for i in (2, 3):
        bad = store._generation_delta_bytes(3, 2, [row(i, content=b"d")], [], [])
        with pytest.raises(StoreIntegrityError, match="rewrote"):
            store._generation_parts_from_bytes(3, bad)


def test_intent_probe_requires_selected_sources_and_refuses_mixed_batches(
    admission, monkeypatch, tmp_path
):
    for key in ("MNCS_LANGUAGE_ROOT", "MNCS_STORE_ROOT", "MNCS_BIN", "MNCS_EMBED_LIB"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.delenv("MNCS_STORE_ARTIFACT", raising=False)
    with StoreSession(_intent_probe=True) as session:
        probe = {"module": "store.intent.v1", "function": "default_intent"}
        other = {"module": "store.generation.v1", "function": "cas_decide"}
        with pytest.raises(StoreError, match="cannot serve"):
            session.call_batch([probe, other])
        assert not admission.executed
        session.call_batch([probe])
        assert len(admission.executed) == 1
    monkeypatch.delenv("MNCS_EMBED_LIB")
    with pytest.raises(StoreError, match="pinned runtime"):
        StoreSession(_intent_probe=True)


def test_default_writer_admits_small_then_expands_before_broad_call(admission, tmp_path, monkeypatch):
    monkeypatch.setattr(EmbeddedStore, "_recover", lambda self: None)
    with EmbeddedStore(tmp_path, verify_on_open=False) as writer:
        writer.session.call("store.generation.v1", "cas_decide", [])
        assert admission.executed == [b"resident"]
        writer.session.call("store.application.v1", "provider_version", [])
        assert admission.executed == [b"resident", b"full"]
    assert admission.closed == [b"resident", b"full"]
