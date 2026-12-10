"""Hand-computed checks of every feature family, the built-in facts and operator typing (no HTTP)."""
import os, sys, unicodedata
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine import Session, leaf

BASE = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
FAILS = []
def ok(name, got, exp):
    good = got == exp and type(got) is type(exp)
    if not good: FAILS.append(name); print(f"FAIL {name}: got {got!r}, expected {exp!r}")

S = Session({"accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000000},
                          {"account_id": "A-2", "customer_id": "C-2", "balance": 500000},
                          {"account_id": "A-3", "customer_id": "C-3", "balance": 100}],
             "hold_capacity_per_hour": 2, "gap_timeout_ms": 1500})
SEQ = [1]
def mk(minute, typ, n=None, **kw):
    SEQ[0] += 1
    d = BASE + timedelta(minutes=minute)
    ev = {"seq": SEQ[0], "type": typ, "ts": d.isoformat(), "_t": int(d.timestamp())}
    if n: ev["customer"] = {"id": f"C-{n}", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
                            "last_active_days": 2, "avg_monthly_out": 30000, "home_geo": "Dhaka"}
    ev.update(kw); return ev
def tr(minute, n, amt, cp, dev="D-1", fs=None, memo=None, geo="Dhaka", rail="NPSB"):
    return mk(minute, "TRANSFER", n, account_id=f"A-{n}", amount=amt, rail=rail, device_id=dev, geo=geo, memo=memo,
              counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": fs})
def card(minute, n, amt, k="K1"):
    return mk(minute, "CARD_TXN", n, account_id=f"A-{n}", amount=amt, card_id=k, entry_mode="POS",
              merchant={"id": "M", "category": "GROCERY", "country": "BD"})
def cash(minute, n, amt, agent, **kw):
    return mk(minute, "MFS_CASHOUT", n, account_id=f"A-{n}", amount=amt, agent_id=agent, geo="Dhaka", **kw)
def facts(tag, ev, exp):
    for name, v in exp.items():
        ok(f"{tag} {name}", S.fact(name, ev, S.bal.get(ev.get("account_id")), {}), v)

S.process(tr(0, 1, 1000, "X-1", memo="rent"))
S.process(card(10, 1, 50))
r = S.process(tr(12, 3, 5000, "X-6", dev="D-9"))[1]
ok("insufficient", r["reason_codes"], ["INSUFFICIENT_FUNDS"])
e = tr(20, 1, 2000, "X-2", fs="2026-11-30")
facts("m20", e, {"f.out_count_10m": 1, "f.out_count_15m": 1, "f.out_count_20m": 2, "f.out_sum_15m": 50, "f.out_sum_30m": 1050,
    "f.out_sum_30m_inc": 3050, "f.mins_since_out": 10, "f.tr_max_60m": 1000, "f.last_memo": "rent", "f.last_out_memo": "rent",
    "f.out_new_sum_90m": 1000, "f.card_30m": None, "f.card_max_120m": None, "account.balance": 998950, "txn.hour": 22,
    "txn.geo_is_home": True, "txn.amount_pct_of_monthly_avg": 6, "counterparty.is_new": False, "counterparty.first_seen_days": 10,
    "counterparty.confirmed_fraud": False, "counterparty.mins_since_beneficiary_add": None, "f.cust_amt_60m": 1000,
    "f.mins_since_sim_swap": None, "f.failed_logins_30m": 0, "f.out_count_40m": None, "f.agents_90m": 0, "event.amount": 2000,
    "event.ts": None, "event.merchant.country": None})
S.process(e)
e = mk(21, "BILL_PAY", 3, account_id="A-3", amount=50, biller_category="GAS")
facts("m21 declined events count", e, {"f.out_count_10m": 1, "f.mins_since_out": 9, "account.balance": 100, "f.bills_20m": 0,
    "txn.geo_is_home": None, "counterparty.is_new": None})
S.process(e)
S.process(tr(30, 1, 100, "X-5"))
S.process(tr(31, 2, 100, "X-5", dev="D-2"))
e = tr(32, 3, 10, "X-5", dev="D-9")
facts("m32 payee fan-in", e, {"f.payers_60m": 2, "f.senders_to_cp_60m": 3, "f.senders_15m": 3, "f.cp_senders_30m": 3})
login = lambda m, n, dev, good: mk(m, "LOGIN", n, device_id=dev, geo="Dhaka", success=good)
for ev in (login(40, 1, "D-1", False), login(41, 1, "D-2", False), login(42, 1, "D-2", True), login(43, 2, "D-2", True),
           mk(44, "SIM_SWAP", 1), mk(45, "PASSWORD_RESET", 1, device_id="D-2", method="CALL_CENTER"),
           mk(46, "DEVICE_CHANGE", 1, old_device_id="D-1", new_device_id="D-7"),
           mk(47, "BENEFICIARY_ADD", 1, beneficiary={"account_id": "X-8", "bank": "B", "name": "N"})):
    S.process(ev)
e = tr(50, 1, 30000, "X-8", dev="D-2", geo="Sylhet", memo="gift")
facts("m50 takeover signals", e, {"f.failed_logins_20m": 2, "f.failed_25m": 2, "f.failed_logins_45m": 2, "f.mins_since_fail": 9,
    "f.mins_since_login": 8, "f.devices_60m": 2, "f.dev_fail_30m": 1, "f.dev_people_60m": 2, "f.mins_since_sim_swap": 6,
    "f.mins_since_reset": 5, "f.last_reset_method": "CALL_CENTER", "f.mins_since_device_change": 4, "f.new_device": "D-7",
    "counterparty.mins_since_beneficiary_add": 3, "counterparty.is_new": True, "counterparty.first_seen_days": None,
    "txn.geo_is_home": False, "txn.amount_pct_of_monthly_avg": 100, "f.cust_amt_60m": 3100, "f.dev_big_60m": 0,
    "f.out_count_30m": 2, "f.out_sum_60m": 3150, "f.tr_max_60m": 2000, "f.last_memo": None, "f.out_new_sum_90m": 1100})
e = tr(60, 1, 5, "X-8", dev="D-2")  # 23:00: the m0 transfer is exactly 60 minutes old -> still inside the window
facts("m60 window edge", e, {"f.out_sum_60m": 3150, "f.out_cnt_60m": 4, "txn.hour": 23, "f.failed_logins_20m": 2, "f.failed_25m": 2})
e = tr(61, 1, 5, "X-8", dev="D-2")
facts("m61 window edge", e, {"f.out_sum_60m": 2150, "f.out_cnt_60m": 3, "f.failed_logins_20m": 1, "f.mins_since_fail": 20})
S.process(cash(51, 2, 12000, "G1", memo="cash")); S.process(cash(52, 2, 3000, "G2"))
facts("m55 cash-outs", cash(55, 2, 500, "G1"), {"f.agents_90m": 2, "f.cash_count_60m": 2, "f.cashouts_10m": 2, "f.cash_max_45m": 12000,
    "f.last_out_memo": None, "f.dev_big_60m": None, "f.out_sum_30m_inc": 15600})
facts("m55 new agent counts", cash(55, 2, 500, "G3"), {"f.agents_90m": 3})
for ev in (card(56, 1, 90), card(57, 1, 100), card(58, 1, 25000)): S.process(ev)
facts("m60 cards", card(60, 1, 30), {"f.card_cnt_5m": 3, "f.card_count_10m": 3, "f.card_txn_15m": 3, "f.card_30m": 3,
    "f.small_card_10m": 2, "f.card_max_30m": 25000, "f.card_max_120m": 25000, "txn.hour": 23})
facts("m60 big card", card(60, 1, 40000), {"f.card_max_120m": 40000, "f.card_max_30m": 25000})
facts("m60 other card", card(60, 1, 30, k="K2"), {"f.card_cnt_5m": 0, "f.card_max_30m": None, "f.card_max_120m": 30})
facts("midnight", tr(125, 1, 5, "X-2", fs="2026-12-01"), {"txn.hour": 0, "counterparty.first_seen_days": 10})

nfd = unicodedata.normalize("NFD", "Café URGENT")
for name, got, exp in [
    ("neq on missing", leaf(None, "neq", 5), False), ("not_in on missing", leaf(None, "not_in", [1]), False),
    ("bool eq number", leaf(True, "eq", 1), False), ("number eq bool", leaf(1, "eq", True), False),
    ("bool neq number", leaf(True, "neq", 1), False), ("str eq int", leaf("7000", "eq", 7000), False),
    ("int eq str", leaf(7000, "eq", "7000"), False), ("gt on string", leaf("9", "gt", 1), False),
    ("gt with string value", leaf(9, "gt", "1"), False), ("gt on bool", leaf(True, "gte", 0), False),
    ("in empty", leaf("x", "in", []), False), ("not_in empty", leaf("x", "not_in", []), True),
    ("in other type", leaf(1, "in", ["1", True]), False), ("not_in other type", leaf(1, "not_in", ["1", True]), True),
    ("contains nfc+case", leaf(nfd, "contains_any", ["café", "zzz"]), True), ("contains empty string", leaf("", "contains_any", [""]), True),
    ("contains empty list", leaf("abc", "contains_any", []), False), ("contains on number", leaf(5, "contains_any", ["5"]), False),
    ("missing: null", leaf(None, "is_missing", None), True), ("missing: empty string present", leaf("", "is_missing", None), False),
    ("eq case-sensitive", leaf("Cash", "eq", "cash"), False), ("big ints", leaf(2**40, "gt", 2**40 - 1), True),
    ("neq true", leaf("a", "neq", "b"), True), ("lte negative", leaf(-6, "lt", -5), True)]:
    ok("op " + name, got, exp)
print("ALL OK" if not FAILS else f"{len(FAILS)} FAILED")
