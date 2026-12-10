"""Measure the built-in parser, the raw LLM, and the production pipeline on unseen rule texts."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compiler
def canon(c):
    """Order-free, flattened form (a and (b and c) == all[a,b,c])."""
    for k in ("all", "any"):
        if k in c:
            kids = []
            for x in map(canon, c[k]):
                kids += x[k] if (k in x and len(x) == 1) else [x]
            return {k: sorted(kids, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))}
    if "not" in c: return {"not": canon(c["not"])}
    if isinstance(c.get("value"), list) and all(isinstance(v, str) for v in c["value"]): return {**c, "value": sorted(c["value"])}
    return c
class Alt(list):
    def __eq__(self, other): return any(canon(e) == other for e in self)
    def __ne__(self, other): return not self.__eq__(other)
def norm(c): return canon(_norm(c))
from rules_unseen import UNSEEN, TRAPS
from rules_cases import norm as _norm
if '--traps' in sys.argv: UNSEEN = TRAPS
J = lambda x: json.dumps(x, ensure_ascii=False)
def outc(c): return (c["then"]["decision"], c["then"]["reason"], bool(c["then"].get("freeze")), c["stop"])
heur, hbad = {}, []
for i, (t, exp, out) in enumerate(UNSEEN, 1):
    exp = Alt(exp if isinstance(exp, list) else [exp])
    try:
        h = compiler.heuristic(t); heur[t] = h
        if exp != norm(h["when"]): hbad.append((i, "condition", J(norm(h["when"]))))
        elif outc(h) != out: hbad.append((i, "outcome", str(outc(h))))
    except Exception as ex:
        hbad.append((i, "no result", repr(ex)[:80]))
print(f"PARSER: {len(UNSEEN)-len(hbad)}/{len(UNSEEN)}")
for i, kind, got in hbad: print(f"  parser case {i} [{kind}]: {got}")
if "--llm" not in sys.argv or not compiler.KEY: sys.exit()
model = os.environ.get("EVAL_MODEL", compiler.MODELS[0])
raws = {}
for a in range(0, len(UNSEEN), 4):
    chunk = [t for t, _, _ in UNSEEN[a:a + 4]]
    for attempt in range(12):
        try:
            t0 = time.time(); r, _ = compiler.llm_call(model, chunk, time.monotonic() + 40)
            raws.update(zip(chunk, r)); print(f"  ({model}: rules {a+1}-{a+len(chunk)} in {time.time()-t0:.1f}s)"); break
        except Exception as ex:
            print(f"  ({model} attempt {attempt+1} failed: {repr(ex)[:60]})"); time.sleep(8)
    time.sleep(3)
lbad, pbad, n = [], [], 0
for i, (t, exp, out) in enumerate(UNSEEN, 1):
    exp = Alt(exp if isinstance(exp, list) else [exp])
    if t not in raws: continue
    n += 1
    try:
        got = norm(compiler.norm_cond(raws[t]["when"]))
        th = raws[t].get("then") or {}
        o = (th.get("decision"), th.get("reason"), bool(th.get("freeze")), bool(raws[t].get("stop")))
        if exp != got: lbad.append((i, "condition", J(got)))
        elif o != out: lbad.append((i, "outcome", str(o)))
    except Exception as ex:
        lbad.append((i, "no result", repr(ex)[:80]))
    try:
        c = compiler.finish(t, raws[t], heur.get(t))
        if exp != norm(c["when"]): pbad.append((i, "condition", J(norm(c["when"]))))
        elif outc(c) != out: pbad.append((i, "outcome", str(outc(c))))
    except Exception as ex:
        pbad.append((i, "no result", repr(ex)[:80]))
print(f"LLM raw ({model}): {n-len(lbad)}/{n}")
for i, kind, got in lbad: print(f"  llm case {i} [{kind}]: {got}")
print(f"PIPELINE (LLM + checks + parser fallback): {n-len(pbad)}/{n}")
for i, kind, got in pbad: print(f"  pipeline case {i} [{kind}]: {got}")
