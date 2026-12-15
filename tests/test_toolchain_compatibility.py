"""Check the Store's declared runtime contracts against selected checkouts."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _manifest(root: Path) -> dict:
    path = root / ".mncs" / "project.json"
    assert path.is_file(), f"repository manifest missing: {path}"
    return json.loads(path.read_text())


def _contract(rows: list[dict], name: str) -> dict:
    matches = [row for row in rows if row.get("contract") == name]
    assert len(matches) == 1, f"expected one {name!r} contract, found {len(matches)}"
    return matches[0]


def _revision(root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.stdout.strip()


def _minor(version: str) -> tuple[int, int]:
    major, minor = version.split(".", maxsplit=1)
    return int(major), int(minor)


def test_selected_runtime_contracts_and_pinned_revisions_are_compatible():
    language_root = Path(os.environ["MNCS_LANGUAGE_ROOT"]).resolve()
    stdlib_root = Path(os.environ["MNCS_STDLIB_ROOT"]).resolve()
    language = _manifest(language_root)
    stdlib = _manifest(stdlib_root)
    store = _manifest(ROOT)

    assert language["repository"] == "mncs-language"
    assert stdlib["repository"] == "mncs-stdlib"
    assert store["repository"] == "mncs-store"

    consumes = store["contracts"]["consumes"]
    source_profile = _contract(consumes, "mncs-language.source-profile")
    source_envelope = source_profile["envelope"]
    assert source_profile["required"] is True
    assert source_envelope == {
        "op": "compatible-minor",
        "version": "0.16",
        "minimum_required": "0.16",
        "compatibility_ceiling": "0.18",
    }
    provided_profile = _contract(language["contracts"]["provides"], "source-profile")
    selected_version = _minor(provided_profile["version"])
    assert _minor(source_envelope["minimum_required"]) <= selected_version
    assert selected_version <= _minor(source_envelope["compatibility_ceiling"])

    runtime = _contract(consumes, "mncs-language.compiler-runtime")
    assert runtime["required"] is True
    assert runtime["envelope"] == {"op": "exact", "version": "1"}
    assert _contract(language["contracts"]["provides"], "compiler-runtime")[
        "version"
    ] == "1"

    stdlib_contract = _contract(consumes, "mncs-stdlib.stdlib-source")
    assert stdlib_contract["required"] is True
    assert stdlib_contract["envelope"]["op"] == "any"
    assert _contract(stdlib["contracts"]["provides"], "stdlib-source")[
        "version"
    ] == "1"

    assert _revision(language_root) == os.environ["MNCS_LANGUAGE_REVISION"]
    assert _revision(stdlib_root) == os.environ["MNCS_STDLIB_REVISION"]

    cli = Path(os.environ["MNCS_BIN"]).resolve()
    embed = Path(os.environ["MNCS_EMBED_LIB"]).resolve()
    assert cli.is_file(), f"selected Language CLI missing: {cli}"
    assert embed.is_file(), f"selected Language embed library missing: {embed}"
    assert cli == language_root / "target/release/mncs"
    assert embed == language_root / "target/release/libmncs_embed.so"
    assert cli.is_relative_to(language_root)
    assert cli.parent == embed.parent
