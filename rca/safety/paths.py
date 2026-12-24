"""Path traversal protection. ground_truth.json is never reachable."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

FORBIDDEN = "ground_truth"


class PathRejected(ValueError):
    pass


def is_forbidden_name(path: str) -> bool:
    return any(FORBIDDEN in part.lower() for part in PurePosixPath(str(path).replace("\\", "/")).parts)


def safe_path(root: str | Path, rel: str, forbidden_files: tuple[Path, ...] = ()) -> Path:
    """Resolve `rel` under `root`, following symlinks, or raise PathRejected."""
    text = str(rel)
    if not text or "\x00" in text:
        raise PathRejected("empty or invalid path")
    posix = text.replace("\\", "/")
    if posix.startswith(("/", "~")) or ":" in posix or ".." in PurePosixPath(posix).parts:
        raise PathRejected("only plain relative paths are allowed")
    if is_forbidden_name(posix):
        raise PathRejected("access to this file is forbidden")
    base = Path(root).resolve()
    target = (base / posix).resolve()
    if not target.is_relative_to(base):
        raise PathRejected("path escapes the allowed folder")
    if is_forbidden_name(target.relative_to(base).as_posix()):
        raise PathRejected("access to this file is forbidden")
    if target.is_file():
        # catch hard links to a protected file under an innocent name
        protected = list(forbidden_files) + [p / "ground_truth.json" for p in (base, base.parent)]
        for other in protected:
            if other.exists() and os.path.samefile(target, other):
                raise PathRejected("access to this file is forbidden")
    return target
