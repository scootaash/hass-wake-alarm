"""Every translation file must match strings.json key for key.

New languages are one file each in custom_components/wake_alarm/translations/
(e.g. fr.json). This keeps them from drifting when strings.json changes: a
missing or stray key, or a lost {placeholder}, fails here instead of showing up
as an untranslated or broken string in someone's Home Assistant.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "wake_alarm"
STRINGS = json.loads((INTEGRATION / "strings.json").read_text(encoding="utf-8"))
TRANSLATIONS = sorted((INTEGRATION / "translations").glob("*.json"))
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _flatten(node: dict, prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten(value, path))
        else:
            flat[path] = value
    return flat


def test_english_is_present() -> None:
    assert INTEGRATION / "translations" / "en.json" in TRANSLATIONS


@pytest.mark.parametrize("path", TRANSLATIONS, ids=lambda p: p.name)
def test_translation_matches_strings(path: Path) -> None:
    expected = _flatten(STRINGS)
    actual = _flatten(json.loads(path.read_text(encoding="utf-8")))

    assert sorted(set(expected) - set(actual)) == [], "missing keys"
    assert sorted(set(actual) - set(expected)) == [], "keys not in strings.json"
    for key, text in expected.items():
        assert set(PLACEHOLDER.findall(actual[key])) == set(
            PLACEHOLDER.findall(text)
        ), f"placeholders differ in {key}"
        assert actual[key].strip(), f"empty text in {key}"
