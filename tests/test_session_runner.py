from __future__ import annotations

import gc
import hashlib
import json
import pytest
from pathlib import Path
from types import SimpleNamespace

import mncs_store.embedded as embedded_module
import mncs_store.session as session_module
from mncs_store.errors import StoreError
from mncs_store.embedded import EmbeddedStore
from mncs_store.session import (
    STORE_ARTIFACT_COMPILE_TIMEOUT_SECONDS,
    STORE_ARTIFACT_OUTPUT_BYTES,
    StoreSession,
)


def test_stdlib_provider_selection_and_hermetic_discovery(tmp_path):
    language = tmp_path / "mncs-language"
    legacy = language / "library"
    sibling = tmp_path / "mncs-stdlib" / "library"
    legacy.mkdir(parents=True)
    assert session_module._library_roots(language, {}) == [legacy]
    sibling.mkdir(parents=True)
    assert session_module._library_roots(language, {}) == [sibling]
    assert session_module._library_roots(language, {"MNCS_STDLIB_ROOT": ""}) == []
    explicit = tmp_path / "selected" / "library"
    explicit.mkdir(parents=True)
    assert session_module._library_roots(language, {
        "MNCS_STDLIB_ROOT": str(explicit.parent)}) == [explicit]
    with pytest.raises(StoreError, match="selected stdlib"):
        session_module._library_roots(language, {"MNCS_STDLIB_ROOT": str(tmp_path / "missing")})


def test_artifact_cache_binds_actual_stdlib_content(tmp_path):
    store = tmp_path / "store"
    source = store / "src" / "application.mncs"
    source.parent.mkdir(parents=True)
    source.write_text("module store.application;")
    compiler = tmp_path / "mncs"
    compiler.write_bytes(b"compiler")
    library = tmp_path / "mncs-stdlib" / "library"
    library.mkdir(parents=True)
    module = library / "hash.mncs"
    module.write_text("first")
    kwargs = dict(source=source, compiler=compiler, language=tmp_path / "mncs-language",
                  store_root=store, target="mncs-research-bytecode", environment={})
    before, material = StoreSession._artifact_identity_material(**kwargs)
    assert material["source_roots"]["libraries"][0]["root"] == str(library)
    module.write_text("second")
    after, _ = StoreSession._artifact_identity_material(**kwargs)
    assert before != after


def test_sha256_file_uses_host_digest_for_bulk_verification(tmp_path: Path) -> None:
    session = object.__new__(StoreSession)
    payload = bytes((index * 29) % 256 for index in range(128 * 1024))
    path = tmp_path / "payload.bin"
    path.write_bytes(payload)

    def unexpected_mncs_call(*_args, **_kwargs):
        raise AssertionError("bulk SHA-256 must not enter the research-bytecode interpreter")

    session.call = unexpected_mncs_call

    expected = hashlib.sha256(payload).digest()
    assert session.sha256_file(path) == expected
    assert session.sha256(payload) == expected


def test_small_store_identity_uses_native_standard_sha256() -> None:
    payload = bytes(range(56))

    with StoreSession() as session:
        before_native = session.call_count
        assert session.sha256(payload) == hashlib.sha256(payload).digest()
        assert session.call_count > before_native


@pytest.mark.parametrize("length", [0, 1, 55, 56, 63, 64, 65, 127, 128, 1023, 1024])
def test_bounded_digest_is_one_native_call_with_independent_sha_oracle(length) -> None:
    payload = bytes((index * 29) % 256 for index in range(length))
    with StoreSession() as session:
        before_native = session.call_count
        assert session.sha256(payload) == hashlib.sha256(payload).digest()
        assert session.call_count == before_native + 1


def test_large_resident_digest_needs_no_temporary_file(monkeypatch) -> None:
    session = object.__new__(StoreSession)
    def no_temporary_file(*_args, **_kwargs):
        raise AssertionError("resident hashing must not stage disposable filesystem data")
    monkeypatch.setattr(session_module.tempfile, "TemporaryDirectory", no_temporary_file)
    payload = bytes(range(256)) * 5
    assert session.sha256(payload) == hashlib.sha256(payload).digest()


def test_read_side_integrity_keeps_optimized_host_hash_for_resident_buffers(tmp_path) -> None:
    payload = bytes(range(56))
    large_payload = bytes(range(256)) * 5
    with StoreSession() as session, EmbeddedStore(tmp_path, session=session) as store:
        before_native = session.call_count
        assert store._verify_digest(payload) == hashlib.sha256(payload).digest()
        assert store._verify_digest(large_payload) == hashlib.sha256(large_payload).digest()
        assert session.call_count == before_native


def test_store_artifact_compilation_uses_injected_bounded_runner(
    tmp_path: Path, monkeypatch
) -> None:
    store_root = tmp_path / "store"
    source = store_root / "src/store/application.mncs"
    source.parent.mkdir(parents=True)
    source.write_text("module store.application;\n", encoding="utf-8")
    language_root = tmp_path / "language"
    library = language_root / "library/standard.mncs"
    library.parent.mkdir(parents=True)
    library.write_text("module std.standard;\n", encoding="utf-8")
    compiler = language_root / "target/mncs"
    compiler.parent.mkdir(parents=True)
    compiler.write_bytes(b"compiler fixture")
    cache = tmp_path / "artifact-cache"

    monkeypatch.setattr(session_module, "_store_root", lambda: store_root)
    monkeypatch.setattr(session_module, "_language_root", lambda: language_root)
    monkeypatch.setenv("MNCS_BIN", str(compiler))
    monkeypatch.setenv("MNCS_STORE_ARTIFACT_CACHE", str(cache))
    monkeypatch.setattr(StoreSession, "_artifact", None)
    monkeypatch.setattr(StoreSession, "_artifact_key", None)

    calls: list[dict[str, object]] = []

    class Runner:
        @staticmethod
        def execute(command, **kwargs):
            calls.append({"command": list(command), **kwargs})
            output_dir = Path(command[command.index("--output-dir") + 1])
            (output_dir / "backend.json").write_bytes(b"bounded-store-artifact")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    session = object.__new__(StoreSession)
    session._command_executor = Runner()
    artifact = session._compile_artifact()

    assert artifact == b"bounded-store-artifact"
    assert len(calls) == 1
    call = calls[0]
    assert call["cwd"] == store_root
    assert call["timeout"] == STORE_ARTIFACT_COMPILE_TIMEOUT_SECONDS == 300
    assert call["output_cap"] == STORE_ARTIFACT_OUTPUT_BYTES == 128 * 1024 * 1024
    assert call["stderr_cap"] == STORE_ARTIFACT_OUTPUT_BYTES


def test_embedded_store_closes_owned_session_when_collected(
    tmp_path: Path, monkeypatch
) -> None:
    class Session:
        closed = 0
        command_executor: object | None = None

        def close(self) -> None:
            self.closed += 1

    session = Session()
    def create_session(*, command_executor=None):
        session.command_executor = command_executor
        return session

    executor = object()
    monkeypatch.setattr(embedded_module, "StoreSession", create_session)
    monkeypatch.setattr(EmbeddedStore, "_recover", lambda _self: None)

    store = EmbeddedStore(
        tmp_path / "state", command_executor=executor, verify_on_open=False
    )
    assert session.command_executor is executor
    del store
    gc.collect()

    assert session.closed == 1


def test_store_cache_artifact_and_manifest_reads_have_byte_bounds(
    tmp_path: Path, monkeypatch
) -> None:
    cache = tmp_path / "artifact-cache"
    key = "a" * 64
    entry = cache / key
    entry.mkdir(parents=True)
    artifact = b"x" * 17
    (entry / "backend.json").write_bytes(artifact)
    (entry / "manifest.json").write_text(
        json.dumps(
            {
                "schema": "mncs-store-artifact-cache/1",
                "key": key,
                "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MNCS_STORE_ARTIFACT_CACHE", str(cache))
    monkeypatch.setattr(session_module, "STORE_ARTIFACT_MAX_BYTES", 16)
    assert StoreSession._read_cached_artifact(key) is None

    (entry / "backend.json").write_bytes(b"x")
    monkeypatch.setattr(session_module, "STORE_ARTIFACT_MANIFEST_MAX_BYTES", 16)
    assert StoreSession._read_cached_artifact(key) is None


def test_store_artifact_cache_defaults_to_persistent_xdg_cache(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("MNCS_STORE_ARTIFACT_CACHE", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))

    assert StoreSession._artifact_cache_root() == (
        tmp_path / "xdg-cache" / "mncs-store" / "artifacts"
    )


def test_retained_store_call_batch_uses_one_abi_crossing() -> None:
    class Library:
        requests: list[dict[str, object]] = []
        calls = 0

        def mncs_session_call_batch(self, _handle, request_bytes):
            self.calls += 1
            self.requests = json.loads(request_bytes.decode())
            return 1

        @staticmethod
        def mncs_response_text(_response):
            return b'[{"result":1},{"result":2}]'

        @staticmethod
        def mncs_response_free(_response):
            return None

    session = object.__new__(StoreSession)
    session._closed = False
    session._handle = object()
    session._library = Library()
    session.call_count = 0
    session.batch_count = 0
    session.request_transport_bytes = 0
    session.response_transport_bytes = 0
    session.semantic_seconds = 0.0

    results = session.call_batch([
        {"module": "store.example", "function": "one", "args": []},
        {"module": "store.example", "function": "two", "args": [], "step_budget": 32},
    ])

    assert results == [{"result": 1}, {"result": 2}]
    assert session._library.calls == 1
    assert session.call_count == 2
    assert session.batch_count == 1
    assert session._library.requests[1]["step_budget"] == 32


@pytest.mark.parametrize("mode", ["quota", "readonly", "compiler-failure"])
def test_standalone_compile_scratch(tmp_path, monkeypatch, mode):
    """A cache miss needs one private output tree, even if system temp is full."""
    import errno

    store = tmp_path / "store"
    source = store / "src/store/application.mncs"
    source.parent.mkdir(parents=True)
    source.write_text("module store.application;")
    compiler = tmp_path / "mncs"
    compiler.write_bytes(b"fixture")
    cache = tmp_path / "cache"
    if mode == "readonly":
        cache.write_bytes(b"occupied")
    monkeypatch.setattr(session_module, "_store_root", lambda: store)
    monkeypatch.setenv("MNCS_BIN", str(compiler))
    monkeypatch.setenv("MNCS_STORE_ARTIFACT_CACHE", str(cache))
    monkeypatch.setenv("MNCS_STDLIB_ROOT", "")
    monkeypatch.delenv("MNCS_STORE_ARTIFACT", raising=False)
    monkeypatch.setattr(StoreSession, "_artifact", None)
    monkeypatch.setattr(StoreSession, "_artifact_key", None)
    original = session_module.tempfile.TemporaryDirectory
    outputs = []

    def temporary(*args, **kwargs):
        if kwargs.get("dir") is None:
            if mode == "quota":
                raise OSError(errno.EDQUOT, "temporary quota exceeded")
            kwargs["dir"] = tmp_path
        return original(*args, **kwargs)

    def run(command, **options):
        directory = Path(command[command.index("--output-dir") + 1])
        outputs.append(directory)
        assert directory.parent == (tmp_path if mode == "readonly" else cache)
        assert options["timeout"] == STORE_ARTIFACT_COMPILE_TIMEOUT_SECONDS
        (directory / "backend.json").write_bytes(b"new artifact")
        return SimpleNamespace(returncode=int(mode == "compiler-failure"),
                               stderr=b"compile refused", stdout=b"")

    monkeypatch.setattr(session_module.tempfile, "TemporaryDirectory", temporary)
    monkeypatch.setattr(session_module.subprocess, "run", run)
    session = object.__new__(StoreSession)
    session._command_executor = None
    if mode == "compiler-failure":
        with pytest.raises(StoreError, match="compile refused"):
            session._compile_artifact()
        assert not list(cache.glob("*/backend.json"))
    else:
        assert session._compile_artifact() == b"new artifact"
    assert len(outputs) == 1 and not outputs[0].exists()


def test_admission_releases_only_matching_serialized_input(monkeypatch):
    current = bytes(bytearray(b"artifact"))
    older = bytes(bytearray(current))
    monkeypatch.setattr(StoreSession, "_artifact", current)
    monkeypatch.setattr(StoreSession, "_artifact_key", "newer")
    StoreSession._release_input(older)
    assert StoreSession._artifact is current
    assert StoreSession._artifact_key == "newer"
    StoreSession._release_input(current)
    assert StoreSession._artifact is StoreSession._artifact_key is None
