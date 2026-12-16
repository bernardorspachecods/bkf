"""Aggregate cost numbers of Claude Code sessions created in a date window.

Prints numbers only (no session content, no ids). Reuses the session-review
skill's reader. Usage: python3 -I measure.py SINCE UNTIL   (YYYY-MM-DD, UNTIL exclusive)
"""
import sys, datetime, statistics
from pathlib import Path
sys.path.insert(0, str(Path.home() / ".claude/skills/session-review/scripts"))
import session_review as sr

since, until = (datetime.datetime.fromisoformat(a).timestamp() for a in sys.argv[1:3])
days = (until - since) / 86400
root = Path.home() / ".claude/projects"

def is_launch(t):
    a = t.arg or ""
    return (t.tool == "Bash" and "bkf unit launch" in a) or (t.tool == "Agent" and a.lower().startswith("implement"))

def compactions(reqs):
    return sum(1 for a, b in zip(reqs, reqs[1:]) if a.context > 150_000 and b.context < a.context * 0.5)

total = 0.0; n = 0; coord = []
for s in sr.discover(root).values():
    if not s.main or not (since <= s.main.stat().st_birthtime < until):
        continue
    L = sr.load_session(s); n += 1; total += L.weight
    m = L.main
    launches = [t for t in m.tool_calls if is_launch(t)]
    if not m.requests or not launches:
        continue
    first = launches[0].req
    ctx_first = next((r.context for r in m.requests if r.num >= first), 0)
    high = sum(1 for r in m.requests if r.context > 200_000)
    coord.append(dict(w=m.weight, sub=L.sub_weight, comp=compactions(m.requests), first=ctx_first,
                      high=high, reqs=len(m.requests)))

med = lambda xs: statistics.median(xs) if xs else 0
print(f"window {sys.argv[1]} .. {sys.argv[2]} ({days:.0f} days)")
print(f"all sessions: {n}; weight {total/1e6:.0f} M; {total/1e6/days:.1f} M/day")
print(f"coordinator sessions (launched units): {len(coord)}")
if coord:
    print(f"  coordinator weight: total {sum(c['w'] for c in coord)/1e6:.0f} M; median {med([c['w'] for c in coord])/1e6:.1f} M per session")
    print(f"  subagent weight: total {sum(c['sub'] for c in coord)/1e6:.0f} M")
    print(f"  auto compactions per coordinator session: mean {sum(c['comp'] for c in coord)/len(coord):.2f}")
    print(f"  context at first unit launch: median {med([c['first'] for c in coord])/1e3:.0f}k")
    print(f"  coordinator requests above 200k: {sum(c['high'] for c in coord)/max(1,sum(c['reqs'] for c in coord))*100:.0f}%")
