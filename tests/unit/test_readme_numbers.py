"""Every results number in the README must equal the committed result file."""

import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((ROOT / "tools" / "readme_numbers.yaml").read_text(encoding="utf-8"))["numbers"]
README = (ROOT / "README.md").read_text(encoding="utf-8") if (ROOT / "README.md").exists() else ""


def lookup(doc, path: str):
    for part in path.split("."):
        doc = doc[int(part)] if isinstance(doc, list) else doc[part]
    return doc


@pytest.mark.parametrize("n", SPEC, ids=[f"{n['file']}:{n['path']}" for n in SPEC])
def test_readme_number_matches_results(n):
    value = lookup(json.loads((ROOT / n["file"]).read_text(encoding="utf-8")), n["path"])
    text = n.get("fmt", "{}").format(value)
    assert text in README, f"README should quote {text!r} from {n['file']} {n['path']}"


def test_spec_not_empty_once_readme_exists():
    if README:
        assert len(SPEC) >= 10
