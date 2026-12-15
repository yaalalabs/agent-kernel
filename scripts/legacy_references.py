#!/usr/bin/env python3
"""Report references to the locations Open Agent Kernel left in December 2026 (#1031).

The site moved from kernel.yaala.ai to openagentkernel.ai, the repository from the yaalalabs organization to
open-agent-kernel, and with them the Helm chart, the Terraform namespace, the project board and the contact
addresses. Old links keep working through redirects, but new text must use the new locations. CI runs this script
on every pull request; it prints each old reference it finds and fails when there is one.

Company links (www.yaalalabs.com), NOTICE and `author: yaalalabs` in the bundled skills are not locations and are
not reported. The spec set of #1031, the released changelog and a few files that must name the old host are
excluded (EXCLUDED).

Usage:
    python scripts/legacy_references.py            # every tracked file
    python scripts/legacy_references.py <path>...  # only these files
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class LegacyReference:
    """One line that names an old location."""

    path: Path
    line: int
    text: str


class LegacyReferenceCheck:
    """Finds references to the old site, repository, chart, Terraform namespace, board and addresses."""

    PATTERNS: tuple[re.Pattern[str], ...] = tuple(
        re.compile(p)
        for p in (
            r"kernel\.yaala\.ai",
            r"github\.com[/:]yaalalabs/agent-kernel",
            r"yaalalabs\.github\.io/agent-kernel",
            r"ghcr\.io/yaalalabs/",
            r"registry\.terraform\.io/(modules|namespaces)/yaalalabs",
            r"yaalalabs/ak-(common|serverless|containerized)\b",
            r"(agentkernel|privacy)@yaalalabs\.com",
            r"shields\.io/[^\s)\"']*yaalalabs/agent-kernel",
            r"github\.com/orgs/yaalalabs/projects/3",
        )
    )

    # Paths that keep old references on purpose, as globs relative to the repository root.
    EXCLUDED: tuple[str, ...] = (
        "docs/specs/*",  # the record of the move, and of earlier work
        "CHANGELOG.md",  # released sections; new ones come from towncrier.toml
        "docs/blog/.devto-sync-state.json",  # the canonical URLs DEV already holds
        "scripts/redirect_site.py",  # builds the site at the old host
        "scripts/test_redirect_site.py",
        "scripts/legacy_references.py",  # this check and its test name the old locations
        "scripts/test_legacy_references.py",
    )

    MAX_TEXT = 200

    def __init__(self, root: Path = REPO_ROOT) -> None:
        self.root = root

    def tracked_files(self) -> list[Path]:
        """The files git tracks, relative to the root."""
        out = subprocess.run(["git", "ls-files", "-z"], cwd=self.root, capture_output=True, check=True).stdout
        return [Path(p) for p in out.decode("utf-8").split("\0") if p]

    def is_excluded(self, path: Path) -> bool:
        posix = path.as_posix()
        return any(fnmatch.fnmatch(posix, pattern) for pattern in self.EXCLUDED)

    def find(self, paths: Iterable[Path]) -> list[LegacyReference]:
        """Every line of the given files (relative to the root) that names an old location."""
        found: list[LegacyReference] = []
        for path in paths:
            if self.is_excluded(path):
                continue
            full = self.root / path
            if not full.is_file():
                continue
            try:
                text = full.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if any(pattern.search(line) for pattern in self.PATTERNS):
                    found.append(LegacyReference(path, number, line.strip()[: self.MAX_TEXT]))
        return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", type=Path, help="files to check, relative to the root (default: every tracked file)")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="the repository root (default: this checkout)")
    args = parser.parse_args(argv)
    check = LegacyReferenceCheck(args.root)
    references = check.find(args.paths or check.tracked_files())
    for ref in references:
        print(f"{ref.path.as_posix()}:{ref.line}: {ref.text}")
    if references:
        print(
            f"\n{len(references)} reference(s) to old OAK locations. Use openagentkernel.ai, "
            "github.com/open-agent-kernel/agent-kernel, ghcr.io/open-agent-kernel/charts and open-agent-kernel/ak-* "
            "instead (#1031).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
