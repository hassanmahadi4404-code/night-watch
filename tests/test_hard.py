"""Hard pipeline night, run as several isolated nights at once: python3 tests/test_hard.py [BASE_URL] [N]"""
import json, sys, threading, time, urllib.request, urllib.error
from datetime import datetime, timedelta
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
N = int(sys.argv[2]) if len(sys.argv) > 2 else 6
T0 = datetime.fromisoformat("2026-12-10T22:49:00+06:00")

def post(ev):
    req = urllib.request.Request(BASE + "/decide", data=json.dumps(ev).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())

RULES1 = {"version": "H-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
 {"id": "R-b", "priority": 5, "enabled": True, "text": "If the amount is 3000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."},
 {"id": "R-a", "priority": 5, "enabled": True, "text": "If the amount is 1000 Taka or more, approve it with no fraud reason, and keep checking the rest."},
 {"id": "R-c", "priority": 9, "enabled": True, "text": "If the amount is 20000 Taka or more, decline it as a social engineering scam, and don't check any further rules."},
 {"id": "R-d", "priority": 10, "enabled": True, "text": "If the amount is 20000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."},
 {"id": "R-z", "priority": 1, "enabled": False, "text": "If the customer has failed to log in 1 or more times in the 30 minutes before this event, decline it as an account takeover, and don't check any further rules."},
 {"id": "R-f", "priority": 50, "enabled": True, "text": "If the payee is one the bank's analysts have confirmed as a fraudster, decline it as mule activity, and keep checking the rest."},
 {"id": "R-u", "priority": 60, "enabled": True, "text": "If the customer's risk score is more than 80, decline it as an account takeover, and keep checking the rest."}]}
RULES2 = {"version": "H-2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
 {"id": "R-n", "priority": 1, "enabled": True, "text": "If the account has already made 3 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 15 minutes before this one, hold it for the analysts as an account takeover, and don't check any further rules."}]}

def night(sid, fails):
    def ts(seq): return (T0 + timedelta(minutes=seq)).isoformat()
    def cust(n): return {"id": f"C-{n}", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
                         "last_active_days": 2, "avg_monthly_out": 30000, "home_geo": "Dhaka"}
    def E(seq, typ, **kw): return {"session_id": sid, "seq": seq, "type": typ, "ts": ts(seq), "received_at": ts(seq), **kw}
    def tr(seq, amt, cp, rail="NPSB"):
        return E(seq, "TRANSFER", customer=cust(1), account_id="A-1", amount=amt, rail=rail, device_id="D-1", geo="Dhaka",
                 counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": None})
    def want(name, got, status=200, **exp):
        st, body = got
        bad = [f"status {st}!={status}"] if st != status else []
        bad += [f"{k}: {body.get(k)!r} != {v!r}" for k, v in exp.items() if body.get(k) != v]
        if bad: fails.append(f"{sid} {name}: " + "; ".join(bad))
    NF = {"counterparty.confirmed_fraud": False}
    want("start", post(E(1, "SESSION_START", config={"night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": 1,
         "gap_timeout_ms": 1500, "rules": RULES1, "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
         {"account_id": "A-2", "customer_id": "C-2", "balance": 0}]})), decision="ACK")
    first2 = post(tr(2, 25000, "X-1"))
    want("multi-match, tie by id, stop, no freeze", first2, decision="DECLINE", reason_codes=["MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM"],
         matched_rules=["R-a", "R-b", "R-c"], actions=[], balance_after=100000, facts=NF)
    want("hold internal", post(tr(3, 5000, "A-2", rail="INTERNAL")), decision="HOLD", reason_codes=["MULE_ACTIVITY"],
         matched_rules=["R-a", "R-b"], balance_after=95000, facts=NF)
    want("capacity exceeded", post(tr(4, 4000, "X-2")), decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"],
         matched_rules=["R-a", "R-b"], balance_after=91000, actions=[])
    bad = tr(5, 500, "X-2"); del bad["geo"]
    want("invalid does not take the turn", post(bad), 400, error="MISSING_FIELD")
    want("valid event with the same seq", post(tr(5, 500, "X-2")), decision="APPROVE", reason_codes=["NONE"], matched_rules=[], balance_after=90500)
    want("fraud verdict on approved transfer", post(E(6, "ANALYST_VERDICT", ref_seq=4, verdict="FRAUD")), decision="ACK", matched_rules=[])
    want("confirmed fraud payee", post(tr(7, 200, "X-2")), decision="DECLINE", reason_codes=["MULE_ACTIVITY"], matched_rules=["R-f"],
         balance_after=90500, facts={"counterparty.confirmed_fraud": True}, actions=[])
    want("legit verdict captures hold", post(E(8, "ANALYST_VERDICT", ref_seq=3, verdict="LEGIT")), decision="ACK")
    want("receiver was credited", post(E(9, "BILL_PAY", customer=cust(2), account_id="A-2", amount=4500, biller_category="GAS")),
         decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["R-a", "R-b"], balance_after=500,
         facts={"counterparty.confirmed_fraud": None})
    want("repeated verdict", post(E(10, "ANALYST_VERDICT", ref_seq=3, verdict="FRAUD")), decision="ACK")
    want("new hour, capacity back", post(tr(11, 3000, "X-3")), decision="HOLD", reason_codes=["MULE_ACTIVITY"], balance_after=87500)
    want("fraud verdict releases hold", post(E(12, "ANALYST_VERDICT", ref_seq=11, verdict="FRAUD")), decision="ACK")
    want("verdict about the future", post(E(13, "ANALYST_VERDICT", ref_seq=99, verdict="LEGIT")), decision="ACK")
    want("rules update", post(E(14, "RULES_UPDATE", rules=RULES2)), decision="ACK", reason_codes=["NONE"])
    want("new feature sees old history; capacity never returns", post(tr(15, 100, "X-4")), decision="APPROVE",
         reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["R-n"], balance_after=90400, facts={"f.out_count_15m": 6})
    again = post(tr(2, 25000, "X-1"))
    if again != first2: fails.append(f"{sid} duplicate after rules change differs")
    out = {}
    def go(k, ev): out[k] = (post(ev), time.time())
    t0 = time.time()
    th = [threading.Thread(target=go, args=(19, E(19, "SIM_SWAP", customer=cust(1)))),
          threading.Thread(target=go, args=(17, E(17, "LOGIN", customer=cust(1), device_id="D-1", geo="Dhaka", success=False))),
          threading.Thread(target=go, args=("17dup", E(17, "LOGIN", customer=cust(1), device_id="D-1", geo="Dhaka", success=False)))]
    for t in th: t.start(); time.sleep(0.02)
    for t in th: t.join()
    for k in (17, "17dup", 19):
        want(f"double gap {k}", out[k][0], decision="ACK", reason_codes=["NONE"])
        if not 1.3 < out[k][1] - t0 < 2.6: fails.append(f"{sid} double gap {k} took {out[k][1]-t0:.2f}s")
    want("late 16", post(E(16, "SIM_SWAP", customer=cust(1))), 409, error="STALE_SEQ")
    want("late 18", post(E(18, "SIM_SWAP", customer=cust(1))), 409, error="STALE_SEQ")
    want("history skips lost events", post(tr(20, 100, "X-4")), decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"],
         matched_rules=["R-n"], balance_after=90300, facts={"f.out_count_15m": 4})
    want("end", post(E(21, "SESSION_END")), decision="ACK")

fails = []
stamp = int(time.time() * 1000)
t0 = time.time()
th = [threading.Thread(target=night, args=(f"H-{stamp}-{i}", fails)) for i in range(N)]
for t in th: t.start()
for t in th: t.join()
for f in fails: print("FAIL", f)
print(("ALL OK" if not fails else f"{len(fails)} FAILED") + f"  ({N} nights at once, {time.time()-t0:.1f}s)")
