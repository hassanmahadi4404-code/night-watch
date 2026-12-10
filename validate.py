"""Request validation. Returns an error code string or None."""
import re
from datetime import datetime, date

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGES = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY = {"ONLINE", "POS"}
VERDICT = {"FRAUD", "LEGIT"}
MISSING, INVALID = "MISSING_FIELD", "INVALID_FIELD"

CUST = [("customer", "obj"), ("customer.id", "str"), ("customer.segment", SEGMENTS),
        ("customer.age_band", AGES), ("customer.account_age_days", "int0"),
        ("customer.last_active_days", "int0"), ("customer.avg_monthly_out", "int0"),
        ("customer.home_geo", "str")]
MONEY = [("account_id", "str"), ("amount", "amount")]
CP = [("counterparty", "obj"), ("counterparty.account_id", "str"), ("counterparty.bank", "str"),
      ("counterparty.name", "str"), ("counterparty.first_seen", "date?")]
SPEC = {
    "ANALYST_VERDICT": [("ref_seq", "int1"), ("verdict", VERDICT)],
    "BENEFICIARY_ADD": CUST + [("beneficiary", "obj"), ("beneficiary.account_id", "str"),
                               ("beneficiary.bank", "str"), ("beneficiary.name", "str")],
    "BILL_PAY": CUST + MONEY + [("biller_category", "str")],
    "CARD_TXN": CUST + MONEY + [("card_id", "str"), ("merchant", "obj"), ("merchant.id", "str"),
                                ("merchant.category", "str"), ("merchant.country", "str"),
                                ("entry_mode", ENTRY)],
    "DEVICE_CHANGE": CUST + [("old_device_id", "str"), ("new_device_id", "str")],
    "LOGIN": CUST + [("device_id", "str"), ("geo", "str"), ("success", "bool")],
    "MFS_CASHOUT": CUST + MONEY + [("agent_id", "str"), ("geo", "str"), ("memo", "str?")],
    "PASSWORD_RESET": CUST + [("device_id", "str"), ("method", "str")],
    "REMITTANCE_IN": CUST + MONEY + [("source_country", "str")],
    "RULES_UPDATE": [("rules", "obj")],
    "SALARY_CREDIT": CUST + MONEY + [("source", "str")],
    "SESSION_END": [],
    "SESSION_START": [("config", "obj"), ("config.night_start", "ts"), ("config.night_end", "ts"),
                      ("config.hold_capacity_per_hour", "int0"), ("config.gap_timeout_ms", "int0"),
                      ("config.accounts", "list"), ("config.rules", "obj")],
    "SIM_SWAP": CUST,
    "TRANSFER": CUST + MONEY + [("rail", RAILS), ("device_id", "str"), ("geo", "str")] + CP
                + [("memo", "str?")],
}
MONEY_TYPES = {"BILL_PAY", "CARD_TXN", "MFS_CASHOUT", "REMITTANCE_IN", "SALARY_CREDIT", "TRANSFER"}


def isint(x):
    return isinstance(x, int) and not isinstance(x, bool)


def parse_ts(x):
    if not isinstance(x, str) or not TS_RE.match(x):
        return None
    try:
        return int(datetime.fromisoformat(x).timestamp())
    except Exception:
        return None


def check(v, kind):
    """v is present and not None."""
    if isinstance(kind, set):
        return isinstance(v, str) and v in kind
    if kind in ("str", "str?"):
        return isinstance(v, str)
    if kind == "obj":
        return isinstance(v, dict)
    if kind == "list":
        return isinstance(v, list)
    if kind == "bool":
        return isinstance(v, bool)
    if kind == "int0":
        return isint(v) and v >= 0
    if kind in ("int1", "amount"):
        return isint(v) and v >= 1
    if kind == "ts":
        return parse_ts(v) is not None
    if kind == "date?":
        if not isinstance(v, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            return False
        try:
            date.fromisoformat(v)
            return True
        except Exception:
            return False
    return True


def fields(ev, spec):
    missing = invalid = False
    for path, kind in spec:
        cur, absent = ev, False
        parts = path.split(".")
        for i, p in enumerate(parts):
            if not isinstance(cur, dict):
                absent = True  # parent problem is reported on the parent itself
                cur = None
                break
            if p not in cur:
                absent = True
                cur = None
                break
            cur = cur[p]
            if cur is None and i < len(parts) - 1:
                absent = True
                break
        nullable = isinstance(kind, str) and kind.endswith("?")
        if cur is None:
            if kind == "str?":
                continue
            if kind == "date?" and not absent:
                continue
            parent_ok = True
            if len(parts) > 1:
                par = ev
                for p in parts[:-1]:
                    par = par.get(p) if isinstance(par, dict) else None
                parent_ok = isinstance(par, dict)
            if parent_ok:
                missing = True
            continue
        if not check(cur, kind):
            invalid = True
    return MISSING if missing else INVALID if invalid else None


def envelope(ev):
    e = fields(ev, [("session_id", "str"), ("seq", "int1"), ("type", "str"),
                    ("ts", "ts"), ("received_at", "ts")])
    if e:
        return e
    if ev["type"] not in SPEC:
        return "UNKNOWN_TYPE"
    return None


def body(ev, accounts):
    """accounts: set of known account ids (None for SESSION_START)."""
    ty = ev["type"]
    e = fields(ev, SPEC[ty])
    if e:
        return e
    if ty == "SESSION_START":
        if ev["seq"] != 1:
            return INVALID
        seen = set()
        for a in ev["config"]["accounts"]:
            if not isinstance(a, dict):
                return INVALID
            e = fields(a, [("account_id", "str"), ("customer_id", "str"), ("balance", "int")])
            if e:
                return e
            if not isint(a["balance"]) or a["account_id"] in seen:
                return INVALID
            seen.add(a["account_id"])
        return None
    if ty in MONEY_TYPES:
        if ev["account_id"] not in accounts:
            return "UNKNOWN_ACCOUNT"
        if ty == "TRANSFER" and ev["rail"] == "INTERNAL" and ev["counterparty"]["account_id"] not in accounts:
            return "UNKNOWN_ACCOUNT"
    return None
