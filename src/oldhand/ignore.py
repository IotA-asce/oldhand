"""Oldhand: optional `.oldhandignore` at the archive root.

Each non-blank line that does not start with `#` names a path, relative to
the root, that Oldhand treats as absent: it is not discovered as a
collection, validated, indexed or searched. Patterns use `fnmatch` syntax.
As in gitignore, a pattern with a leading `/` (or `./`) or a `/` in the
middle is anchored: it matches the root-relative path or any of its
ancestors. Any other pattern matches a single path component at any depth.
A trailing `/` makes no difference. Negation (`!pattern`) is not supported
and such lines are skipped.

Without the file nothing changes.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

IGNORE_FILE = ".oldhandignore"


class IgnoreRules:
    """Compiled patterns; empty rules match nothing."""

    __slots__ = ("root", "patterns")

    def __init__(self, root: Path, patterns: tuple[str, ...] = ()) -> None:
        self.root = root
        self.patterns = patterns

    def __bool__(self) -> bool:
        return bool(self.patterns)

    def matches_relative(self, rel: str) -> bool:
        """True when the root-relative POSIX path, or an ancestor, is ignored."""
        if not self.patterns or not rel or rel == ".":
            return False
        parts = PurePosixPath(rel).parts
        prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
        for pattern in self.patterns:
            if "/" in pattern:
                anchored = pattern.lstrip("/")
                if any(fnmatchcase(prefix, anchored) for prefix in prefixes):
                    return True
            elif any(fnmatchcase(part, pattern) for part in parts):
                return True
        return False

    def matches(self, path: Path) -> bool:
        """True when `path` (under the root) is ignored; paths outside never are."""
        if not self.patterns:
            return False
        try:
            rel = path.relative_to(self.root)
        except ValueError:
            try:
                rel = path.resolve().relative_to(self.root.resolve())
            except (ValueError, OSError):
                return False
        return self.matches_relative(rel.as_posix())


def parse_patterns(text: str) -> tuple[str, ...]:
    patterns: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        line = line.replace("\\", "/")
        anchored = line.startswith("/") or line.startswith("./")
        while line.startswith("./"):
            line = line[2:]
        line = line.strip("/")
        if not line or line == ".":
            continue
        # Anchored patterns keep one leading "/" as their marker.
        patterns.append("/" + line if anchored and "/" not in line else line)
    return tuple(patterns)


def ignore_file(root: Path) -> Path:
    return root / IGNORE_FILE


def load_ignore(root: Path) -> IgnoreRules:
    """Read `<root>/.oldhandignore`; a missing or unreadable file means no rules."""
    try:
        text = ignore_file(root).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return IgnoreRules(root)
    return IgnoreRules(root, parse_patterns(text))
