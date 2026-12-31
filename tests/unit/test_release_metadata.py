"""Catch release drift during normal CPU tests, before pushing a tag."""

import json
import re
from pathlib import Path

from videoqa import __version__
from videoqa.api.app import app


ROOT = Path(__file__).resolve().parents[2]


def test_distributed_version_matches_gateway_and_frontend():
    # The tag job additionally parses pyproject.toml with tomllib.
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.findall(r'^version\s*=\s*"([^"]+)"', project, re.M) == [__version__]
    assert app.version == app.openapi()["info"]["version"] == __version__
    ui = ROOT / "frontend"
    package = json.loads((ui / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((ui / "package-lock.json").read_text(encoding="utf-8"))
    assert package["version"] == lock["version"] == lock["packages"][""]["version"] == __version__


def test_current_changelog_entry_and_release_notes_are_present():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = [line for line in changelog.splitlines() if line.startswith("## ")]
    current = f"## {__version__}"
    assert headings[0] == current and headings.count(current) == 1
    entry = changelog.split(current + "\n", 1)[1].split("\n## ", 1)[0]
    path = f"docs/releases/v{__version__}.md"
    assert entry.strip().startswith("- ") and path in entry
    assert f"v{__version__}" in (ROOT / path).read_text(encoding="utf-8").splitlines()[0]
