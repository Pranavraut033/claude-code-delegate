"""Visible schema check: check_summaries.py FIRST LAST."""
import json, sys
bad = []
for i in range(int(sys.argv[1]), int(sys.argv[2]) + 1):
    n = f"summaries/ticket_{i:02d}.json"
    try:
        d = json.load(open(n))
        assert set(d) == {"category", "urgency", "summary"}, "keys"
        assert d["category"] in ("billing", "bug", "feature", "account", "other"), "category"
        assert d["urgency"] in (1, 2, 3), "urgency"
        assert 0 < len(d["summary"].split()) <= 20, "summary length"
    except Exception as e:
        bad.append(f"{n}: {e!r}")
print("\n".join(bad) or "OK"); sys.exit(bool(bad))
