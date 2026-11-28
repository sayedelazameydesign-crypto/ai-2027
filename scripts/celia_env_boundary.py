#!/usr/bin/env python3
"""Prove the ``celia-runtime`` Environment is the ONLY place CELIA's secrets live.

Run by ``.github/workflows/celia-env-boundary.yml`` (manual):

* ``--scope repo``  in a job with NO ``environment:``: such a job sees only
  repository-level secrets, so every CELIA-chain name must be ABSENT. If any
  is present, a workflow edited on a branch can still read it and the
  Environment protects nothing — this is the security boundary, not cleanup.
* ``--scope environment`` in a job with ``environment: celia-runtime`` (main
  only): the bot token and at least one free model key must be PRESENT.

Prints one ``name=present|absent`` line per secret — booleans only, never a
value, length or prefix. Exit 0 = boundary holds, 1 = it does not.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping

BOT_TOKENS = ("PA_APPROVAL_BOT_TOKEN", "TELEGRAM_BOT_TOKEN")
MODEL_KEYS = ("GEMINI_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY")
NAMES = BOT_TOKENS + MODEL_KEYS


def presence(env: Mapping[str, str]) -> dict[str, bool]:
    return {name: bool((env.get(name) or "").strip()) for name in NAMES}


def check(scope: str, env: Mapping[str, str]) -> tuple[bool, list[str]]:
    seen = presence(env)
    lines = [f"{n}={'present' if seen[n] else 'absent'}" for n in NAMES]
    if scope == "repo":
        leaked = [n for n in NAMES if seen[n]]
        if leaked:
            lines.append(f"::error title=celia-boundary::{len(leaked)} CELIA secret(s) still at repository "
                         f"level ({', '.join(leaked)}). Delete them in Settings > Secrets and variables > "
                         "Actions; until then the Environment protects nothing.")
            return False, lines
        lines.append("boundary=holds (no CELIA secret at repository level)")
        return True, lines
    ok = any(seen[n] for n in BOT_TOKENS) and any(seen[n] for n in MODEL_KEYS)
    if not ok:
        lines.append("::error title=celia-boundary::celia-runtime needs the bot token and at least "
                     "one free model key.")
        return False, lines
    lines.append("environment=ready")
    return True, lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scope", choices=("repo", "environment"), required=True)
    args = ap.parse_args(argv)
    ok, lines = check(args.scope, os.environ)
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
