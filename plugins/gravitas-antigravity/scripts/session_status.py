#!/usr/bin/env python3
"""Gravitas session status reporter.

Shows current session state, evidence coverage, and pending criteria.

Usage: python session_status.py [--session-dir PATH]
"""
from __future__ import annotations
import json
import sys
from pathlib import Path


def find_session_dir() -> Path:
    gravitas_dir = Path('.gravitas/sessions')
    if not gravitas_dir.exists():
        return None
    sessions = sorted(
        [p for p in gravitas_dir.iterdir() if p.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True
    )
    return sessions[0] if sessions else None


def load_jsonl(path: Path) -> list:
    if not path.exists():
        return []
    entries = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return entries


def _normalize_criteria(raw_criteria: list) -> list[tuple[str, str]]:
    """Return (criterion_id, display_label) pairs for contract criteria."""
    normalized: list[tuple[str, str]] = []
    for index, criterion in enumerate(raw_criteria, 1):
        if isinstance(criterion, dict):
            identifier = str(criterion.get('id', f'AC-{index:03d}'))
            statement = criterion.get('statement')
            label = f'{identifier}: {statement}' if statement else identifier
        else:
            identifier = str(criterion)
            label = identifier
        normalized.append((identifier, label))
    return normalized


def _passed_criteria(evidence: list) -> set[str]:
    """Collect criterion ids from PASS evidence entries (current and legacy shapes)."""
    passed: set[str] = set()
    for entry in evidence:
        if not isinstance(entry, dict) or entry.get('verdict') != 'PASS':
            continue
        criterion_ids = entry.get('criterion_ids')
        if isinstance(criterion_ids, list):
            for criterion_id in criterion_ids:
                if isinstance(criterion_id, str) and criterion_id:
                    passed.add(criterion_id)
        criterion = entry.get('criterion')
        if isinstance(criterion, str) and criterion:
            passed.add(criterion)
    return passed


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Show Gravitas session status')
    parser.add_argument('--session-dir', help='Explicit session directory path')
    args = parser.parse_args()

    session_dir = Path(args.session_dir) if args.session_dir else find_session_dir()
    if not session_dir:
        print('No active Gravitas session found.')
        sys.exit(0)

    # Load files
    state_path = session_dir / 'state.json'
    state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
    contract_path = session_dir / 'contract.json'
    contract = json.loads(contract_path.read_text(encoding='utf-8')) if contract_path.exists() else {}
    evidence = load_jsonl(session_dir / 'evidence.jsonl')
    failures = load_jsonl(session_dir / 'failures.jsonl')

    # Compute coverage
    criteria = _normalize_criteria(contract.get('acceptance_criteria', []))
    passed = _passed_criteria(evidence)
    satisfied = [cid for cid, _ in criteria if cid in passed]
    pending = [cid for cid, _ in criteria if cid not in passed]
    budget = contract.get('budget_profile', contract.get('budget', 'balanced'))

    print(f'Session: {session_dir.name}')
    print(f'Mode: {contract.get("mode", "unknown")}')
    print(f'Phase: {state.get("phase", "unknown")}')
    print(f'Budget: {budget}')
    print()
    print(f'Acceptance Criteria: {len(satisfied)}/{len(criteria)} satisfied')
    for cid, label in criteria:
        status = '[PASS]' if cid in passed else '[PENDING]'
        print(f'  {status} {label}')
    print()
    if state.get('files_touched'):
        print(f'Files touched: {len(state["files_touched"])}')
        for f in state['files_touched']:
            print(f'  - {f}')
    if failures:
        print(f'\nKnown failures: {len(failures)}')
        for f in failures:
            print(f'  - {f.get("approach", f.get("tool", "unknown"))}: {f.get("reason", f.get("error", ""))[:80]}')
    print()
    if pending:
        print(f'Next action: {state.get("next_action", "Satisfy remaining criteria")}')
    else:
        print('All criteria satisfied. Ready for completion gate.')


if __name__ == '__main__':
    main()
