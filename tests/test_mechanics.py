"""End-to-end mechanics test against a running server: python3 tests/test_mechanics.py [BASE_URL]"""
import json, random, sys, threading, time, urllib.request, urllib.error
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
SID = f"M-{int(time.time()*1000)}"
FAILS = []

def post(ev):
    data = ev if isinstance(ev, bytes) else json.dumps(ev).encode()
    req = urllib.request.Request(BASE + "/decide", data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())

def ts(seq): return f"2026-12-10T{22 + (20 + seq) // 60:02d}:{(20 + seq) % 60:02d}:00+06:00"
def cust(n): return {"id": f"C-{n}", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
                     "last_active_days": 2, "avg_monthly_out": 30000, "home_geo": "Dhaka"}
def E(seq, typ, **kw): return {"session_id": SID, "seq": seq, "type": typ, "ts": ts(seq), "received_at": ts(seq), **kw}
def tr(seq, n, amt, rail="NPSB", cp="X-9"):
    return E(seq, "TRANSFER", customer=cust(n), account_id=f"A-{n}", amount=amt, rail=rail, device_id="D-1", geo="Dhaka",
             counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": None})
def bill(seq, n, amt): return E(seq, "BILL_PAY", customer=cust(n), account_id=f"A-{n}", amount=amt, biller_category="GAS")
def card(seq, n, amt): return E(seq, "CARD_TXN", customer=cust(n), account_id=f"A-{n}", amount=amt, card_id="K-1",
                                merchant={"id": "M1", "category": "GROCERY", "country": "BD"}, entry_mode="POS")

def want(name, got, status=200, **exp):
    st, body = got
    bad = [f"status {st}!={status}"] if st != status else []
    for k, v in exp.items():
        if body.get(k) != v: bad.append(f"{k}: {body.get(k)!r} != {v!r}")
    print(("ok   " if not bad else "FAIL ") + name + ("" if not bad else "  " + "; ".join(bad)))
    if bad: FAILS.append(name)

start = E(1, "SESSION_START", config={"night_start": ts(0), "night_end": ts(29), "hold_capacity_per_hour": 1,
    "gap_timeout_ms": 1500, "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
    {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}, {"account_id": "A-3", "customer_id": "C-3", "balance": 50000}],
    "rules": {"version": "T-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
      {"id": "R1", "priority": 10, "enabled": True, "text": "If the amount is 90000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."},
      {"id": "R2", "priority": 20, "enabled": True, "text": "If the amount is 5000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."},
      {"id": "R0", "priority": 1, "enabled": False, "text": "If the amount is 1 Taka or more, decline it as card testing, and don't check any further rules."}]}})
want("unknown session", post(tr(2, 1, 10)), 400, error="UNKNOWN_SESSION")
want("session start", post(start), decision="ACK", reason_codes=["NONE"])
want("session start duplicate", post(start), decision="ACK")
want("malformed json", post(b"{nope"), 400, error="MALFORMED_JSON")
want("json array", post(b"[1]"), 400, error="MALFORMED_JSON")
x = tr(2, 1, 10); del x["rail"]; want("missing field", post(x), 400, error="MISSING_FIELD")
x = tr(2, 1, 10); x["customer"]["segment"] = None; want("null nested field", post(x), 400, error="MISSING_FIELD")
x = tr(2, 1, 10); del x["counterparty"]["first_seen"]; want("first_seen key absent", post(x), 400, error="MISSING_FIELD")
want("float amount", post(tr(2, 1, 10.5)), 400, error="INVALID_FIELD")
want("zero amount", post(tr(2, 1, 0)), 400, error="INVALID_FIELD")
want("string amount", post(tr(2, 1, "10")), 400, error="INVALID_FIELD")
want("unknown rail", post(tr(2, 1, 10, rail="SWIFT")), 400, error="INVALID_FIELD")
x = tr(2, 1, 10); x["ts"] = "2026-12-10 22:32:00"; want("bad timestamp", post(x), 400, error="INVALID_FIELD")
x = tr(2, 1, 10); x["type"] = "REFUND"; want("unknown type", post(x), 400, error="UNKNOWN_TYPE")
x = tr(2, 1, 10); x["account_id"] = "A-77"; want("unknown account", post(x), 400, error="UNKNOWN_ACCOUNT")
want("unknown internal payee", post(tr(2, 1, 10, rail="INTERNAL", cp="A-77")), 400, error="UNKNOWN_ACCOUNT")
want("salary credit", post(E(2, "SALARY_CREDIT", customer=cust(2), account_id="A-2", amount=2000, source="ACME")),
     decision="APPROVE", reason_codes=["NONE"], balance_after=3000)
want("default approve", post(tr(3, 1, 4000)), decision="APPROVE", reason_codes=["NONE"], matched_rules=[], balance_after=96000, actions=[])
out = {}
t5 = threading.Thread(target=lambda: out.__setitem__(5, post(bill(5, 2, 5000)))); t5.start(); time.sleep(0.05)
out[4] = post(tr(4, 1, 6000, rail="INTERNAL", cp="A-2")); t5.join()
want("ooo: hold (internal)", out[4], decision="HOLD", reason_codes=["MULE_ACTIVITY"], matched_rules=["R2"], balance_after=90000)
want("ooo: insufficient funds", out[5], decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"], matched_rules=[], balance_after=3000)
want("verdict LEGIT", post(E(6, "ANALYST_VERDICT", ref_seq=4, verdict="LEGIT")), decision="ACK")
t0 = time.time(); r8 = post(bill(8, 2, 5000)); dt = time.time() - t0
want(f"gap: answered after {dt:.2f}s, hold capacity exceeded", r8, decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["R2"], balance_after=4000)
if not 1.3 < dt < 2.5: FAILS.append("gap timing"); print("FAIL gap timing", dt)
want("late event is stale", post(E(7, "SIM_SWAP", customer=cust(1))), 409, error="STALE_SEQ")
want("duplicate repeats answer", post(bill(8, 2, 5000)), decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"], balance_after=4000)
want("payload mismatch", post(bill(8, 2, 5001)), 409, error="PAYLOAD_MISMATCH")
want("decline + freeze", post(tr(9, 1, 90000)), decision="DECLINE", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R1"],
     actions=[{"type": "FREEZE", "account_id": "A-1"}], balance_after=90000)
want("frozen account", post(E(10, "MFS_CASHOUT", customer=cust(1), account_id="A-1", amount=100, agent_id="G1", geo="Dhaka")),
     decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"], balance_after=90000)
want("credit into frozen", post(E(11, "REMITTANCE_IN", customer=cust(1), account_id="A-1", amount=500, source_country="MY")),
     decision="APPROVE", balance_after=90500)
res = {}
seqs = list(range(12, 32)); random.shuffle(seqs)
th = [threading.Thread(target=lambda s=s: res.__setitem__(s, post(card(s, 3, 4000)))) for s in seqs]
for t in th: t.start()
for t in th: t.join()
good = all(res[s][1].get("decision") == "APPROVE" and res[s][1].get("balance_after") == 50000 - 4000 * (s - 11) for s in range(12, 24)) \
    and all(res[s][1].get("reason_codes") == ["INSUFFICIENT_FUNDS"] and res[s][1].get("balance_after") == 2000 for s in range(24, 32))
print(("ok   " if good else "FAIL ") + "rush of 20 concurrent shuffled card payments"); good or FAILS.append("rush")
want("session end", post(E(32, "SESSION_END")), decision="ACK")
print("ALL OK" if not FAILS else f"FAILED: {FAILS}")
