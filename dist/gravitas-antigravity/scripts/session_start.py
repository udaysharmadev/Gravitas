#!/usr/bin/env python3
"""Gravitas SessionStart hook.

Claims a pending delegated-child contract when a new Antigravity conversation
starts. Parent sessions without a pending spawn are left untouched: the native
uninitialized-conversation guard remains fail-closed for them.

Input (stdin): Antigravity SessionStart payload.
Output (stdout): empty JSON object.
"""
from __future__ import annotations

import json
import sys

from child_session import claim_pending_child
from session_context import (
    conversation_key,
    ensure_session_contract,
    enter_workspace,
    strict_uninitialized_enabled,
)


def main():
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError):
        payload = {}
    try:
        enter_workspace(payload)
        claimed = claim_pending_child(payload)
        if claimed is None and conversation_key(payload) and not strict_uninitialized_enabled():
            ensure_session_contract(payload)
    except (OSError, ValueError):
        # A host hook must not crash the session. A failed claim leaves the
        # child uninitialized; the stop gate terminates it explicitly as
        # UNVERIFIED after its bounded cycle budget instead of looping.
        pass
    print(json.dumps({}))


if __name__ == "__main__":
    main()
