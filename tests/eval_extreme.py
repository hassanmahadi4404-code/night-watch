"""Score the parser, the raw LLM and the full pipeline on tests/rules_extreme.py.
A compiled rule is correct when it BEHAVES like the expected one on every probe (all combinations of
missing / boundary / wrong-type values of the facts involved), reads the same table facts, and has the same outcome."""
import itertools, json, os, random, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compiler, engine
from rules_extreme import EXTREME
BOOLS = {"txn.geo_is_home", "counterparty.is_new", "counterparty.confirmed_fraud", "event.success"}
def leaves(c, out):
    if "fact" in c: out.append(c)
    for k in ("all", "any"):
        for x in c.get(k, []): leaves(x, out)
    if "not" in c: leaves(c["not"], out)
    return out
def real(f): return not f.startswith("unknown") and engine.known(f)
def ev(c, env):
    if "fact" in c: return engine.leaf(env.get(c["fact"]) if real(c["fact"]) else None, c["op"], c.get("value"))
    if "all" in c: return all(ev(x, env) for x in c["all"])
    if "any" in c: return any(ev(x, env) for x in c["any"])
    return not ev(c["not"], env)
def probes(a, b):
    cand = {}
    for lf in leaves(a, []) + leaves(b, []):
        if not real(lf["fact"]): continue
        s = cand.setdefault(lf["fact"], {"n:None": None})
        vals = lf.get("value")
        for v in (vals if isinstance(vals, list) else [vals]):
            extra = [v]
            if isinstance(v, bool): extra += [not v, 1, "true"]
            elif isinstance(v, int): extra += [v - 1, v + 1, str(v)]
            elif isinstance(v, str):
                extra += [v + "zz", "xx " + v.upper() + " yy", "zzz"]
                if v.lstrip("-").isdigit(): extra += [int(v)]
                if v in ("true", "false"): extra += [v == "true"]
            for x in extra: s[f"{type(x).__name__}:{x}"] = x
        if lf["fact"] in BOOLS: s.update({"bool:True": True, "bool:False": False})
        if lf["fact"] == "txn.hour": [s.pop(k) for k in [k for k, x in s.items() if isinstance(x, int) and not isinstance(x, bool) and not 0 <= x <= 23]]
    names = sorted(cand); lists = [list(cand[n].values()) for n in names]
    total = 1
    for l in lists: total *= len(l)
    if total <= 30000: combos = itertools.product(*lists)
    else:
        rnd = random.Random(7); combos = (tuple(rnd.choice(l) for l in lists) for _ in range(30000))
    return ({n: v for n, v in zip(names, combo)} for combo in combos)
def facts(c): return {l["fact"] for l in leaves(c, []) if real(l["fact"]) and not l["fact"].startswith("event.")}
def verdict(c, exp, out):
    """c = {when, then, stop} -> None if correct, else a short reason."""
    try:
        w = c["when"]
        if facts(w) != facts(exp): return "reads other facts: " + json.dumps(sorted(facts(w) ^ facts(exp)))
        for env in probes(w, exp):
            if ev(w, env) != ev(exp, env): return "behaves differently, e.g. for " + json.dumps(env, ensure_ascii=False)[:150]
        t = c["then"]
        got = (t.get("decision"), t.get("reason"), bool(t.get("freeze")), bool(c.get("stop")))
        return None if got == out else f"outcome {got}"
    except Exception as ex:
        return "unusable: " + repr(ex)[:100]
def show(tag, bad, n_by):
    line = "  ".join(f"{g}: {n_by[g] - sum(1 for i, gg, _ in bad if gg == g)}/{n_by[g]}" for g in "ABC")
    print(f"{tag:<34} {sum(n_by.values()) - len(bad)}/{sum(n_by.values())}   ({line})")
    for i, g, why in bad: print(f"     {g}{i}: {why[:230]}")
n_by = {g: sum(1 for x in EXTREME if x[0] == g) for g in "ABC"}
idx = {}; cnt = {"A": 0, "B": 0, "C": 0}
for k, (g, *_r) in enumerate(EXTREME): cnt[g] += 1; idx[k] = cnt[g]
heur, hbad = {}, []
for k, (g, t, exp, out) in enumerate(EXTREME):
    try: heur[t] = compiler.heuristic(t); why = verdict(heur[t], exp, out)
    except Exception as ex: why = "no result: " + repr(ex)[:100]
    if why: hbad.append((idx[k], g, why))
show("PARSER alone", hbad, n_by)
if "--llm" not in sys.argv or not compiler.KEY: sys.exit()
model = os.environ.get("EVAL_MODEL", compiler.MODELS[0])
raws, times, fails = {}, [], 0
for a in range(0, len(EXTREME), 5):
    chunk = [x[1] for x in EXTREME[a:a + 5]]
    for attempt in range(15):
        try:
            t0 = time.time(); r, _ = compiler.llm_call(model, chunk, time.monotonic() + 40)
            raws.update(zip(chunk, r)); times.append(time.time() - t0); break
        except Exception as ex:
            fails += 1; time.sleep(6)
    time.sleep(2)
print(f"[{model}: {len(times)} calls of 5 rules, {min(times):.1f}-{max(times):.1f}s each, {fails} failed attempts (503/429)]")
lbad, pbad = [], []
for k, (g, t, exp, out) in enumerate(EXTREME):
    if t not in raws: lbad.append((idx[k], g, "no answer")); pbad.append((idx[k], g, "no answer")); continue
    raw = raws[t]
    try: why = verdict({"when": compiler.norm_cond(json.loads(json.dumps(raw["when"]))), "then": raw.get("then") or {}, "stop": raw.get("stop")}, exp, out)
    except Exception as ex: why = "unusable: " + repr(ex)[:100]
    if why: lbad.append((idx[k], g, why))
    try: why = verdict(compiler.finish(t, json.loads(json.dumps(raw)), heur.get(t)), exp, out)
    except Exception as ex: why = "unusable: " + repr(ex)[:100]
    if why: pbad.append((idx[k], g, why))
show(f"GEMINI alone", lbad, n_by)
show("PIPELINE (Gemini+checks+parser)", pbad, n_by)
