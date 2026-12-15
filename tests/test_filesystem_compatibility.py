"""The no-follow filesystem predicate remains usable on Python 3.12."""

from __future__ import annotations

import os

import pytest
from mncs_store.filesystem import is_file_no_follow


def test_no_follow_file_check_distinguishes_files_symlinks_and_missing_paths(tmp_path):
    regular = tmp_path / "regular"
    regular.write_text("store artifact")
    directory = tmp_path / "directory"
    directory.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(regular)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"symlinks are unavailable: {error}")

    assert is_file_no_follow(regular)
    assert not is_file_no_follow(directory)
    assert not is_file_no_follow(link)
    assert not is_file_no_follow(tmp_path / "missing")

    with os.scandir(tmp_path) as entries:
        selected = {entry.name: entry for entry in entries}
        assert is_file_no_follow(selected["regular"])
        assert not is_file_no_follow(selected["link"])
