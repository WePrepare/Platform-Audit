"""Nightly job: python scripts/verify_chain.py [trace_id]. Exit 1 on any break (=> P0)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "Backend"))
from backend_AUDIT.store import Store  # noqa: E402

breaks = Store().verify_chain(sys.argv[1] if len(sys.argv) > 1 else None)
for b in breaks:
    print("CHAIN BREAK", b)
print("intact" if not breaks else f"{len(breaks)} break(s)")
sys.exit(1 if breaks else 0)
