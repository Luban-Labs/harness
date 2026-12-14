# Protected Invariant Tests (`tests/invariants/`)

Place architecture, migration-ratchet, and single-source-of-truth guard tests here.

Rules:
- Never weaken assertions, skip tests, or expand `baseline` allowlists just to turn CI green.
- Fix the offending production code instead; if a real business contract changed, get explicit owner or independent reviewer sign-off first.
- Run `python3 .claude/hooks/ratchet_guard.py shrink --write` whenever legacy debt is removed so baselines only move downward.
