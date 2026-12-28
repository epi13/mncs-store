"""Observable provider transport and authoritative selected runtime contracts."""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mncs_store.session import _language_root

ROOT = Path(__file__).resolve().parents[1]
# Use the selected owning toolchain in linked worktrees as in production;
# a worktree's physical parent is not the family workspace.
LANGUAGE = _language_root().resolve()
SCRIPT = ROOT / "scripts/provider.py"
spec = importlib.util.spec_from_file_location("store_provider", SCRIPT)
provider = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provider)


def invoke(operation, request=None, extra=None, env=None):
    selected = {
        **os.environ,
        "MNCS_STORE_ROOT": str(ROOT),
        "MNCS_LANGUAGE_ROOT": str(LANGUAGE),
        "MNCS_BIN": str(LANGUAGE / "target/release/mncs"),
        "MNCS_EMBED_LIB": str(LANGUAGE / "target/release/libmncs_embed.so"),
        "MNCS_CLI": "/invalid-ambient/compiler",
        "MNCS_STORE_ARTIFACT": "/invalid-ambient/artifact",
        **(env or {}),
    }
    argv = [sys.executable, str(SCRIPT), operation, *(extra or [])]
    if request is not None:
        argv += ["--request", str(request)]
    result = subprocess.run(
        argv,
        cwd="/tmp",
        env=selected,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    return result, json.loads(result.stdout) if result.stdout else None


SELECTED_PAIR = {
    "MNCS_STORE_ROOT": {"repository": "mncs-store", "path": "."},
    "MNCS_LANGUAGE_ROOT": {"repository": "mncs-language", "path": "."},
    "MNCS_EMBED_LIB": {
        "repository": "mncs-language",
        "path": "target/release/libmncs_embed.so",
    },
}


def test_manifest_operations_have_owned_entrypoints_effects_and_selected_toolchains():
    manifest = json.loads((ROOT / ".mncs/project.json").read_text())
    entries = {entry["contract"]: entry for entry in manifest["contracts"]["provides"]}
    for operation in provider.OPERATIONS:
        name = (
            "adaptive-representations"
            if operation == "describe"
            else "adaptive-" + operation
        )
        entry = entries[name]
        assert entry["effects"] == (
            ["write"] if operation in ("admit", "add-representation") else ["read"]
        )
        assert entry["invocation"]["fixed_argv"] == [operation]
        assert entry["invocation"]["path"] == "scripts/provider.py"
        assert entry["invocation"]["toolchain"]["repository"] == "mncs-language"
        assert entry["invocation"]["toolchains"] == SELECTED_PAIR


def test_manifest_tests_select_runtime_and_suppress_ambient_store_artifact():
    manifest = json.loads((ROOT / ".mncs/project.json").read_text())
    for test in manifest["contracts"]["tests"]:
        command = test["command"]
        assert command["toolchain"] == {
            "repository": "mncs-language",
            "path": "target/release/mncs",
        }
        assert command["toolchain_env"] == "MNCS_BIN"
        assert command["toolchains"] == SELECTED_PAIR
        assert command["environment"]["MNCS_STORE_ARTIFACT"] == ""


def test_describe_is_cwd_independent_and_pins_runtime():
    process, result = invoke("describe")
    assert process.returncode == 0
    assert result["selected"]["MNCS_BIN"] == str(LANGUAGE / "target/release/mncs")
    assert "add-representation" in result["result"]["operations"]
    assert result["result"]["plan_authority"] == "proposal provenance, never permission"
    assert result["result"]["satisfied"] == "required fidelity only"


@pytest.mark.parametrize(
    "override,code",
    [
        ({"MNCS_STORE_ROOT": "/tmp/another-store"}, "SELECTED_PROVIDER_MISMATCH"),
        ({"MNCS_BIN": "/tmp/ambient-mncs"}, "SELECTED_TOOLCHAIN_UNAVAILABLE"),
        ({"MNCS_EMBED_LIB": "/tmp/ambient-embed"}, "SELECTED_TOOLCHAIN_UNAVAILABLE"),
        ({"MNCS_LANGUAGE_ROOT": ""}, "PATH_NOT_ABSOLUTE"),
    ],
)
def test_runtime_selection_fails_closed(override, code):
    process, result = invoke("describe", env=override)
    assert process.returncode == 2 and result["diagnostic"]["code"] == code


def test_fixed_operation_cannot_be_overridden():
    process, result = invoke("describe", extra=["admit"])
    assert process.returncode == 2 and result is None


def test_provider_fresh_process_selective_read_and_plan_refusal(tmp_path):
    source = tmp_path / "source"
    first, other = b"A" * 65536, b"B" * 65536
    source.write_bytes(first + other)
    request = tmp_path / "request.json"
    root = tmp_path / "store"
    common = {
        "store": str(root),
        "domain_schema": {"utf8": "provider-contract"},
        "domain_identity": {"utf8": "one"},
    }
    request.write_text(
        json.dumps(
            {
                **common,
                "expected_generation": 0,
                "descriptor": {"utf8": "test"},
                "payload": {"file": str(source)},
                "synopsis": {"utf8": "two regions"},
                "blocks": [
                    {"index": 0, "tag": 1, "start": 0, "length": 65536},
                    {"index": 1, "tag": 2, "start": 65536, "length": 65536},
                ],
            }
        )
    )
    assert invoke("admit", request)[1]["result"]["code"] == "COMMITTED"
    import hashlib

    unrelated = root / "chunks" / (hashlib.sha256(other).hexdigest() + ".chunk")
    unrelated.unlink()
    request.write_text(json.dumps(common))
    result = invoke("inspect-envelope", request)[1]
    assert result["status"] == "ok"
    assert result["metrics"]["retained_calls"] > 0
    assert result["metrics"]["request_transport_bytes"] > 0
    request.write_text(json.dumps({**common, "tag": 1}))
    process, result = invoke(
        "materialize", request, extra=["--artifact-dir", str(tmp_path / "artifacts")]
    )
    assert process.returncode == 0
    assert Path(result["result"]["payload"]["file"]).read_bytes() == first
    request.write_text(json.dumps({**common, "mask": 4}))
    result = invoke("read-blocks", request)[1]
    assert result["diagnostic"]["code"] == "DENIED"
    assert result["diagnostic"]["detail_code"] == "INVALID_BLOCK_MASK"
    request.write_text(json.dumps({**common, "intent": {"fidelity": 9}}))
    assert invoke("select", request)[1]["diagnostic"]["code"] == "MALFORMED_INTENT"


def test_transport_bounds_and_absolute_paths_fail_explicitly(tmp_path):
    with pytest.raises(provider.RequestError, match="absolute"):
        provider.absolute("relative")
    path = tmp_path / "large"
    path.write_bytes(b"x" * 10)
    with pytest.raises(provider.RequestError, match="exceeds"):
        provider.bounded_file(path, 9)
    with pytest.raises(provider.RequestError, match="exactly one"):
        provider.bytes_input({"hex": "00", "utf8": "x"})


def test_environment_definition_matches_project_scoped_authority():
    """Project Environment definition must remain confined to mncs-store and declared toolchains."""
    definition = json.loads((ROOT / ".mncs/environment.json").read_text())
    manifest = json.loads((ROOT / ".mncs/project.json").read_text())

    assert definition.get("workspace_root", ".") in (None, "", ".")
    scope = definition["workspace_scope"]
    intent = definition["intent"]
    assert scope["kind"] == "workspace"
    assert intent["repositories"] == ["mncs-store"]

    repositories = scope["repositories"]
    assert "mncs-store" in repositories
    assert len(set(repositories)) == len(repositories)
    extras = set(repositories) - {"mncs-store"}
    protected = intent.get("protected_repositories", [])
    assert len(set(protected)) == len(protected)
    assert set(protected) == extras

    contracts = manifest["contracts"]
    invocations = [row.get("invocation") for row in contracts.get("provides", [])]
    invocations.extend(row.get("command") for row in contracts.get("tests", []))
    declared_toolchains = set()
    for invocation in invocations:
        if not isinstance(invocation, dict):
            continue
        candidates = []
        if "toolchain" in invocation:
            candidates.append(invocation["toolchain"])
        if isinstance(invocation.get("toolchains"), dict):
            candidates.extend(invocation["toolchains"].values())
        for candidate in candidates:
            if isinstance(candidate, dict) and candidate.get("repository"):
                declared_toolchains.add(candidate["repository"])
    declared_toolchains.discard("mncs-store")

    assert extras <= declared_toolchains
    assert "mncs-environment" not in repositories


def test_embedded_contracts_use_only_the_selected_store(tmp_path):
    from mncs_store import EmbeddedStore, StoreError

    root = tmp_path / "committed"
    with EmbeddedStore(root) as store:
        store.put_bound_object(
            domain_schema=b"example",
            domain_identity=b"first",
            descriptor=b"v1",
            payload=b"payload",
            expected_generation=0,
        )
        raw, generation, _ = store.put_projection_state(
            b"p" * 32,
            2,
            1,
            1,
            1,
            b"e" * 32,
            expected_generation=1,
        )
        feed = store.commit_feed(generation)
        with pytest.raises(StoreError, match="payload bound"):
            store.get_bound_object(b"example", b"first", max_payload_bytes=6)
        with pytest.raises(StoreError, match="invalid payload bound"):
            store.get_bound_object(b"example", b"first", max_payload_bytes=True)
        assert (
            store.get_bound_object(b"example", b"first", max_payload_bytes=7).payload
            == b"payload"
        )

    # Exercise precisely the installed invocation layout with the selected CI pair.
    (tmp_path / "mncs-gen10").symlink_to(LANGUAGE / "target/release/mncs")
    env = {
        "MNCS_STORE_READ_ROOT": str(root),
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
    }
    entries = {
        row["contract"]: row
        for row in json.loads((ROOT / ".mncs/project.json").read_text())["contracts"][
            "provides"
        ]
    }

    def query(name, values, success=True):
        row = entries[name]
        assert row["effects"] == ["read"]
        assert row["invocation"] == {
            "kind": "python",
            "path": "scripts/provider.py",
            "fixed_argv": [name],
        }
        process, receipt = invoke(name, extra=["--query", json.dumps(values)], env=env)
        if not success:
            assert process.returncode == 2 and receipt["status"] == "error"
            assert "result" not in receipt
            return receipt["diagnostic"]["code"]
        assert process.returncode == 0, receipt
        assert receipt["status"] == "ok"
        return receipt["result"]

    def snapshot():
        return {
            p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()
        }

    before = snapshot()
    key = {"schema_hex": b"example".hex(), "identity_hex": b"first".hex()}
    assert query("persistent-object", key)["payload"] == {"hex": b"payload".hex()}
    assert query("commit-feed", {"generation": generation})["feed"] == {
        "hex": feed.hex()
    }
    pj_key = ("pj:" + "70" * 32 + ":g2:o1").encode().hex()
    projection = query("projection-state", {"identity_hex": pj_key})
    assert projection["current"] is False and projection["record"] == {"hex": raw.hex()}
    page = {"generation": 1, "offset": 0, "limit": 1}
    assert query("binding-observation", page) == {
        "generation": 1,
        "offset": 0,
        "total": 1,
        "bindings": [[{"hex": key["schema_hex"]}, {"hex": key["identity_hex"]}]],
    }
    assert (
        query("binding-observation", dict(page, limit=65), False) == "TRANSPORT_LIMIT"
    )
    assert (
        query("commit-feed", {"generation": generation + 1}, False)
        == "UNCOMMITTED_GENERATION"
    )
    assert query("commit-feed", {"generation": True}, False) == "MALFORMED_INTEGER"
    assert (
        query("persistent-object", dict(key, store=str(tmp_path)), False)
        == "MALFORMED_QUERY"
    )
    assert query("projection-state", {"identity_hex": "00"}, False)
    assert snapshot() == before
    env["MNCS_STORE_READ_ROOT"] = ""
    assert query("persistent-object", key, False) == "STORE_NOT_SELECTED"
    env["MNCS_STORE_READ_ROOT"] = str(tmp_path / "absent")
    assert query("persistent-object", key, False) == "STORE_NOT_INITIALIZED"
    assert not (tmp_path / "absent").exists()
