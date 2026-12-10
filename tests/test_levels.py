"""30 full scenarios (10 easy, 10 medium, 10 hard): rule text + events + hand-computed answers.
python3 tests/test_levels.py [BASE_URL]"""
import json, random, sys, threading, time, urllib.request, urllib.error
from datetime import datetime, timedelta
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080").rstrip("/")
T0 = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
ts = lambda m: (T0 + timedelta(minutes=m)).isoformat()

def post(ev):
    req = urllib.request.Request(BASE + "/decide", data=json.dumps(ev).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())

def cust(n=1, **over):
    return {"id": f"C-{n}", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900, "last_active_days": 2,
            "avg_monthly_out": 30000, "home_geo": "Dhaka", **over}
def tr(m, amt, cp="X-1", a=1, rail="NPSB", dev="D-1", geo="Dhaka", fs=None, memo=None, **c):
    return {"m": m, "type": "TRANSFER", "customer": cust(a, **c), "account_id": f"A-{a}", "amount": amt, "rail": rail, "device_id": dev,
            "geo": geo, "memo": memo, "counterparty": {"account_id": cp, "bank": "City Bank", "name": "Payee", "first_seen": fs}}
def card(m, amt, k="K-1", a=1, cat="GROCERY", country="BD", mode="POS"):
    return {"m": m, "type": "CARD_TXN", "customer": cust(a), "account_id": f"A-{a}", "amount": amt, "card_id": k, "entry_mode": mode,
            "merchant": {"id": "M-1", "category": cat, "country": country}}
def cash(m, amt, agent="AG-1", a=1): return {"m": m, "type": "MFS_CASHOUT", "customer": cust(a), "account_id": f"A-{a}", "amount": amt, "agent_id": agent, "geo": "Dhaka", "memo": None}
def bill(m, amt, a=1): return {"m": m, "type": "BILL_PAY", "customer": cust(a), "account_id": f"A-{a}", "amount": amt, "biller_category": "GAS"}
def salary(m, amt, a=1): return {"m": m, "type": "SALARY_CREDIT", "customer": cust(a), "account_id": f"A-{a}", "amount": amt, "source": "Employer"}
def remit(m, amt, a=1): return {"m": m, "type": "REMITTANCE_IN", "customer": cust(a), "account_id": f"A-{a}", "amount": amt, "source_country": "SA"}
def login(m, good=True, dev="D-1", a=1): return {"m": m, "type": "LOGIN", "customer": cust(a), "device_id": dev, "geo": "Dhaka", "success": good}
def sim(m, a=1): return {"m": m, "type": "SIM_SWAP", "customer": cust(a)}
def reset(m, a=1): return {"m": m, "type": "PASSWORD_RESET", "customer": cust(a), "device_id": "D-9", "method": "SMS_OTP"}
def benadd(m, cp, a=1): return {"m": m, "type": "BENEFICIARY_ADD", "customer": cust(a), "beneficiary": {"account_id": cp, "bank": "City Bank", "name": "Payee"}}
def verdict(m, ref, v): return {"m": m, "type": "ANALYST_VERDICT", "ref_seq": ref, "verdict": v}
def update(m, rules): return {"m": m, "type": "RULES_UPDATE", "rules": ruleset(rules, "V-2")}
def ruleset(rules, ver="V-1"):
    return {"version": ver, "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": r[0], "priority": r[1], "enabled": (r[3] if len(r) > 3 else True), "text": r[2]} for r in rules]}
def X(d, reasons=("NONE",), matched=(), bal=None, facts=None, freeze=False):
    e = {"decision": d, "reason_codes": list(reasons), "matched_rules": list(matched), "n_actions": int(freeze)}
    if bal is not None: e["balance_after"] = bal
    if facts is not None: e["facts"] = facts
    return e
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
OUT4 = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"
KEEP, STOP = "and keep checking the rest.", "and don't check any further rules."

CASES = [
 # ---------------------------------------------------------------- EASY
 dict(lv="easy", name="E1 nothing matches -> default approve", rules=[("R-1", 1, f"If the amount is 50000 Taka or more, decline it as an account takeover {KEEP}")],
      ev=[tr(0, 1000)], exp={2: X("APPROVE", bal=99000, facts={})}),
 dict(lv="easy", name="E2 simple decline", rules=[("R-1", 1, f"If the amount is 50000 Taka or more, decline it as an account takeover {KEEP}")],
      ev=[tr(0, 60000)], exp={2: X("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-1"], 100000)}),
 dict(lv="easy", name="E3 'more than' boundary, hold reserves money", rules=[("R-1", 1, f"If the amount is more than 20000 Taka, hold it for the analysts as a social engineering scam {KEEP}")],
      ev=[tr(0, 20000), tr(1, 20001)], exp={2: X("APPROVE", bal=80000), 3: X("HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-1"], 59999)}),
 dict(lv="easy", name="E4 insufficient funds", rules=[("R-1", 1, f"If the amount is 50000 Taka or more, decline it as an account takeover {KEEP}")],
      ev=[card(0, 150000)], exp={2: X("DECLINE", ["INSUFFICIENT_FUNDS"], [], 100000)}),
 dict(lv="easy", name="E5 money-in skips the rules", rules=[("R-1", 1, f"If the amount is 1000 Taka or more, decline it as mule activity {KEEP}")],
      ev=[salary(0, 25000), remit(1, 500)], exp={2: X("APPROVE", bal=125000), 3: X("APPROVE", bal=125500)}),
 dict(lv="easy", name="E6 non-money events are acknowledged", rules=[("R-1", 1, f"If the amount is 1000 Taka or more, decline it as mule activity {KEEP}")],
      ev=[login(0), sim(1)], exp={2: ACK, 3: ACK}),
 dict(lv="easy", name="E7 merchant country, missing on a transfer", rules=[("R-1", 1, f'If the merchant\'s country is not equal to "BD", decline it as card testing {KEEP}')],
      ev=[card(0, 500, country="US"), tr(1, 500), card(2, 500)],
      exp={2: X("DECLINE", ["CARD_TESTING"], ["R-1"], 100000), 3: X("APPROVE", bal=99500), 4: X("APPROVE", bal=99000)}),
 dict(lv="easy", name="E8 freeze, frozen account, credit into frozen", rules=[("R-1", 1, f"If the amount is 30000 Taka or more, decline it as an account takeover, freeze the account, {STOP}")],
      ev=[tr(0, 30000), tr(1, 100), salary(2, 500)],
      exp={2: X("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-1"], 100000, freeze=True), 3: X("DECLINE", ["ACCOUNT_FROZEN"], [], 100000), 4: X("APPROVE", bal=100500)}),
 dict(lv="easy", name="E9 customer segment", rules=[("R-1", 1, f"If the customer is a student and the amount is at least 5000 Taka, hold it for the analysts as a social engineering scam {KEEP}")],
      ev=[tr(0, 5000, segment="STUDENT"), tr(1, 5000)], exp={2: X("HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-1"], 95000), 3: X("APPROVE", bal=90000)}),
 dict(lv="easy", name="E10 disabled rule is ignored", rules=[("R-1", 1, f"If the amount is 100 Taka or more, decline it as mule activity {KEEP}", False)],
      ev=[tr(0, 500)], exp={2: X("APPROVE", bal=99500, facts={})}),
 # ---------------------------------------------------------------- MEDIUM
 dict(lv="medium", name="M1 velocity window incl. exact edge", rules=[("R-1", 1, f"If the account has already made 3 or more {OUT4} in the 10 minutes before this one, hold it for the analysts as an account takeover {KEEP}")],
      ev=[tr(0, 100), card(2, 100), bill(5, 100), tr(10, 100), tr(11, 100), tr(16, 100)],
      exp={5: X("HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], 99600, {"f.out_count_10m": 3}), 6: X("HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], 99500, {"f.out_count_10m": 3}),
           7: X("APPROVE", bal=99400, facts={"f.out_count_10m": 2})}),
 dict(lv="medium", name="M2 SIM swap + failed logins", rules=[("R-1", 1, f"If the customer's SIM was swapped 60 minutes ago or less and the customer has failed to log in 2 or more times in the 45 minutes before this event, decline it as an account takeover, freeze the account, {STOP}")],
      ev=[login(0, False), login(10, False), sim(20), tr(30, 5000)],
      exp={5: X("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-1"], 100000, {"f.mins_since_sim_swap": 10, "f.failed_logins_45m": 2}, True)}),
 dict(lv="medium", name="M3 priority and stop", rules=[("R-2", 2, f"If the amount is 500 Taka or more, decline it as mule activity {KEEP}"),
      ("R-1", 1, f"If the amount is 1000 Taka or more, approve it with no fraud reason {STOP}")],
      ev=[tr(0, 2000), tr(1, 700)], exp={2: X("APPROVE", ["NONE"], ["R-1"], 98000), 3: X("DECLINE", ["MULE_ACTIVITY"], ["R-2"], 98000)}),
 dict(lv="medium", name="M4 analyst verdicts on holds", rules=[("R-1", 1, f"If the amount is 10000 Taka or more, hold it for the analysts as mule activity {KEEP}")],
      ev=[tr(0, 10000), verdict(1, 2, "FRAUD"), tr(2, 500), tr(3, 20000), verdict(4, 5, "LEGIT"), tr(5, 100)],
      exp={2: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 90000), 3: ACK, 4: X("APPROVE", bal=99500), 5: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 79500), 7: X("APPROVE", bal=79400)}),
 dict(lv="medium", name="M5 hold capacity per clock hour", cap=1, rules=[("R-1", 1, f"If the amount is 1000 Taka or more, hold it for the analysts as mule activity {KEEP}")],
      ev=[tr(0, 1000), tr(1, 1000), tr(61, 1000)],
      exp={2: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 99000), 3: X("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-1"], 98000), 4: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 97000)}),
 dict(lv="medium", name="M6 internal transfer credits the receiver", rules=[("R-1", 1, f"If the amount is 90000 Taka or more, decline it as mule activity {KEEP}")],
      ev=[tr(0, 30000, cp="A-2", rail="INTERNAL"), bill(1, 75000, a=2)], exp={2: X("APPROVE", bal=70000), 3: X("APPROVE", bal=5000)}),
 dict(lv="medium", name="M7 memo contains (Bangla, case, missing)", rules=[("R-1", 1, f'If the memo contains any of these, ignoring case: "OTP", "বিকাশ", decline it as a social engineering scam {KEEP}')],
      ev=[tr(0, 100, memo="please send otp now"), tr(1, 100, memo="বিকাশ থেকে বলছি"), tr(2, 100), card(3, 100)],
      exp={2: X("DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["R-1"], 100000), 3: X("DECLINE", ["SOCIAL_ENGINEERING_SCAM"], ["R-1"], 100000), 4: X("APPROVE", bal=99900), 5: X("APPROVE", bal=99800)}),
 dict(lv="medium", name="M8 new payee + percent of monthly average", bal1=500000,
      rules=[("R-1", 1, f"If it's a transfer to a payee the customer has never paid before and the amount is 200 percent of the customer's average monthly outgoing or more, hold it for the analysts as a social engineering scam {KEEP}")],
      ev=[tr(0, 60000), tr(1, 59999), tr(2, 90000, fs="2026-01-01")],
      exp={2: X("HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-1"], 440000, {"counterparty.is_new": True, "txn.amount_pct_of_monthly_avg": 200}),
           3: X("APPROVE", bal=380001, facts={"counterparty.is_new": True, "txn.amount_pct_of_monthly_avg": 199}),
           4: X("APPROVE", bal=290001, facts={"counterparty.is_new": False, "txn.amount_pct_of_monthly_avg": 300})}),
 dict(lv="medium", name="M9 card testing with small payments", rules=[("R-1", 1, f"If the number of earlier card payments of 100 Taka or less on the same card in the 10 minutes before this one is 3 or more, decline it as card testing, freeze the account, {STOP}")],
      ev=[card(0, 50), card(1, 60), card(2, 100), card(3, 5000)],
      exp={4: X("APPROVE", bal=99790, facts={"f.small_card_10m": 2}), 5: X("DECLINE", ["CARD_TESTING"], ["R-1"], 99790, {"f.small_card_10m": 3}, True)}),
 dict(lv="medium", name="M10 rules update mid-night, old answer replayed", rules=[("R-1", 1, f"If the amount is 5000 Taka or more, decline it as mule activity {KEEP}")],
      ev=[tr(0, 6000), update(1, [("R-2", 1, f"If the amount is 50000 Taka or more, hold it for the analysts as mule activity {KEEP}")]), tr(2, 6000)],
      exp={2: X("DECLINE", ["MULE_ACTIVITY"], ["R-1"], 100000), 3: ACK, 4: X("APPROVE", bal=94000)}),
 # ---------------------------------------------------------------- HARD
 dict(lv="hard", name="H1 three rules match, tie by id, strictest wins, freeze", rules=[
      ("R-3", 3, f"If the amount is 2000 Taka or more, decline it as an account takeover, freeze the account, {KEEP}"),
      ("R-2", 2, f"If the amount is 2000 Taka or more, decline it as mule activity {KEEP}"),
      ("R-10", 2, f"If the amount is 1000 Taka or more, hold it for the analysts as card testing {KEEP}")],
      ev=[tr(0, 1500), tr(1, 2500), tr(2, 100)],
      exp={2: X("HOLD", ["CARD_TESTING"], ["R-10"], 98500), 3: X("DECLINE", ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"], ["R-10", "R-2", "R-3"], 98500, freeze=True),
           4: X("DECLINE", ["ACCOUNT_FROZEN"], [], 98500)}),
 dict(lv="hard", name="H2 sum that counts the current event, exact edge", rules=[("R-1", 1, f"If the total amount of {OUT4} from the same account in the 30 minutes before this one, counting this one too, is 50000 Taka or more, hold it for the analysts as mule activity {KEEP}")],
      ev=[tr(0, 20000), cash(10, 10000), tr(30, 20000), tr(31, 19999)],
      exp={3: X("APPROVE", bal=70000, facts={"f.out_sum_30m_inc": 30000}), 4: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 50000, {"f.out_sum_30m_inc": 50000}),
           5: X("APPROVE", bal=30001, facts={"f.out_sum_30m_inc": 49999})}),
 dict(lv="hard", name="H3 mule fan-in across three accounts", rules=[("R-1", 1, f"If the number of different accounts that sent transfers to the same payee account in the 60 minutes before this event, counting this one, is 3 or more, hold it for the analysts as mule activity {KEEP}")],
      ev=[tr(0, 100, "X-9"), tr(1, 100, "X-9", a=2), tr(2, 100, "X-9", a=3), tr(3, 100, "X-9"), tr(4, 100, "X-8")],
      exp={2: X("APPROVE", bal=99900, facts={"f.senders_to_cp_60m": 1}), 3: X("APPROVE", bal=49900, facts={"f.senders_to_cp_60m": 2}),
           4: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 14900, {"f.senders_to_cp_60m": 3}), 5: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 99800, {"f.senders_to_cp_60m": 3}),
           6: X("APPROVE", bal=99700, facts={"f.senders_to_cp_60m": 1})}),
 dict(lv="hard", name="H4 nested all / not / either with a missing fact", rules=[("R-1", 1, 'Decline it as an account takeover and keep checking the rest when all of these hold: the customer\'s password was reset 30 minutes ago or less; it is not the case that the customer last logged in successfully 10 minutes ago or less; either the amount is 10000 Taka or more or the device used is something other than "D-1".')],
      ev=[reset(0), tr(5, 2000), tr(6, 2000, dev="D-7"), login(7), tr(8, 15000), tr(40, 15000)],
      exp={3: X("APPROVE", bal=98000, facts={"f.mins_since_reset": 5, "f.mins_since_login": None}), 4: X("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-1"], 98000, {"f.mins_since_reset": 6, "f.mins_since_login": None}),
           6: X("APPROVE", bal=83000, facts={"f.mins_since_reset": 8, "f.mins_since_login": 1}), 7: X("APPROVE", bal=68000, facts={"f.mins_since_reset": 40, "f.mins_since_login": 33})}),
 dict(lv="hard", name="H5 fraud verdict marks the payee; beneficiary add", rules=[
      ("R-1", 1, f"If the payee is one the bank's analysts have confirmed as a fraudster, decline it as mule activity, freeze the account, {STOP}"),
      ("R-2", 2, f"If the customer added this payee as a beneficiary 10 minutes ago or less and the amount is 5000 Taka or more, hold it for the analysts as a social engineering scam {KEEP}")],
      ev=[benadd(0, "X-5"), tr(5, 6000, "X-5"), verdict(6, 3, "FRAUD"), tr(7, 100, "X-5", a=2), tr(8, 100, "X-6"), tr(9, 100, "X-5")],
      exp={3: X("HOLD", ["SOCIAL_ENGINEERING_SCAM"], ["R-2"], 94000, {"counterparty.confirmed_fraud": False, "counterparty.mins_since_beneficiary_add": 5}),
           5: X("DECLINE", ["MULE_ACTIVITY"], ["R-1"], 50000, {"counterparty.confirmed_fraud": True, "counterparty.mins_since_beneficiary_add": None}, True),
           6: X("APPROVE", bal=99900, facts={"counterparty.confirmed_fraud": False, "counterparty.mins_since_beneficiary_add": None}),
           7: X("DECLINE", ["MULE_ACTIVITY"], ["R-1"], 99900, {"counterparty.confirmed_fraud": True, "counterparty.mins_since_beneficiary_add": 9}, True)}),
 dict(lv="hard", name="H6 out-of-order pair, lost event, late copy", ooo=[(3, 4)], lost=[6],
      rules=[("R-1", 1, f"If the account has already made 1 or more {OUT4} in the 10 minutes before this one, hold it for the analysts as an account takeover {KEEP}")],
      ev=[login(0), tr(1, 100), tr(2, 100), tr(3, 100), tr(4, 100), tr(20, 100), tr(25, 100)],
      exp={3: X("APPROVE", bal=99900, facts={"f.out_count_10m": 0}), 4: X("HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], 99800, {"f.out_count_10m": 1}),
           5: X("HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], 99700, {"f.out_count_10m": 2}), 7: X("APPROVE", bal=99600, facts={"f.out_count_10m": 0}),
           8: X("HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], 99500, {"f.out_count_10m": 1})}),
 dict(lv="hard", name="H7 capacity shared by accounts, verdict does not return it, hour edge", cap=2,
      rules=[("R-1", 1, f"If the amount is 1000 Taka or more, hold it for the analysts as mule activity {KEEP}")],
      ev=[tr(0, 1000), tr(1, 1000, a=2), verdict(2, 2, "LEGIT"), tr(3, 1000), tr(59, 1000), tr(60, 1000)],
      exp={2: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 99000), 3: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 49000), 5: X("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-1"], 98000),
           6: X("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-1"], 97000), 7: X("HOLD", ["MULE_ACTIVITY"], ["R-1"], 96000)}),
 dict(lv="hard", name="H8 undefined fact, neq on missing, string vs number", rules=[
      ("R-1", 1, f"If the customer's risk score is more than 80, decline it as an account takeover, freeze the account, {STOP}"),
      ("R-2", 2, f'If the merchant\'s category is not equal to "GROCERY", hold it for the analysts as card testing {KEEP}'),
      ("R-3", 3, f'If the amount is equal to the string "5000", decline it as mule activity {KEEP}')],
      ev=[tr(0, 5000), card(1, 5000, cat="FUEL"), card(2, 100)],
      exp={2: X("APPROVE", bal=95000, facts={}), 3: X("HOLD", ["CARD_TESTING"], ["R-2"], 90000), 4: X("APPROVE", bal=89900)}),
 dict(lv="hard", name="H9 dormant reactivation: hour after midnight, geo, nested either/not", rules=[("R-1", 1, "Hold it for the analysts as a dormant reactivation and keep checking the rest when both of these are true: the customer was last active 180 days or more before tonight, and either the hour on a Dhaka clock when it happened is less than 5 or it is not the case that the place where it was made is exactly the customer's home.")],
      ev=[tr(0, 1000, last_active_days=200), tr(1, 1000, geo="Sylhet", last_active_days=200), tr(130, 1000, last_active_days=200), tr(131, 1000, last_active_days=100)],
      exp={2: X("APPROVE", bal=99000, facts={"txn.hour": 22, "txn.geo_is_home": True}), 3: X("HOLD", ["DORMANT_REACTIVATION"], ["R-1"], 98000, {"txn.hour": 22, "txn.geo_is_home": False}),
           4: X("HOLD", ["DORMANT_REACTIVATION"], ["R-1"], 97000, {"txn.hour": 0, "txn.geo_is_home": True}), 5: X("APPROVE", bal=96000, facts={"txn.hour": 0, "txn.geo_is_home": True})}),
 dict(lv="hard", name="H10 burst of 20 shuffled concurrent payments drains the account in order", burst=True,
      rules=[("R-1", 1, f"If the amount is 50000 Taka or more, decline it as an account takeover {KEEP}")],
      ev=[card(i, 1000, a=3) for i in range(20)],
      exp={i + 1: (X("APPROVE", bal=15000 - 1000 * i) if i <= 15 else X("DECLINE", ["INSUFFICIENT_FUNDS"], [], 0)) for i in range(1, 21)}),
]

def run(c, n):
    sid, fails, got = f"L-{int(time.time()*1000)}-{n}", [], {}
    def E(seq, e): return {"session_id": sid, "seq": seq, "ts": ts(e["m"]), "received_at": ts(e["m"]), **{k: v for k, v in e.items() if k != "m"}}
    st, b = post({"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(-1), "received_at": ts(-1), "config": {
        "night_start": ts(-1), "night_end": ts(400), "hold_capacity_per_hour": c.get("cap", 5), "gap_timeout_ms": 1500, "rules": ruleset(c["rules"]),
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": c.get("bal1", 100000)}, {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
                     {"account_id": "A-3", "customer_id": "C-3", "balance": 15000}]}})
    if st != 200: return [f"SESSION_START -> {st} {b}"]
    evs = {i + 2: E(i + 2, e) for i, e in enumerate(c["ev"])}
    def send(seq, delay=0.0):
        time.sleep(delay); got[seq] = post(evs[seq])
    lost, second = set(c.get("lost", [])), {b: a for a, b in c.get("ooo", [])}
    if c.get("burst"):
        order = list(evs); random.shuffle(order)
        th = [threading.Thread(target=send, args=(s, random.random() * 0.08)) for s in order]
        [t.start() for t in th]; [t.join() for t in th]
    else:
        for seq in sorted(evs):
            if seq in lost or seq in second: continue
            late = [b for a, b in c.get("ooo", []) if a == seq]
            if late:   # the later seq goes out first, the earlier one 50 ms after it
                th = [threading.Thread(target=send, args=(late[0],)), threading.Thread(target=send, args=(seq, 0.05))]
                [t.start() for t in th]; [t.join() for t in th]
            else: send(seq)
    for seq in sorted(lost):
        st, b = post(evs[seq])
        if (st, b.get("error")) != (409, "STALE_SEQ"): fails.append(f"late seq {seq}: {st} {b}")
    for seq, exp in sorted(c["exp"].items()):
        st, b = got.get(seq, (None, {}))
        if st != 200: fails.append(f"seq {seq}: status {st} {b}"); continue
        if exp is ACK:
            if b != ACK: fails.append(f"seq {seq}: {b} != ACK")
            continue
        for k, v in exp.items():
            g = len(b.get("actions", [])) if k == "n_actions" else b.get(k, {} if k == "facts" else None)
            if g != v: fails.append(f"seq {seq} {k}: got {g!r}, expected {v!r}")
    first = min(c["exp"])
    if post({**evs[first], "received_at": ts(399)}) != got[first]: fails.append(f"duplicate of seq {first} (other received_at) answered differently")
    st, b = post({**evs[first], "ts": ts(398)})
    if (st, b.get("error")) != (409, "PAYLOAD_MISMATCH"): fails.append(f"same seq {first} with another payload: {st} {b}")
    return fails

tot = {}
for n, c in enumerate(CASES):
    f = run(c, n)
    p = tot.setdefault(c["lv"], [0, 0]); p[1] += 1; p[0] += not f
    if f:
        print(f"FAIL {c['name']}")
        for x in f: print("     ", x[:300])
print("  ".join(f"{k}: {a}/{b}" for k, (a, b) in tot.items()))
