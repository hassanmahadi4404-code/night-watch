"""Replay a night file against a running service and compare with the expected answers.
usage: python3 replay.py NIGHT.json [BASE_URL]"""
import json, sys, threading, time, urllib.request, urllib.error

def post(base, ev):
    data = ev if isinstance(ev, bytes) else json.dumps(ev).encode()
    req = urllib.request.Request(base + "/decide", data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())

def diff(exp_status, exp, status, got):
    bad = []
    if status != exp_status: bad.append(f"status {status} != {exp_status}")
    for k, v in exp.items():
        if k == "explanation": continue
        if k == "facts":
            for fk, fv in v.items():
                if fk not in (got.get("facts") or {}) or got["facts"][fk] != fv or type(got["facts"][fk]) is not type(fv):
                    bad.append(f"facts.{fk}: {(got.get('facts') or {}).get(fk)!r} != {fv!r}")
        elif got.get(k) != v: bad.append(f"{k}: {got.get(k)!r} != {v!r}")
    return bad

def main():
    night = json.load(open(sys.argv[1])); base = (sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8080").rstrip("/")
    sid = f"T-{int(time.time()*1000)}"
    dl = night["deliveries"]; res = [None] * len(dl); i = 0; fails = 0
    def run(j):
        ev = dict(dl[j]["event"]); ev["session_id"] = sid
        res[j] = post(base, ev)
    while i < len(dl):
        j = i
        if dl[i].get("wave") == "seq": j = i + 1
        else:
            while j < len(dl) and dl[j].get("wave") == dl[i].get("wave") and dl[j].get("block") == dl[i].get("block"): j += 1
        idx = list(range(i, j))
        if dl[i].get("wave") == "ooo": idx = idx[::-1]
        ts = []
        for k in idx:
            t = threading.Thread(target=run, args=(k,)); t.start(); ts.append(t); time.sleep(0.03)
        for t in ts: t.join()
        i = j
    for j, d in enumerate(dl):
        bad = diff(d["status"], d["body"], *res[j])
        fails += bool(bad)
        print(f"seq {d['event']['seq']:>3} {d['event']['type']:<16} {'OK' if not bad else 'FAIL ' + '; '.join(bad)}")
    print("ALL OK" if not fails else f"{fails} FAILED")

main()
