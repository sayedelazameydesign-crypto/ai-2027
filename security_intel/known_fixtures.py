"""Exact-fingerprint registry of reviewed, deliberate test fixtures.

Why this exists: the previous ``KNOWN_TEST_CANARIES`` approach rejected any
finding whose ``(rule_id, path)`` pair was listed. That is far too broad — a
REAL secret pasted into the same test file under the same rule would have been
silently marked ``REJECTED``. (It was also dead code: its rule ids never
matched the engine's rule names, so it applied 0 times.)

This registry instead matches ONE exact source line:

    fingerprint = sha256("secintel-fixture-v1|" + rule_id + "|" + path + "|" + line.strip())

Boundaries (all covered by tests):
  * a different line in the same file — even under the same rule — does NOT
    match, so a real secret next to a canary stays a plain CANDIDATE;
  * editing the fixture line changes its fingerprint, so the match lapses and
    the line resurfaces as an untagged CANDIDATE until re-reviewed;
  * a match never changes lifecycle status: fixtures stay ``CANDIDATE`` and are
    only tagged with ``fixture_id`` (first 16 hex of the fingerprint) so they
    can be reported separately. Rejection still needs real evidence.
  * fingerprints are computed in memory at scan time; only matched fixture ids
    are ever written to a report. Non-matching lines never get a hash emitted.

Adding an entry is a reviewed change: the reviewer must confirm the line is a
deliberate fake and record where it is declared.
"""

from __future__ import annotations

import hashlib

FINGERPRINT_VERSION = "secintel-fixture-v1"


def fixture_fingerprint(rule_id: str, path: str, line_text: str) -> str:
    material = f"{FINGERPRINT_VERSION}|{rule_id}|{path}|{line_text.strip()}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


#: fingerprint -> (rule_id, path, why it is a fixture)
KNOWN_FIXTURES: dict[str, tuple[str, str, str]] = {
    "638a1c1c4ad7c4e776943009ce974cc9ccb9ed79e788367829f71f1fab46ccd9": (
        "assigned_secret",
        "scripts/test_setup_windows_environment.Tests.ps1",
        "Pester '$canaries' map (GEMINI canary) in 'leaks zero canary secrets' test",
    ),
    "5cbe69d202989c10069a2e2d9f74c501bc32823b12a3d1af9ee2cb5f0ab58be0": (
        "assigned_secret",
        "scripts/test_setup_windows_environment.Tests.ps1",
        "Pester '$canaries' map (OPENROUTER canary) in 'leaks zero canary secrets' test",
    ),
    "b46a7831a3cc9c4c5f936c224a79abdcab797e4db80f46076070a5fadfe0e412": (
        "assigned_secret",
        "scripts/test_setup_windows_environment.Tests.ps1",
        "Pester '$canaries' map (RENDER canary) in 'leaks zero canary secrets' test",
    ),
}


def match_fixture(
    rule_id: str,
    path: str,
    line_text: str,
    registry: dict[str, tuple[str, str, str]] | None = None,
) -> str | None:
    """Return the 16-hex fixture id when this exact line is a registered fixture."""
    table = KNOWN_FIXTURES if registry is None else registry
    fingerprint = fixture_fingerprint(rule_id, path, line_text)
    entry = table.get(fingerprint)
    if entry is None or entry[0] != rule_id or entry[1] != path:
        return None
    return fingerprint[:16]
