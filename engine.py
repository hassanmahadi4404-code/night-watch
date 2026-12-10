"""Night Watch core: per-night state, ledger, decision pipeline, features, rule evaluation."""
import threading
import unicodedata
from datetime import date

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")
SEV = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

KEYS = {"account": ("account_id",), "customer": ("customer", "id"), "card": ("card_id",),
        "device": ("device_id",), "payee": ("counterparty", "account_id")}


def get(ev, path):
    cur = ev
    for p in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
        if cur is None:
            return None
    return cur


def isint(x):
    return isinstance(x, int) and not isinstance(x, bool)


def same(a, b):
    """Equal with strict JSON typing (booleans are not numbers)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


FILTERS = {
    None: lambda e: True,
    "big": lambda e: isint(e.get("amount")) and e["amount"] >= 10000,
    "small": lambda e: isint(e.get("amount")) and e["amount"] <= 100,
    "fail": lambda e: e.get("success") is False,
    "ok": lambda e: e.get("success") is True,
    "newcp": lambda e: get(e, ("counterparty", "first_seen")) is None,
}

# name -> (kind, types, key, window_minutes, includes_current, filter, field)
F = {}


def _f(name, kind, types, key, win=None, inc=False, filt=None, field=None):
    F[name] = (kind, types, key, win, inc, filt, field)


T, M, C, B, L = ("TRANSFER",), ("MFS_CASHOUT",), ("CARD_TXN",), ("BILL_PAY",), ("LOGIN",)
AMT = ("amount",)
_f("f.agents_90m", "distinct", M, "account", 90, True, None, ("agent_id",))
_f("f.bills_20m", "count", B, "account", 20)
_f("f.card_30m", "count", C, "card", 30)
_f("f.card_cnt_5m", "count", C, "card", 5)
_f("f.card_count_10m", "count", C, "card", 10)
_f("f.card_max_120m", "max", C, "card", 120, True)
_f("f.card_max_30m", "max", C, "card", 30)
_f("f.card_txn_15m", "count", C, "card", 15)
_f("f.cash_count_60m", "count", M, "customer", 60)
_f("f.cash_max_45m", "max", M, "account", 45)
_f("f.cashouts_10m", "count", M, "account", 10)
_f("f.cp_senders_30m", "distinct", T, "payee", 30, True, None, ("account_id",))
_f("f.cust_amt_60m", "sum", T + L, "customer", 60)
_f("f.dev_big_60m", "count", T + M, "device", 60, False, "big")
_f("f.dev_fail_30m", "count", L, "device", 30, False, "fail")
_f("f.dev_people_60m", "distinct", L + T, "device", 60, False, None, ("customer", "id"))
_f("f.devices_60m", "distinct", L, "customer", 60, False, None, ("device_id",))
_f("f.failed_25m", "count", L, "customer", 25, False, "fail")
for _n in (20, 30, 45, 60):
    _f(f"f.failed_logins_{_n}m", "count", L, "customer", _n, False, "fail")
_f("f.last_memo", "last", T, "account", field=("memo",))
_f("f.last_out_memo", "last", T + M, "account", field=("memo",))
_f("f.last_reset_method", "last", ("PASSWORD_RESET",), "customer", field=("method",))
_f("f.mins_since_device_change", "since", ("DEVICE_CHANGE",), "customer")
_f("f.mins_since_fail", "since", L, "customer", filt="fail")
_f("f.mins_since_login", "since", L, "customer", filt="ok")
_f("f.mins_since_out", "since", OUT, "account")
_f("f.mins_since_reset", "since", ("PASSWORD_RESET",), "customer")
_f("f.mins_since_sim_swap", "since", ("SIM_SWAP",), "customer")
_f("f.new_device", "last", ("DEVICE_CHANGE",), "customer", field=("new_device_id",))
_f("f.out_cnt_60m", "count", OUT, "account", 60)
for _n in (10, 15, 20, 25, 30):
    _f(f"f.out_count_{_n}m", "count", OUT, "account", _n)
_f("f.out_new_sum_90m", "sum", T, "account", 90, False, "newcp")
_f("f.out_sum_30m_inc", "sum", OUT, "account", 30, True)
for _n in (15, 30, 60, 90):
    _f(f"f.out_sum_{_n}m", "sum", OUT, "account", _n)
_f("f.payers_60m", "distinct", T, "payee", 60, False, None, ("account_id",))
_f("f.senders_15m", "distinct", T, "payee", 15, True, None, ("account_id",))
_f("f.senders_to_cp_60m", "distinct", T, "payee", 60, True, None, ("account_id",))
_f("f.small_card_10m", "count", C, "card", 10, False, "small")
_f("f.tr_max_60m", "max", T, "account", 60)

BUILTINS = ("account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
            "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
            "counterparty.mins_since_beneficiary_add")

EVENT_FIELDS = set("""type amount account_id customer.id customer.segment customer.age_band
customer.account_age_days customer.last_active_days customer.avg_monthly_out customer.home_geo
geo device_id rail memo counterparty.account_id counterparty.bank counterparty.name
counterparty.first_seen agent_id card_id merchant.id merchant.category merchant.country entry_mode
biller_category source source_country success old_device_id new_device_id method
beneficiary.account_id beneficiary.bank beneficiary.name ref_seq verdict""".split())


def feature(name, ev, hist):
    kind, types, key, win, inc, filt, field = F[name]
    kp = KEYS[key]
    kv = get(ev, kp)
    if kv is None:
        return None
    t = ev["_t"]
    fl = FILTERS[filt]
    lo = t - win * 60 if win is not None else None
    cands = [e for e in hist if e["type"] in types and same(get(e, kp), kv) and fl(e)
             and (lo is None or lo <= e["_t"] <= t)]
    if inc and ev["type"] in types and fl(ev):
        cands.append(ev)
    if kind == "count":
        return len(cands)
    if kind == "distinct":
        vals = {(type(v).__name__, v) for v in (get(e, field) for e in cands)
                if v is not None and not isinstance(v, (dict, list))}
        return len(vals)
    if kind == "sum":
        return sum(e["amount"] for e in cands if isint(e.get("amount")))
    if kind == "max":
        a = [e["amount"] for e in cands if isint(e.get("amount"))]
        return max(a) if a else None
    if not cands:
        return None
    if kind == "last":
        return get(cands[-1], field)
    return (t - cands[-1]["_t"]) // 60  # since


def builtin(name, ev, s, bal):
    ty = ev["type"]
    if ty not in OUT:
        return None
    tr = ty == "TRANSFER"
    if name == "account.balance":
        return bal
    if name == "txn.hour":
        return int(ev["ts"][11:13])
    if name == "txn.geo_is_home":
        g = ev.get("geo")
        return None if g is None else g == get(ev, ("customer", "home_geo"))
    if name == "txn.amount_pct_of_monthly_avg":
        avg = get(ev, ("customer", "avg_monthly_out"))
        return ev["amount"] * 100 // max(1, avg if isint(avg) else 0)
    if not tr:
        return None
    cp = get(ev, ("counterparty", "account_id"))
    fs = get(ev, ("counterparty", "first_seen"))
    if name == "counterparty.is_new":
        return fs is None
    if name == "counterparty.first_seen_days":
        if fs is None:
            return None
        try:
            return (date.fromisoformat(ev["ts"][:10]) - date.fromisoformat(fs)).days
        except Exception:
            return None
    if name == "counterparty.confirmed_fraud":
        return cp in s.fraud
    if name == "counterparty.mins_since_beneficiary_add":
        cid = get(ev, ("customer", "id"))
        for e in reversed(s.hist):
            if (e["type"] == "BENEFICIARY_ADD" and same(get(e, ("customer", "id")), cid)
                    and same(get(e, ("beneficiary", "account_id")), cp)):
                return (ev["_t"] - e["_t"]) // 60
        return None
    return None


def known(name):
    return name in F or name in BUILTINS or (name.startswith("event.") and name[6:] in EVENT_FIELDS)


def _norm(x):
    return unicodedata.normalize("NFC", x).lower()


def leaf(v, op, val):
    if op == "is_missing":
        return v is None
    if v is None:
        return False
    if op in ("eq", "neq"):
        if isinstance(v, bool) != isinstance(val, bool):
            return False
        if isinstance(v, (int, float)) and isinstance(val, (int, float)):
            return (v == val) == (op == "eq")
        if type(v) is not type(val):
            return False
        return (v == val) == (op == "eq")
    if op in ("gt", "gte", "lt", "lte"):
        if not isint(v) or not isint(val):
            return False
        return {"gt": v > val, "gte": v >= val, "lt": v < val, "lte": v <= val}[op]
    if op in ("in", "not_in"):
        if not isinstance(val, list):
            return False
        hit = any(same(v, x) for x in val)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(v, str) or not isinstance(val, list):
            return False
        nv = _norm(v)
        return any(isinstance(x, str) and _norm(x) in nv for x in val)
    return False


def cond_facts(c, out):
    if not isinstance(c, dict):
        return
    if "fact" in c:
        if c["fact"] not in out:
            out.append(c["fact"])
    for k in ("all", "any"):
        for ch in c.get(k) or []:
            cond_facts(ch, out)
    if "not" in c:
        cond_facts(c["not"], out)


class Session:
    def __init__(self, config):
        self.cv = threading.Condition()
        self.next_seq = 1
        self.payloads, self.pending, self.responses = {}, {}, {}
        self.compiling = set()
        self.accounts = {a["account_id"] for a in config["accounts"]}
        self.bal = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.cap = config["hold_capacity_per_hour"]
        self.gap = config["gap_timeout_ms"] / 1000.0
        self.default = {"decision": "APPROVE", "reason": "NONE"}
        self.rules, self.fact_names, self.ruleset = [], [], None
        self.frozen, self.fraud = set(), set()
        self.holds_used, self.open_holds = {}, {}
        self.hist, self.by_seq = [], {}

    def set_rules(self, ruleset, compiled):
        """compiled: {rule_id: compiled rule}; None means compilation failed (no rules)."""
        self.ruleset = ruleset
        d = ruleset.get("default") or {}
        self.default = {"decision": d.get("decision", "APPROVE"), "reason": d.get("reason", "NONE")}
        rules = []
        if compiled is not None:
            for r in ruleset.get("rules") or []:
                if r.get("enabled") and r.get("id") in compiled:
                    rules.append((r.get("priority", 0), r["id"], compiled[r["id"]]))
        rules.sort(key=lambda x: (x[0], x[1]))
        self.rules = [r[2] for r in rules]
        names = []
        for r in self.rules:
            cond_facts(r["when"], names)
        self.fact_names = [n for n in names if not n.startswith("event.") and known(n)]

    # ---- evaluation ----
    def fact(self, name, ev, bal, cache):
        if name in cache:
            return cache[name]
        if name.startswith("event."):
            p = name[6:]
            v = get(ev, tuple(p.split("."))) if p in EVENT_FIELDS else None
        elif name in F:
            v = feature(name, ev, self.hist)
        elif name in BUILTINS:
            v = builtin(name, ev, self, bal)
        else:
            v = None
        cache[name] = v
        return v

    def ev_cond(self, c, ev, bal, cache):
        if "fact" in c:
            return leaf(self.fact(c["fact"], ev, bal, cache), c.get("op"), c.get("value"))
        if "all" in c:
            return all(self.ev_cond(x, ev, bal, cache) for x in c["all"])
        if "any" in c:
            return any(self.ev_cond(x, ev, bal, cache) for x in c["any"])
        if "not" in c:
            return not self.ev_cond(c["not"], ev, bal, cache)
        return False

    # ---- event processing (called in seq order, under self.cv) ----
    def process(self, ev):
        ty = ev["type"]
        if ty == "RULES_UPDATE":
            comp = ev.get("_compiled")
            if comp is None:
                resp = (422, {"error": "COMPILATION_FAILED"})
            else:
                self.set_rules(ev["rules"], comp)
                resp = (200, dict(ACK))
        elif ty == "ANALYST_VERDICT":
            self.verdict(ev)
            resp = (200, dict(ACK))
        elif ty in MONEY_IN or ty in OUT:
            resp = (200, self.money(ev))
        else:
            resp = (200, dict(ACK))
        self.hist.append(ev)
        self.by_seq[ev["seq"]] = ev
        return resp

    def verdict(self, ev):
        ref = self.by_seq.get(ev["ref_seq"])
        if ref is None:
            return
        if ref["type"] == "TRANSFER" and ev["verdict"] == "FRAUD":
            cp = get(ref, ("counterparty", "account_id"))
            if cp is not None:
                self.fraud.add(cp)
        h = self.open_holds.pop(ref["seq"], None)
        if h:
            acct, amt, internal = h
            if ev["verdict"] == "FRAUD":
                self.bal[acct] += amt
            elif internal is not None:
                self.bal[internal] += amt

    def money(self, ev):
        ty, acct, amt = ev["type"], ev["account_id"], ev["amount"]
        r = {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
        if ty in MONEY_IN:
            self.bal[acct] += amt
            r["explanation"] = "Incoming money is always credited."
        elif acct in self.frozen:
            r.update(decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"],
                     explanation="DECLINE: the source account is frozen.")
        elif self.bal[acct] < amt:
            r.update(decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"],
                     explanation=f"DECLINE: available balance {self.bal[acct]} is lower than {amt}.")
        else:
            self.rule_engine(ev, r)
        r["balance_after"] = self.bal[acct]
        return r

    def rule_engine(self, ev, r):
        acct, amt = ev["account_id"], ev["amount"]
        bal, cache = self.bal[acct], {}
        matched = []
        for rule in self.rules:
            if self.ev_cond(rule["when"], ev, bal, cache):
                matched.append(rule)
                if rule.get("stop"):
                    break
        facts = {n: self.fact(n, ev, bal, cache) for n in self.fact_names}
        if matched:
            decision = max((m["then"]["decision"] for m in matched), key=lambda d: SEV[d])
            reasons = []  # organisers' clarification: only the rules whose decision is the winning one
            for m in matched:
                rc = m["then"].get("reason", "NONE")
                if m["then"]["decision"] == decision and rc not in reasons:
                    reasons.append(rc)
            reasons = reasons or ["NONE"]
        else:
            decision, reasons = self.default["decision"], [self.default["reason"]]
        ids = [m["id"] for m in matched]
        why = f"{decision} by {', '.join(ids)}" if ids else f"{decision} by default (no rule matched)"
        actions = []
        if decision == "HOLD":
            hk = ev["ts"][:13]
            if self.holds_used.get(hk, 0) >= self.cap:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                why += "; analyst capacity for this hour is used up, so APPROVE"
            else:
                self.holds_used[hk] = self.holds_used.get(hk, 0) + 1
        if decision == "DECLINE" and any(
                m["then"]["decision"] == "DECLINE" and m["then"].get("freeze") for m in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)
            why += "; account frozen"
        internal = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            internal = get(ev, ("counterparty", "account_id"))
        if decision == "APPROVE":
            self.bal[acct] -= amt
            if internal is not None:
                self.bal[internal] += amt
        elif decision == "HOLD":
            self.bal[acct] -= amt
            self.open_holds[ev["seq"]] = (acct, amt, internal)
        fx = ", ".join(f"{k}={'null' if v is None else str(v).lower() if isinstance(v, bool) else v}"
                       for k, v in facts.items())
        r.update(decision=decision, reason_codes=reasons, matched_rules=ids, actions=actions,
                 facts=facts,
                 explanation=f"{why} ({', '.join(reasons)}); facts: {fx or 'none'}.")
