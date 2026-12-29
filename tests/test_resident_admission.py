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
