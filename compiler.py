"""Turns the desk's spoken English rules into exact compiled rules.

Two compilers work together:
  * heuristic(): a deterministic parser built on the published wording conventions;
  * llm(): Gemini, given the full rule language + keyword table (used when GEMINI_API_KEY is set).
The LLM result is preferred when it passes sanity checks; the fixed outcome words are always
read deterministically. If the LLM is unavailable or too slow, the heuristic result is used.
"""
import json
import os
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from engine import F, BUILTINS, EVENT_FIELDS, known

def _dotenv():
    """Local convenience: read KEY=VALUE lines from a .env file next to this module (never committed)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            k, sep, v = line.strip().partition("=")
            if sep and k and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip())


_dotenv()
KEY = os.environ.get("GEMINI_API_KEY", "").strip()
MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_MODELS", "gemini-3.5-flash-lite,gemini-flash-lite-latest,gemini-3.5-flash").split(",") if m.strip()]
BUDGET = float(os.environ.get("COMPILE_BUDGET_S", "6.0"))
LATE_S = float(os.environ.get("LATE_COMPILE_S", "120"))
COOL_S = float(os.environ.get("LLM_COOLDOWN_S", "20"))
COOL = [0.0]  # no LLM calls before this monotonic time (set after a 429)
SEM = threading.BoundedSemaphore(int(os.environ.get("LLM_CONCURRENCY", "2")))
POOL = ThreadPoolExecutor(max_workers=32)
CACHE, CLOCK = {}, threading.Lock()
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = [("account takeover", "ACCOUNT_TAKEOVER"), ("mule activity", "MULE_ACTIVITY"),
           ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"), ("card testing", "CARD_TESTING"),
           ("dormant reactivation", "DORMANT_REACTIVATION"), ("no fraud reason", "NONE")]


def log(*a):
    print(time.strftime("%H:%M:%S"), "[compiler]", *a, file=sys.stderr, flush=True)


class Fail(Exception):
    pass


# ------------------------------------------------------------------ outcome (fixed words)
HOLD_W = r"(?:hold(?:ing)?\s+(?:it|this|that|the\s+(?:payment|event|transaction|transfer)|for\b)|(?:be|is|gets?)\s+held|held\s+for\b|on\s+hold)"
DEC_RE = re.compile(rf"\b(approv\w*|declin\w*|{HOLD_W})")
OUTCOME_RES = [
    r"(?:then\s+|we\s+|please\s+|it\s+(?:should|must)\s+be\s+|(?:should|must)\s+be\s+|is\s+to\s+be\s+|gets?\s+)*"
    rf"\b(?:approv\w*|declin\w*|{HOLD_W})"
    r"(?:\s+it|\s+the\s+(?:payment|event|transaction|transfer)|\s+this(?:\s+(?:one|payment|event|transaction))?)?"
    r"(?:\s+for\s+(?:the\s+)?analysts?(?:\s+to\s+(?:review|look at))?)?",
    r"(?:(?:as|for|with|citing)\s+)?(?:an?\s+|the\s+)?(?:account takeover|mule activity|social engineering scam|"
    r"card testing|dormant reactivation|no fraud reason)",
    r"(?:and\s+|also\s+)*freez\w*\s+(?:the|that|this|their)\s+account",
    r"the\s+account\s+(?:is|gets|should\s+be|must\s+be)\s+frozen",
    r"(?:and\s+|then\s+|please\s+)*(?:do\s+not|don't|never)\s+check\s+any\s+further\s+rules?",
    r"(?:and\s+|then\s+|please\s+)*keep\s+checking\s+the\s+rest(?:\s+of\s+(?:the\s+rules|them))?",
]


def outcome(low):
    decs = {"h" if m.group(1)[0] not in "ad" else m.group(1)[0] for m in DEC_RE.finditer(low)}
    if len(decs) != 1:
        raise Fail("decision word")
    decision = {"a": "APPROVE", "d": "DECLINE", "h": "HOLD"}[decs.pop()]
    reasons = [code for phrase, code in REASONS if phrase in low]
    if len(reasons) != 1:
        raise Fail("reason phrase")
    freeze = bool(re.search(r"\bfreez\w*|\bfrozen\b", low))
    stop_t = bool(re.search(r"further rules?", low))
    stop_f = bool(re.search(r"keep checking|checking the rest|check the rest", low))
    if stop_t == stop_f:
        raise Fail("stop phrase")
    then = {"decision": decision, "reason": reasons[0]}
    if decision == "DECLINE":
        then["freeze"] = freeze
    return then, stop_t


# ------------------------------------------------------------------ heuristic parser
QRE = re.compile(r'"([^"]*)"')
KIND = r"(?:an?\s+)?(?:transfers?|mfs\s+cash-?outs?|cash-?outs?|card\s+payments?|bill\s+payments?|log-?ins?)"
SEP = r"\s*(?:,\s*(?:or\s+|and\s+)?|\s+or\s+|\s+and\s+)\s*"
KLIST = re.compile(rf"\(?\s*({KIND}(?:{SEP}{KIND})+)\s*\)?")
VAL = r"(?:§q\d+§|-?\d+\b|\btrue\b|\bfalse\b|\bnull\b)"
VLIST = re.compile(rf"{VAL}(?:{SEP}{VAL})+")
FILLER = re.compile(r"^(?:and\s+|or\s+|but\s+|also\s+|plus\s+|then\s+|in addition,?\s+|additionally,?\s+|"
                    r"on top of (?:both of |all of |each of )?(?:those|that|these|this),?\s+|finally,?\s+)+")
NOT_RE = re.compile(r"^it(?:'s| is) not the case that\s+(.*)$", re.S)


def _kcode(m):
    t = m.group(1)
    code = ""
    for pat, c in ((r"transfer", "t"), (r"cash-?out", "m"), (r"card", "c"), (r"bill", "b"), (r"log-?in", "l")):
        if re.search(pat, t):
            code += c
    return f" ⟦k:{code}⟧ "


def heuristic(text):
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    Q = []

    def rep(m):
        Q.append(m.group(1))
        return f" §q{len(Q) - 1}§ "

    low = QRE.sub(rep, text).lower()
    then, stop = outcome(low)
    s = low
    for pat in OUTCOME_RES:
        s = re.sub(pat, " ⟂ ", s)
    chunks = [c for c in s.split("⟂")]
    ci = max(range(len(chunks)), key=lambda i: len(chunks[i].strip(" ,.;:")))
    cond = chunks[ci]
    if cond.lstrip(" ,").startswith(":"):
        pre = " ".join(chunks[:ci])
        cond = ("any of these" if re.search(r"\bany\b|\beither\b|at least one", pre) else "all of these") + cond.lstrip(" ,")
    cond = re.sub(r"^[\s,.;:]*(?:and\s+|but\s+|only\s+|then\s+)*(?:if|when|whenever|in case|provided that|"
                  r"as soon as|where)\b", "", cond)
    m = re.search(r"[.;]\s*([^.;]*)$", cond.rstrip(" ,.;:"))
    if m and len(m.group(1)) < 70 and not re.search(r"\d|§", m.group(1)) and not _is_leaf(m.group(1)):
        cond = cond.rstrip(" ,.;:")[:m.start()]
    cond = re.sub(r"\s+or\s+(more|less|fewer|greater|higher|lower|later|earlier|longer|older)\b", r"_or_\1", cond)
    cond = re.sub(r"missing\s+or\s+null|null\s+or\s+missing", "missing_or_null", cond)
    cond = KLIST.sub(_kcode, cond)
    cond = VLIST.sub(lambda m: " ⟦l:" + "|".join(re.findall(VAL, m.group(0))) + "⟧ ", cond)
    cond = re.sub(r",\s*(ignoring case|which is (?:never|always) (?:true|false))", r" \1", cond)
    when = parse(cond, Q)
    return {"when": when, "then": then, "stop": stop}


def _is_leaf(t):
    """A short trailing fragment is kept when it is itself a condition ("the card was used online")."""
    try:
        return not leaf_parse(clean(t), [])["fact"].startswith("unknown.")
    except Exception:
        return False


SUBJ = re.compile(r"^(?:an?|the|any|some)\s+([\w -]*?)\s*customers?\s+(.*?)\s*\b(?:sends?|makes?|does|pays?|initiates?|"
                  r"attempts?|tries to (?:send|make|pay))\s+(.+)$", re.S)
CMP = r"(?:more than|less than|at least|at most|no more than|no less than|over|under|above|below|exactly)?\s*-?\d+(?:\s*taka)?(?:_or_\w+)?"


def implicit(s, Q):
    """"a customer aged 60 or more sends a transfer by RTGS for more than 100000 Taka": one clause, several tests."""
    m = SUBJ.match(s)
    if not m:
        return None
    before, after, rest = m.groups()
    out = []
    seg = [v for pat, v in ENUMS["event.customer.segment"] if re.search(pat, before)]
    if len(seg) == 1:
        out.append({"fact": "event.customer.segment", "op": "eq", "value": seg[0]})
    if re.search(r"\baged?\b", after):
        out.append(leaf_parse("the customer is " + after, Q))
    elif after.strip():
        return None
    found = []
    k = re.match(r"(?:an?|the|this)\s+(?:mfs\s+)?(transfer|cash-?out|card payment|bill payment)\b", rest)
    if k:
        kind = [v for pat, v in ENUMS["event.type"] if re.search(pat, k.group(1))]
        found.append((-1, {"fact": "event.type", "op": "eq", "value": kind[0]}))
    r = re.search(r"\b(?:by|via|over|through|using|on)\s+(?:the\s+)?(rtgs|npsb|beftn|internal)\b", rest)
    if r:
        found.append((r.start(), {"fact": "event.rail", "op": "eq", "value": r.group(1).upper()}))
    a = re.search(rf"\b(?:for|of|worth)\s+({CMP})", rest)
    if a:
        t = re.sub(r"\b(over|above)\b", "more than", re.sub(r"\b(under|below)\b", "less than", a.group(1)))
        found.append((a.start(), leaf_parse("the amount is " + t, Q)))
    out += [x for _, x in sorted(found, key=lambda z: z[0])]
    if len(out) < 2 or any(x["fact"].startswith("unknown.") for x in out):
        return None
    return {"all": out}


def clean(s):
    s = s.strip(" ,.;:\n\t")
    while True:
        n = re.sub(r"[\s,.;:]*\b(?:and|then|or)$", "", s).strip(" ,.;:\n\t")
        n = FILLER.sub("", n)
        if n == s:
            return s
        s = n


def top_split(s, conn):
    """Split s on `conn` ("and"/"or") only where it is not inside an either…or / both…and group."""
    stack, cuts = [], []
    for m in re.finditer(r"\b(either|both|and|or)\b", s):
        w = m.group(1)
        if w in ("either", "both"):
            stack.append([w, False])
            continue
        while stack and stack[-1][1]:
            stack.pop()
        if stack:
            if (stack[-1][0] == "either") == (w == "or"):
                stack[-1][1] = True
            continue
        if w == conn:
            cuts.append((m.start(), m.end()))
    out, pos = [], 0
    for a, b in cuts:
        out.append(s[pos:a])
        pos = b
    out.append(s[pos:])
    return [x for x in out if x.strip()]


def group(kind, parts, Q):
    """Parse parts; when a fragment fails, merge it with its neighbour and retry."""
    out, i = [], 0
    while i < len(parts):
        cur, j = parts[i], i
        while True:
            try:
                out.append(parse(cur, Q) if j == i else leaf_parse(clean(cur), Q))
                break
            except (Fail, RecursionError):
                j += 1
                if j >= len(parts):
                    raise Fail("group")
                cur = cur + " , " + parts[j]
        i = j + 1
    if len(out) == 1:
        return out[0]
    return {kind: out}


GROUP_INTRO = re.compile(r"\b(?:all|any(?: one)?|at least one|each|every one) of (?:these|the following)\b[^:;,]{0,30}:(?!\s*(?:§q|⟦l))")


def parse(s, Q):
    s = clean(s)
    if not s:
        raise Fail("empty")
    if re.match(r"^(?:all|every one|each)\s+of an empty list of conditions", s):
        return {"all": []}
    if re.match(r"^(?:any(?: one)?|at least one|one)\s+of an empty list of conditions", s):
        return {"any": []}
    intro = re.match(r"^([^:§⟦\d]{0,80}):\s*(.+)$", s, re.S)
    m = NOT_RE.match(s)
    if m:
        inner = m.group(1)
        i2 = re.match(r"^([^:§⟦\d]{0,80}):\s*(.+)$", inner, re.S)
        if (i2 and not re.match(rf"^(?:{VAL}|⟦l)", i2.group(2))) or not re.search(r"[,;]", inner):
            return {"not": parse(inner, Q)}
    elif intro and not re.match(rf"^(?:{VAL}|⟦l)", intro.group(2)):
        kind = "any" if re.search(r"\bany\b|at least one|\beither\b|\bone of\b", intro.group(1)) else "all"
        items = re.split(r"\s*;\s*", intro.group(2)) if ";" in intro.group(2) else \
            re.split(r"\s*,\s*", intro.group(2))
        items = [x for x in items if x.strip()]
        if len(items) == 1:
            items = re.split(r"\s+or\s+" if kind == "any" else r"\s+and\s+", items[0])
        return group(kind, items, Q)
    parts = [p for p in re.split(r"\s*[;,]\s*", s) if p.strip()]
    if len(parts) > 1:
        kind = "any" if any(re.match(r"^or\b", p) for p in parts[1:]) else "all"
        merged = []
        for p in parts:
            p = clean(p)
            if merged and re.match(r"^(?:not counting|counting|including|excluding|with this|this one|this event|"
                                   r"the current|is\b|are\b|was\b|were\b|equals?\b|comes? to|reaches|totals?\b)", p):
                merged[-1] += " " + p
            elif merged and GROUP_INTRO.search(merged[-1]):
                merged[-1] += "; " + p
            elif merged and re.match(r"^(either|both)\b", merged[-1]) and not re.search(
                    r"\s(or|and)\s", merged[-1]):
                merged[-1] += (" or " if merged[-1].startswith("either") else " and ") + p
            else:
                merged.append(p)
        if len(merged) > 1:
            return group(kind, merged, Q)
        s = merged[0]
    if s.startswith("either "):
        items = top_split(s[7:], "or")
        return group("any", items, Q) if len(items) > 1 else parse(s[7:], Q)
    if s.startswith("both "):
        items = top_split(s[5:], "and")
        return group("all", items, Q) if len(items) > 1 else parse(s[5:], Q)
    if NOT_RE.match(s):
        return {"not": parse(NOT_RE.match(s).group(1), Q)}
    for word, kind in (("and", "all"), ("or", "any")):
        items = top_split(s, word)
        if len(items) > 1:
            try:
                return group(kind, items, Q)
            except Fail:
                pass
    imp = implicit(s, Q)
    if imp:
        return imp
    return leaf_parse(s, Q)


def _val(tok, Q):
    tok = tok.strip()
    m = re.match(r"§q(\d+)§", tok)
    if m:
        return Q[int(m.group(1))]
    if tok in ("true", "false"):
        return tok == "true"
    if tok == "null":
        return None
    return int(tok)


def _list_after(t, pos, Q):
    rest = t[pos:]
    m = re.search(rf"⟦l:([^⟧]*)⟧|({VAL})", rest)
    if not m:
        raise Fail("list")
    if m.group(1) is not None:
        return [_val(x, Q) for x in m.group(1).split("|")]
    return [_val(m.group(2), Q)]


def _value_after(rest, Q):
    m = re.search(r"the number\s+(-?\d+)", rest)
    m2 = re.search(rf"{VAL}", rest)
    if m and (not m2 or m.start() <= m2.start()):
        return int(m.group(1))
    if not m2:
        raise Fail("value")
    return _val(m2.group(0), Q)


ENUMS = {
    "event.rail": [(r"\brtgs\b", "RTGS"), (r"\bnpsb\b", "NPSB"), (r"\bbeftn\b", "BEFTN"), (r"\binternal", "INTERNAL")],
    "event.customer.segment": [(r"elderly", "ELDERLY"), (r"student", "STUDENT"), (r"salaried", "SALARIED"),
                               (r"business", "BUSINESS"), (r"expat", "EXPAT_FAMILY"), (r"general", "GENERAL")],
    "event.entry_mode": [(r"online", "ONLINE"), (r"point of sale|\bpos\b", "POS")],
    "event.verdict": [(r"fraud", "FRAUD"), (r"legit", "LEGIT")],
    "event.type": [(r"transfer", "TRANSFER"), (r"cash-?out", "MFS_CASHOUT"), (r"card payment", "CARD_TXN"),
                   (r"bill payment", "BILL_PAY"), (r"salary", "SALARY_CREDIT"), (r"remittance", "REMITTANCE_IN"),
                   (r"login", "LOGIN")],
}
BOOL_FACTS = ("counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home", "event.success")


def fact_of(t, win, inc):
    k = set("".join(re.findall(r"⟦k:(\w+)⟧", t)))
    has = lambda p: re.search(p, t) is not None
    four = k >= set("tmcb") or has(r"outgoing")
    if has(r"\brisk\b|\bscore\b|\brating\b|\breputation\b|\btrust\b"):
        return None
    failed = has(r"fail|unsuccessful")
    login = has(r"log(?:ged|s|ging)?[ -]?in|login|sign[- ]?in")

    def chk(name):
        return name if name in F and F[name][3] == win else "unknown." + name

    if re.fullmatch(r"\s*(?:it(?:'s| is)|this is|the event is) an? (?:transfer|mfs cash-?out|card payment|bill payment|"
                    r"login|salary credit|incoming remittance)\s*", t):
        return "event.type"
    if has(r"first (?:paid|payment|sent)") and has(r"\bdays?\b"):
        return "counterparty.first_seen_days"
    if win is None and has(r"\bago(?:\b|_)|\bsince\b|minutes (?:have |had )?passed|minutes (?:after|earlier)"):
        if has(r"\bsim\b"):
            return "f.mins_since_sim_swap"
        if has(r"beneficiar|added|saved"):
            return "counterparty.mins_since_beneficiary_add"
        if has(r"device"):
            return "f.mins_since_device_change"
        if has(r"password|reset"):
            return "f.mins_since_reset"
        if login:
            return "f.mins_since_fail" if failed else "f.mins_since_login"
        if four or has(r"payment|paid|sent|money"):
            return "f.mins_since_out"
    if win is not None:
        m = re.search(r"(?:different|distinct|unique|separate)\s+(\w+)", t)
        if m:
            noun = m.group(1)
            if "agent" in noun:
                return chk("f.agents_90m")
            if "device" in noun:  # the table counts devices of LOGINS only
                return chk("f.devices_60m") if login and not (k & set("tmcb")) else "unknown.devices"
            if re.match(r"customer|people|person|user", noun):
                return chk("f.dev_people_60m")
            return chk({30: "f.cp_senders_30m", 15: "f.senders_15m"}.get(
                win, "f.senders_to_cp_60m" if inc else "f.payers_60m"))
        if has(r"total|\bsum\b|combined|altogether|added up|adds? up|in all\b"):
            if "l" in k:
                return chk("f.cust_amt_60m")
            if has(r"never (?:been )?paid|not paid before|new payee|first[- ]time|first seen"):
                return chk("f.out_new_sum_90m")
            if four:
                return "f.out_sum_30m_inc" if (inc and win == 30) else chk(f"f.out_sum_{win}m")
            return "unknown.sum"
        if has(r"largest|biggest|highest|maximum|\bmax\b|greatest"):
            if has(r"card"):
                return chk("f.card_max_120m" if win == 120 else "f.card_max_30m")
            if has(r"cash-?out"):
                return chk("f.cash_max_45m")
            return chk("f.tr_max_60m")
        if failed and login:
            if has(r"device"):
                return chk("f.dev_fail_30m")
            return chk("f.failed_25m" if win == 25 else f"f.failed_logins_{win}m")
        if has(r"10000") and has(r"device"):
            return chk("f.dev_big_60m")
        if four:
            return chk("f.out_cnt_60m" if win == 60 else f"f.out_count_{win}m")
        if has(r"\bbill"):
            return chk("f.bills_20m")
        if has(r"card"):
            if has(r"\b100\b"):
                return chk("f.small_card_10m")
            return chk({30: "f.card_30m", 5: "f.card_cnt_5m", 10: "f.card_count_10m"}.get(win, "f.card_txn_15m"))
        if has(r"cash-?out"):
            return chk("f.cash_count_60m" if win == 60 else "f.cashouts_10m")
        return "unknown.window"
    if has(r"\blast\b|latest|most recent|previous|preceding"):
        if has(r"memo|note"):
            return "f.last_out_memo" if ("m" in k or has(r"cash-?out|outgoing")) else "f.last_memo"
        if has(r"reset"):
            return "f.last_reset_method"
        if has(r"device"):
            return "f.new_device"
    table = [
        (r"balance|still spend|available", "account.balance"),
        (r"\bhour\b|o'clock", "txn.hour"),
        (r"percent|%|per cent", "txn.amount_pct_of_monthly_avg"),
        (r"confirmed|known fraudster", "counterparty.confirmed_fraud"),
        (r"never (?:been )?paid|not paid before|new payee|payee is new|first time", "counterparty.is_new"),
        (r"first (?:paid|seen)", "event.counterparty.first_seen"),
        (r"memo|\bnote\b", "event.memo"),
        (r"\brail\b|\brtgs\b|\bnpsb\b|\bbeftn\b", "event.rail"),
        (r"segment|elderly|student|salaried|expat", "event.customer.segment"),
        (r"\baged?\b|age band", "event.customer.age_band"),
        (r"account.{0,30}(?:opened|\bage\b|\bold\b)|days old", "event.customer.account_age_days"),
        (r"last active|inactive|dormant|idle", "event.customer.last_active_days"),
        (r"monthly", "event.customer.avg_monthly_out"),
        (r"\bhome\b", "txn.geo_is_home"),
        (r"usual (?:city|district|place)", "event.customer.home_geo"),
        (r"merchant.{0,30}country|country.{0,30}merchant", "event.merchant.country"),
        (r"merchant.{0,30}(?:categor|sells|kind|type)|what the merchant", "event.merchant.category"),
        (r"merchant", "event.merchant.id"),
        (r"biller|kind of bill|bill categor", "event.biller_category"),
        (r"(?:payee|counterparty|recipient).{0,20}bank", "event.counterparty.bank"),
        (r"(?:payee|counterparty|recipient).{0,20}name", "event.counterparty.name"),
        (r"(?:payee|counterparty|recipient).{0,20}account", "event.counterparty.account_id"),
        (r"\bagent", "event.agent_id"),
        (r"entry|\bonline\b|point of sale|\bpos\b", "event.entry_mode"),
        (r"\bcard\b", "event.card_id"),
        (r"remittance|source country", "event.source_country"),
        (r"salary", "event.source"),
        (r"reset.{0,30}(?:method|how|way)|method", "event.method"),
        (r"verdict", "event.verdict"),
        (r"old device|device before", "event.old_device_id"),
        (r"new device|device after", "event.new_device_id"),
        (r"device", "event.device_id"),
        (r"log-?in.{0,20}(?:worked|succe)", "event.success"),
        (r"event type|kind of event|type of event|it(?:'s| is) an? |this is an? ", "event.type"),
        (r"where|\bplace\b|\bcity\b|district|location|made (?:in|from)", "event.geo"),
        (r"amount|taka", "event.amount"),
    ]
    for pat, name in table:
        if has(pat):
            return name
    return None


def leaf_parse(t, Q):
    t = " " + t + " "
    win = None
    m = re.search(r"(?:in|over|during|within)\s+the\s+(?:last\s+|past\s+|previous\s+)?(\d+)\s+minutes?", t)
    if m:
        win = int(m.group(1))
        t = t[:m.start()] + " ⟦w⟧ " + t[m.end():]
    inc = bool(re.search(r"(?:counting|including|count|includ\w+)\s+(?:this|the current)|"
                         r"this (?:one|event|payment|transfer) (?:included|counts|also counts|too|as well)", t)) \
        and not re.search(r"not (?:counting|including)|excluding|without counting|does not count", t)
    fact = fact_of(t, win, inc)
    if fact == "f.dev_big_60m":
        t = re.sub(r"(?:at least\s+)?10000(?:\s+taka)?(?:_or_more)?", " ", t)
    if fact == "f.small_card_10m":
        t = re.sub(r"(?:at most\s+|no more than\s+)?\b100\b(?:\s+taka)?(?:_or_less)?", " ", t)
    op = val = None
    U = r"(?:\s*(?:taka|minutes?|times?|days?|percent|%|hours?))?(?:\s+ago)?\s*"
    if re.search(r"missing_or_null|is missing|is absent|is null\b", t):
        op = "is_missing"
    elif "empty list" in t:
        op = "contains_any" if "contain" in t else "not_in" if re.search(r"none of|not one of", t) else "in"
        val = []
    elif (m := re.search(r"(?:contains?|includes?|mentions?|has)\s+any\b", t)):
        op, val = "contains_any", _list_after(t, m.end(), Q)
    elif (m := re.search(r"none of|not (?:one|any) of", t)):
        op, val = "not_in", _list_after(t, m.end(), Q)
    elif (m := re.search(r"\b(?:one|any) of\b", t)):
        op, val = "in", _list_after(t, m.end(), Q)
    elif (m := re.search(r"not equal to|other than|isn't equal to|differs? from|not the same as", t)):
        op, val = "neq", _value_after(t[m.end():], Q)
    elif fact == "event.customer.age_band":
        m = re.search(r"(\d\d)\s*(?:-|–|to|and)\s*(\d\d)", t)
        if m:
            op, val = "eq", f"{m.group(1)}-{m.group(2)}"
        elif re.search(r"(?<!\d)60(?!\d)", t):
            op, val = "eq", "60+"
        elif (m := re.search(r"§q(\d+)§", t)):
            op, val = "eq", Q[int(m.group(1))]
    elif (m := re.search(rf"(-?\d+){U}_or_(?:more|greater|higher|later|longer|older)", t)) or \
            (m := re.search(r"(?:at least|no less than|not less than|a minimum of)\s+(-?\d+)", t)):
        op, val = "gte", int(m.group(1))
    elif (m := re.search(rf"(-?\d+){U}_or_(?:less|fewer|lower|earlier)", t)) or \
            (m := re.search(r"(?:no more than|not more than|at most|a maximum of)\s+(-?\d+)", t)):
        op, val = "lte", int(m.group(1))
    elif (m := re.search(r"(?:more|greater|higher|larger|bigger|longer) than\s+(-?\d+)|(?:exceeds|\bover|\babove)\s+(-?\d+)", t)):
        op, val = "gt", int(m.group(1) or m.group(2))
    elif (m := re.search(r"(?:less|fewer|lower|smaller|shorter) than\s+(-?\d+)|\b(?:under|below)\s+(-?\d+)", t)):
        op, val = "lt", int(m.group(1) or m.group(2))
    elif re.search(r"_or_(?:more|less|fewer)", t) and len(re.findall(r"(?<![\w§])-?\d+\b", t)) == 1:
        op = "gte" if "_or_more" in t else "lte"
        val = int(re.search(r"(?<![\w§])-?\d+\b", t).group(0))
    elif (m := re.search(r"equals?(?: to)?|exactly|\bis\b|\bare\b|\bwas\b|\bof\b", t)) and \
            re.search(rf"the number\s+-?\d+|{VAL}", t[m.end():]):
        op, val = "eq", _value_after(t[m.end():], Q)
    if op is None and fact in ENUMS:
        hits = [v for pat, v in ENUMS[fact] if re.search(pat, t)]
        if len(hits) == 1:
            op, val = "eq", hits[0]
    if op is None and fact in BOOL_FACTS:
        op, val = "eq", not re.search(r"\bfalse\b|\bfailed\b", t)
    if fact == "txn.geo_is_home" and isinstance(val, str) and "whether" not in t:
        fact = "event.customer.home_geo"
    if op is None:
        raise Fail("no operator: " + t.strip()[:60])
    if fact is None:
        fact = "unknown.undefined"
    if fact in F:
        why = misfit(t, fact)
        if why == "whether the current event counts" and fact in PAIRS:
            fact = PAIRS[fact]
        elif why:
            fact = "unknown.not_" + fact[2:]
    leaf = {"fact": fact, "op": op}
    if op != "is_missing":
        leaf["value"] = val
    return leaf


# ------------------------------------------------------------------ LLM compiler (Gemini)
def _table():
    kinds = {"count": "Number of", "distinct": "Number of different values of event.{f} among",
             "sum": "Sum of event.amount over", "max": "Largest event.amount among",
             "last": "event.{f} of the latest", "since": "Whole minutes (floor) since the latest"}
    filt = {None: "", "big": " with amount>=10000", "small": " with amount<=100", "fail": " with success==false",
            "ok": " with success==true", "newcp": " whose counterparty.first_seen is missing/null"}
    lines = []
    for name, (kind, types, key, win, inc, fl, field) in F.items():
        d = kinds[kind].replace("{f}", ".".join(field) if field else "")
        w = f", in the {win} minutes before this event; current event {'COUNTS' if inc else 'does NOT count'}" \
            if win else ""
        lines.append(f"{name}: {d} earlier {'/'.join(types)} events{filt[fl]} of the same {key}{w}")
    return "\n".join(lines)


SYSTEM = f"""You compile one spoken-English bank fraud rule into exact JSON. Output ONLY one JSON object:
{{"when": CONDITION, "then": {{"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": REASON, "freeze": bool}}, "stop": bool,
 "windows": {{F_KEYWORD: MINUTES, ...}}}}
"windows" maps every f.* keyword you used to the number of minutes the RULE TEXT says for it (hours x 60), e.g.
{{"f.card_txn_15m": 20}}. Copy the number from the text, NOT from the keyword name. Omit keywords whose phrase names no window.
CONDITION := {{"fact": KEYWORD, "op": OP, "value": VALUE}} | {{"all":[CONDITION,...]}} | {{"any":[CONDITION,...]}} | {{"not": CONDITION}}
OP := eq | neq | gt | gte | lt | lte | in | not_in | contains_any | is_missing   (is_missing has no value)
REASON := ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE

Wording conventions (always followed by the text):
- "X or more"/"at least X" = gte; "X or less"/"no more than X" = lte; "more than X" = gt; "less than X" = lt.
- "is not equal to"/"is something other than" = neq. "it is not the case that ..." = not, over the whole group it covers.
- "is missing or null" = is_missing. "is one of" = in; "is none of" = not_in (even for one element; keep element order).
- "contains any of these, ignoring case: ..." = contains_any.
- An empty list/group is said explicitly: "one of an empty list of values, which is never true" = in with [];
  "all of an empty list of conditions are met, which is always true" = {{"all": []}}; likewise {{"any": []}}.
- Grouping: "both ... and ...", "all of these: ...", "N things: ..." = all; "either ... or ...", "any one of these: ..." = any.
  Preserve the nesting exactly as spoken. Do not flatten, reorder, add or drop conditions.
- Numbers are digits exactly as in the rule (integers). Quoted text values are strings, copied exactly (case, spacing, Bangla).
- Types: true/false are booleans, null is null. If the text names a type ("the number 1", "the string "7000""), use exactly
  that JSON type even if it mismatches the fact. Enum values may be said in plain words: "sent by RTGS" -> event.rail eq "RTGS";
  "elderly customers" -> event.customer.segment eq "ELDERLY"; "aged 60 or more" -> event.customer.age_band eq "60+".
- "it's a transfer to a payee they have never paid before" = counterparty.is_new eq true.
- Outcome words: approve/hold/decline; "as an account takeover", "as mule activity", "as a social engineering scam",
  "as card testing", "as a dormant reactivation", "with no fraud reason" (NONE); "freeze the account" = freeze true (else false);
  "don't check any further rules" = stop true; "keep checking the rest" = stop false.
- Choose the ONE keyword whose meaning fits the phrase exactly: event kinds counted, the key (same account / customer / card /
  device / payee), the filter, the window in minutes, and whether the current event counts must all agree.
- Before you write any f.* keyword, read four things from the phrase and compare each with that keyword's table row:
  (1) the window in minutes, (2) the key (same account / customer / card / device / payee), (3) which event kinds are
  counted and any filter, (4) whether the current event counts. All four must be IDENTICAL. A window of 20 minutes is
  NOT a window of 15 minutes. If even one differs, no keyword fits: use "unknown.<short_snake_case>".
  Example: "the number of earlier card payments on the same card in the 20 minutes before this one" -> the table only
  has 15 minutes for this count -> {{"fact": "unknown.card_txn_20m", "op": ..., "value": ...}}.
  The "minutes since the latest ..." keywords (f.mins_since_*) and the "latest ..." keywords have NO window: a number
  said with them ("120 minutes ago or less") is the VALUE to compare, never a window, and never a reason for unknown.
- Write a condition only for what the rule states as a test. A noun that merely names the event ("sends a transfer by
  RTGS", "a card payment of more than 5000 Taka") adds NO event.type condition; add event.type only for an
  explicit test such as "it's a card payment" or "the event is a transfer".
- Look-alike features differ ONLY in a detail. "not counting this one" / "earlier ... before this one" -> a feature whose current event does NOT
  count (e.g. f.payers_60m, f.out_sum_30m, f.card_max_30m); "counting this one" / "this one included" -> one whose current
  event COUNTS (e.g. f.senders_to_cp_60m, f.out_sum_30m_inc, f.card_max_120m).
- If the phrase describes something NO keyword defines (a risk score, a count over a window the table does not have, ...),
  use the fact name "unknown.<short_snake_case>". Never substitute a near match and never compute it another way.

KEYWORDS
Event fields (read from the current event; a field the event lacks is missing):
event.type: the kind of event. "it's a card payment" = event.type eq "CARD_TXN". Values: LOGIN, DEVICE_CHANGE, SIM_SWAP,
  PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT (MFS cash-out), CARD_TXN (card payment), BILL_PAY (bill payment),
  SALARY_CREDIT, REMITTANCE_IN (incoming remittance), ANALYST_VERDICT
event.amount: the amount in whole Taka | event.account_id: the customer's own account | event.customer.id: the customer
event.customer.segment: STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY, GENERAL
event.customer.age_band: 18-25, 26-35, 36-45, 46-59, 60+
event.customer.account_age_days: days since the customer's account was opened
event.customer.last_active_days: days since the customer was last active before tonight
event.customer.avg_monthly_out: the customer's average monthly outgoing amount in Taka
event.customer.home_geo: the customer's usual city or district | event.geo: where this event was made
event.device_id: the device used | event.rail: the transfer rail: NPSB, BEFTN, RTGS, INTERNAL
event.memo: free text the customer wrote on this transfer or MFS cash-out
event.counterparty.account_id / .bank / .name: the PAYEE of this transfer (its account, bank, name)
event.counterparty.first_seen: the date this customer first paid this payee, or null
event.agent_id: the MFS agent | event.card_id: the card used | event.merchant.id: the merchant
event.merchant.category: what the merchant sells | event.merchant.country: the merchant's country
event.entry_mode: how the card was used: ONLINE, POS | event.biller_category: what kind of bill
event.source: who paid the salary | event.source_country: where the remittance came from
event.success: whether the login worked | event.old_device_id / event.new_device_id: devices before/after a device change
event.method: how the password was reset (e.g. SMS_OTP, CALL_CENTER) - only on a password reset event
event.beneficiary.account_id / .bank / .name: the payee SAVED by a beneficiary-add event (never the payee of a transfer)
event.ref_seq, event.verdict (FRAUD, LEGIT): analyst verdict events
Built-in facts:
account.balance: what the customer could still spend from the account just before this event (integer)
txn.hour: hour on a Dhaka clock when the event happened, 0-23
txn.geo_is_home: boolean, the event's geo is exactly the customer's home_geo
txn.amount_pct_of_monthly_avg: integer, floor(amount*100/max(1, avg_monthly_out))
counterparty.is_new: boolean, a transfer to a payee this customer has never paid before
counterparty.first_seen_days: how many days ago the customer first paid this payee
counterparty.confirmed_fraud: boolean, analysts confirmed this payee as a fraudster
counterparty.mins_since_beneficiary_add: full minutes since this customer last added this payee as a beneficiary
Features (computed from tonight's history; "outgoing payments" = TRANSFER/MFS_CASHOUT/CARD_TXN/BILL_PAY):
{_table()}
"""


def llm_call(model, texts, deadline):
    user = "Compile each rule text. Output ONLY a JSON array with exactly one object per rule, in the same order.\n\n" + \
        "\n\n".join(f"Rule {i + 1} text:\n{t}" for i, t in enumerate(texts))
    body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    tc = os.environ.get("GEMINI_THINKING")
    if tc:
        body["generationConfig"]["thinkingConfig"] = json.loads(tc)
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": KEY})
    with urllib.request.urlopen(req, timeout=max(0.3, deadline - time.monotonic())) as r:
        d = json.loads(r.read())
    out = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought"))
    out = out.strip()
    if out.startswith("```"):
        out = re.sub(r"^```\w*\s*|\s*```$", "", out)
    res = json.loads(out)
    if isinstance(res, dict):
        res = [res]
    if not isinstance(res, list) or len(res) != len(texts):
        raise Fail("wrong number of rules from LLM")
    return res, d.get("usageMetadata", {})


def llm(texts, deadline):
    """Cycle through the configured models until one answers before the deadline.
    A rate-limit answer (429) pauses all LLM use for a while instead of hammering the API."""
    last = None
    for i in range(2 * len(MODELS)):
        if time.monotonic() >= deadline - 0.4 or time.monotonic() < COOL[0]:
            break
        model = MODELS[i % len(MODELS)]
        try:
            t0 = time.monotonic()
            res, usage = llm_call(model, texts, deadline)
            log(f"{model}: {len(texts)} rule(s) in {time.monotonic() - t0:.1f}s")
            return res
        except Exception as ex:
            last = ex
            log(f"{model} failed: {repr(ex)[:120]}")
            if getattr(ex, "code", None) == 429:
                COOL[0] = time.monotonic() + COOL_S
                break
            time.sleep(0.3)
    raise last or Fail("LLM paused or out of time")


def norm_cond(c, depth=0):
    if not isinstance(c, dict) or depth > 12:
        raise Fail("bad condition")
    if "fact" in c:
        if not isinstance(c["fact"], str) or c.get("op") not in OPS:
            raise Fail("bad leaf")
        leaf = {"fact": c["fact"], "op": c["op"]}
        if c["op"] != "is_missing":
            leaf["value"] = c.get("value")
        return leaf
    for k in ("all", "any"):
        if k in c:
            if not isinstance(c[k], list):
                raise Fail("bad group")
            return {k: [norm_cond(x, depth + 1) for x in c[k]]}
    if "not" in c:
        return {"not": norm_cond(c["not"], depth + 1)}
    raise Fail("bad condition")


def _numbers(c, out):
    if "fact" in c:
        out.update(int(x) for x in re.findall(r"\d+", c["fact"]))
        v = c.get("value")
        for x in (v if isinstance(v, list) else [v]):
            if isinstance(x, int) and not isinstance(x, bool):
                out.add(abs(x))
            elif isinstance(x, str):
                out.update(int(n) for n in re.findall(r"\d+", x))
        if c["fact"] == "f.dev_big_60m":
            out.add(10000)
        if c["fact"] == "f.small_card_10m":
            out.add(100)
        if c["fact"] == "event.customer.age_band":
            out.update((18, 25, 26, 35, 36, 45, 46, 59, 60))
    for k in ("all", "any"):
        for x in c.get(k, []):
            _numbers(x, out)
    if "not" in c:
        _numbers(c["not"], out)


def sane(text, when):
    """Every number spoken in the rule must be accounted for by the compiled condition."""
    spoken = {int(x) for x in re.findall(r"\d+", text)}
    have = set()
    _numbers(when, have)
    return spoken <= have


PAIRS = {"f.payers_60m": "f.senders_to_cp_60m", "f.out_sum_30m": "f.out_sum_30m_inc"}
PAIRS.update({v: k for k, v in list(PAIRS.items())})


def fix_inc(text, c):
    low = text.lower()
    no = bool(re.search(r"not counting|not including|excluding|without counting|does not count|doesn't count", low))
    yes = bool(re.search(r"(?<!not )(?:counting|including) this|this (?:one|event|payment|transfer),? (?:included|too|as well|also)|"
                         r"with this (?:one|event) included|this one also counts", low))
    if no == yes:
        return

    def walk(x):
        if "fact" in x:
            f = x["fact"]
            if f in PAIRS and F[f][4] != yes:
                log(f"look-alike repair: {f} -> {PAIRS[f]}")
                x["fact"] = PAIRS[f]
        for k in ("all", "any"):
            for y in x.get(k, []):
                walk(y)
        if "not" in x:
            walk(x["not"])
    walk(c)


def window_clash(wins, c):
    """The LLM reports the minutes the text says for each feature; they must equal the feature's real window."""
    if not isinstance(wins, dict):
        return None
    if "fact" in c:
        f, w = c["fact"], wins.get(c["fact"])
        if f in F and F[f][3] and isinstance(w, (int, float)) and not isinstance(w, bool) and w != F[f][3]:
            return f, w
        return None
    for x in c.get("all", []) + c.get("any", []) + ([c["not"]] if "not" in c else []):
        r = window_clash(wins, x)
        if r:
            return r
    return None


def _nots(c):
    if "fact" in c:
        return 0
    return ("not" in c) + sum(_nots(x) for x in c.get("all", []) + c.get("any", []) + ([c["not"]] if "not" in c else []))


def _leaves(c):
    if "fact" in c:
        return {json.dumps(c, sort_keys=True, ensure_ascii=False)}
    out = set()
    for x in c.get("all", []) + c.get("any", []) + ([c["not"]] if "not" in c else []):
        out |= _leaves(x)
    return out


def _counting(low):
    no = bool(re.search(r"not counting|not including|excluding|without counting|does not count|doesn't count", low))
    yes = bool(re.search(r"(?<!not )(?:counting|including) this|this (?:one|event|payment|transfer),? (?:included|too|as well|also)|"
                         r"with this (?:one|event) included|this one also counts", low))
    return no, yes


WORDNUM = {"five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "twenty-five": 25, "twenty five": 25, "thirty": 30,
           "forty-five": 45, "forty five": 45, "sixty": 60, "ninety": 90}


def guard(text, c):
    """A feature must fit the text in every detail; one that does not is undefined (missing), never a near match."""
    low = QRE.sub(" ", text.replace("\u2019", "'")).lower()
    nums = {int(x) for x in re.findall(r"\d+", low)}
    if re.search(r"\b(?:an|the|one|last|past) hour\b", low):
        nums.add(60)
    if re.search(r"\bhalf an hour\b|\bhalf-hour\b", low):
        nums.add(30)
    if re.search(r"\bquarter of an hour\b", low):
        nums.add(15)
    if re.search(r"\b(?:two|2) hours\b", low):
        nums.add(120)
    if re.search(r"\bhour and a half\b", low):
        nums.add(90)
    for w, n in WORDNUM.items():
        if re.search(rf"\b{w}\b", low):
            nums.add(n)
    feats = []

    def walk(x):
        if "fact" in x:
            if x["fact"] in F:
                feats.append(x)
        for k in ("all", "any"):
            for y in x.get(k, []):
                walk(y)
        if "not" in x:
            walk(x["not"])

    def kill(x, why):
        log(f"guard: {x['fact']} does not fit the text ({why}); treated as undefined")
        x["fact"] = "unknown.not_" + x["fact"][2:]

    walk(c)
    for x in feats:
        w = F[x["fact"]][3]
        if w and w not in nums:
            kill(x, f"its window is {w} minutes")
    feats = [x for x in feats if x["fact"] in F]
    others = []

    def count(x):
        if "fact" in x and x["fact"].startswith("unknown."):
            others.append(x)
        for k in ("all", "any"):
            for y in x.get(k, []):
                count(y)
        if "not" in x:
            count(x["not"])
    count(c)
    if len(feats) != 1 or others:  # with several feature phrases the whole text cannot be attributed to one
        return c
    x = feats[0]
    why = misfit(low, x["fact"])
    if why:
        kill(x, why)
    return c


def misfit(low, fact):
    """Why the feature does not fit this piece of text (None if it fits). low: lower-case text about ONE feature."""
    kind, types, key, win, inc, filt, field = F[fact]
    no, yes = _counting(low)
    sc, sa = "same customer" in low, "same account" in low
    m = re.search(r"(?:⟧|payments|transfers|cash-?outs)\s+of\s+(?:at least\s+|at most\s+|no more than\s+|more than\s+|"
                  r"less than\s+|up to\s+)?(\d+)\s+taka", low)
    if win and no != yes and inc != yes:
        return "whether the current event counts"
    if (key == "account" and sc and not sa) or (key == "customer" and sa and "customer" not in low):
        return "whose history it reads"
    if m and not ((filt == "big" and int(m.group(1)) == 10000) or (filt == "small" and int(m.group(1)) == 100)):
        return "the amount limit of the counted events"
    return None


def reconcile(c, hc, both=True):
    """Where the LLM and the built-in parser made the very same test (same operator and value) on different facts:
    - LLM "undefined", parser found a table feature (which passed its clause checks) -> the feature;
    - LLM chose a table feature, parser read the phrase as a table-style feature and found NO fitting row
      (wrong window, key, amount limit, event kinds, counting) -> undefined. The parser is exact about table rows;
      "unknown.undefined" means the parser did not understand the phrase at all, and then the LLM is kept."""
    sig = lambda x: json.dumps([x["op"], x.get("value")], ensure_ascii=False)
    mine = [json.loads(x) for x in _leaves(c) - _leaves(hc)]
    theirs = [json.loads(x) for x in _leaves(hc) - _leaves(c)]
    swap = {}
    for x in mine:
        peers = [y for y in theirs if sig(y) == sig(x)]
        if len(peers) != 1 or sum(1 for y in mine if sig(y) == sig(x)) != 1:
            continue
        a, b = x["fact"], peers[0]["fact"]
        if a.startswith("unknown.") and b in F:
            if both:
                swap[json.dumps(x, sort_keys=True, ensure_ascii=False)] = b
        elif a in F and b.startswith("unknown.") and b != "unknown.undefined":
            swap[json.dumps(x, sort_keys=True, ensure_ascii=False)] = "unknown.not_" + a[2:]  # keeps the spoken window
    if not swap:
        return

    def walk(x):
        if "fact" in x:
            k = json.dumps(x, sort_keys=True, ensure_ascii=False)
            if k in swap:
                log(f"LLM said {x['fact']}; the parser's reading {swap[k]} is used")
                x["fact"] = swap[k]
        for k2 in ("all", "any"):
            for y in x.get(k2, []):
                walk(y)
        if "not" in x:
            walk(x["not"])
    walk(c)


def finish(text, raw, h):
    """Turn one raw LLM object into a checked rule; fall back to the heuristic result h."""
    res = {"when": norm_cond(raw["when"]), "then": dict(raw.get("then") or {}), "stop": bool(raw.get("stop"))}
    try:  # outcome words are fixed: trust the deterministic reading
        res["then"], res["stop"] = outcome(QRE.sub(" ", text.replace("\u2019", "'")).lower())
    except Fail:
        t = res["then"]
        if t.get("decision") not in DECISIONS:
            raise Fail("bad decision")
        t["reason"] = t.get("reason") if t.get("reason") in [b for _, b in REASONS] else "NONE"
        t["freeze"] = bool(t.get("freeze")) and t["decision"] == "DECLINE"
    fix_inc(text, res["when"])
    guard(text, res["when"])
    bad = window_clash(raw.get("windows"), res["when"])
    if bad:
        log("LLM window mismatch (text says", bad[1], "minutes):", bad[0])
        if h is not None:
            return h
    if h is not None:
        reconcile(res["when"], h["when"], both=sane(text, h["when"]))
    if h is not None and sane(text, h["when"]):
        said = len(re.findall(r"not the case|\bneither\b|\bunless\b|none of (?:these|the following) (?:is|are|holds?)\b",
                              text.lower()))
        if _nots(res["when"]) != said and _nots(h["when"]) == said:
            log("LLM negation count differs from the text (parser result used)")
            return h
        mine, theirs = _leaves(h["when"]), _leaves(res["when"])
        extra = theirs - mine
        if extra and mine <= theirs and all(json.loads(x)["fact"] in ("event.type", "event.amount") for x in extra):
            log("LLM added tests the text does not state (parser result used):", sorted(extra))
            return h
    if not sane(text, res["when"]):
        log("LLM result failed number check:", json.dumps(res["when"], ensure_ascii=False))
        if h is not None and sane(text, h["when"]):
            return h
    elif h is not None and h["when"] != res["when"]:
        log("heuristic differs from LLM (LLM used). heuristic:", json.dumps(h["when"], ensure_ascii=False),
            "| LLM:", json.dumps(res["when"], ensure_ascii=False))
    return res


def _llm_into_cache(todo, heur, deadline):
    """Ask the LLM for every text in todo; cache the checked results. Returns the texts still unresolved."""
    if not SEM.acquire(timeout=max(0.0, deadline - time.monotonic() - 1.5)):
        return todo
    try:
        with CLOCK:  # another night may have compiled the same text meanwhile
            todo = [t for t in todo if t not in CACHE]
        if not todo or time.monotonic() < COOL[0]:
            return todo
        return _llm_calls(todo, heur, deadline)
    finally:
        SEM.release()


def _llm_calls(todo, heur, deadline):
    parts = [todo[i:i + 5] for i in range(0, len(todo), 5)]
    futs = [(p, POOL.submit(llm, p, deadline)) for p in parts]
    left = []
    for p, f in futs:
        try:
            raws = f.result()
        except Exception as ex:
            log("LLM unavailable for", len(p), "rule(s):", repr(ex)[:120])
            left += p
            continue
        for t, raw in zip(p, raws):
            try:
                c = finish(t, raw, heur.get(t))
                with CLOCK:
                    CACHE[t] = c
            except Exception as ex:
                log("LLM rule unusable:", repr(ex)[:120])
                left.append(t)
    return left


def _build(rules, texts, heur):
    out = {}
    for r, t in zip(rules, texts):
        with CLOCK:
            c = CACHE.get(t)
        c = c or heur.get(t)
        if c is None:
            log("RULE DROPPED (could not compile):", r.get("id"), "|", t[:120])
            continue
        out[r["id"]] = {"id": r["id"], "when": c["when"], "then": c["then"], "stop": c["stop"]}
    return None if (rules and not out) else out


def _late(rules, texts, heur, left, on_late):
    """The LLM missed the request budget: keep trying in the background, then hand over better rules."""
    end = time.monotonic() + LATE_S
    while left and time.monotonic() < end:
        time.sleep(max(2.0, COOL[0] - time.monotonic()))
        left = _llm_into_cache(left, heur, min(end, time.monotonic() + 20))
    if not left:
        log("late LLM result ready; upgrading", len(rules), "rule(s)")
        try:
            on_late(_build(rules, texts, heur))
        except Exception as ex:
            log("late upgrade failed", repr(ex))


def compile_ruleset(ruleset, on_late=None):
    """Returns {rule_id: compiled rule}; a rule that cannot be compiled is left out. None if nothing usable.
    If the LLM could not answer in time, the built-in parser's rules are returned now and on_late(better)
    is called later, once the LLM has answered."""
    try:
        rules = [r for r in (ruleset.get("rules") or []) if isinstance(r, dict) and r.get("enabled")]
        deadline = time.monotonic() + BUDGET
        texts = [str(r.get("text", "")) for r in rules]
        with CLOCK:
            todo = [t for t in dict.fromkeys(texts) if t not in CACHE]
        heur = {}
        for t in todo:
            try:
                heur[t] = heuristic(t)
            except Exception as ex:
                log("built-in parser failed:", repr(ex)[:120], "|", t[:100])
        if not KEY:
            with CLOCK:
                CACHE.update(heur)
        elif todo:
            left = _llm_into_cache(todo, heur, deadline)
            if left and on_late is not None:
                threading.Thread(target=_late, args=(rules, texts, heur, left, on_late), daemon=True).start()
        return _build(rules, texts, heur)
    except Exception as ex:
        log("ruleset error", repr(ex))
        return None


if __name__ == "__main__":
    for line in sys.stdin.read().split("\n\n"):
        if line.strip():
            try:
                print(json.dumps(heuristic(line.strip()), ensure_ascii=False))
            except Exception as ex:
                print("FAIL", repr(ex))


_heuristic = heuristic


def heuristic(text):
    r = _heuristic(text)
    guard(text, r["when"])
    return r
