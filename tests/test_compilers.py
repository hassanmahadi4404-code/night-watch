import json, sys, time, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import compiler
from rules_cases import CASES, HARD, norm
CASES = CASES + HARD
hb = 0
for i, (t, exp) in enumerate(CASES):
    try:
        h = norm(compiler.heuristic(t)["when"])
    except Exception as ex:
        h = repr(ex)
    ok = h == exp
    hb += ok
    if not ok: print(f"[heuristic] case {i+1} WRONG: {json.dumps(h, ensure_ascii=False)}")
print(f"heuristic: {hb}/{len(CASES)}")
if compiler.KEY and "--llm" in sys.argv:
    for model in compiler.MODELS:
        t0 = time.time(); good = 0
        try:
            raws, _ = compiler.llm_call(model, [t for t, _ in CASES], time.monotonic() + 60)
        except Exception as ex:
            print(model, "ERR", repr(ex)[:150]); continue
        for i, (raw, (t, exp)) in enumerate(zip(raws, CASES)):
            try:
                w = compiler.norm_cond(raw["when"]); compiler.fix_inc(t, w); got = norm(w)
            except Exception as ex: got = repr(ex)
            good += got == exp
            if got != exp: print(f"[{model}] case {i+1} WRONG: {json.dumps(got, ensure_ascii=False)}")
        print(f"{model}: {good}/{len(CASES)} in {time.time()-t0:.1f}s")
