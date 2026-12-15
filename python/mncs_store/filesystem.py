"""Small filesystem predicates shared by Store host-boundary adapters."""

from __future__ import annotations

import os
import stat
from os import PathLike


def is_file_no_follow(path: str | PathLike[str]) -> bool:
    """Return whether *path* names a regular file without following symlinks.

    ``Path.is_file(follow_symlinks=False)`` is only available on newer Python
    releases. ``os.stat(..., follow_symlinks=False)`` provides the same
    no-follow check on the supported Python runtimes used by Store.
    """

    try:
        return stat.S_ISREG(os.stat(path, follow_symlinks=False).st_mode)
    except OSError:
        return False
