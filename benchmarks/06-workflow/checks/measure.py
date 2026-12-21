"""measure.py NAME=glob [NAME=glob ...]: per transcript and per arm, API calls, tokens by kind, wall time.
One count per message id (usage repeats on every content-block line)."""
import glob, json, sys
from datetime import datetime
K = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
ts = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
for a in sys.argv[1:]:
    name, pat = a.split("=", 1); arm = {}; t0 = t1 = None
    for p in sorted(x for g in pat.split(",") for x in glob.glob(g)):
        per, models, tools = {}, set(), 0; f0 = f1 = None
        for line in open(p, errors="replace"):
            try: e = json.loads(line)
            except ValueError: continue
            if e.get("timestamp") and e.get("type") in ("user", "assistant"): f0, f1 = f0 or e["timestamp"], e["timestamp"]
            m = e.get("message") or {}
            if e.get("type") != "assistant" or not m.get("usage"): continue
            models.add(m.get("model")); c = per.setdefault(m["id"], dict.fromkeys(K, 0))
            for k in K: c[k] = max(c[k], m["usage"].get(k) or 0)
            tools += sum(b.get("type") == "tool_use" for b in m.get("content") or [] if isinstance(b, dict))
        if not per: continue
        t0, t1 = min(t0 or ts(f0), ts(f0)), max(t1 or 0, ts(f1))
        s = [len(per)] + [sum(v[k] for v in per.values()) for k in K]
        print(name, p[-22:-6], ",".join(sorted(map(str, models))), "calls/in/cw/cr/out", s, "tools", tools, f"{ts(f1)-ts(f0):.0f}s")
        r = arm.setdefault(",".join(sorted(map(str, models))), [0] * 5)
        for i, x in enumerate(s): r[i] += x
    print("==", name, arm, f"wall {t1 - t0:.0f}s" if t0 else "")
