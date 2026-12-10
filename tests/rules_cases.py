"""Hand-written rule texts with their exact meaning, used to check both compilers."""
L = lambda f, o, v=None: {"fact": f, "op": o} if o == "is_missing" else {"fact": f, "op": o, "value": v}
CASES = [
 ('Hold it for the analysts as card testing when the same card has made 3 or more card payments in the 5 minutes before this one and the amount is no more than 100 Taka. Keep checking the rest.',
  {"all": [L("f.card_cnt_5m", "gte", 3), L("event.amount", "lte", 100)]}),
 ('If it is not the case that this event was made from the customer\'s home city, and the memo contains any of these, ignoring case: "urgent", "জরুরি", "lottery", decline it as a social engineering scam and keep checking the rest.',
  {"all": [{"not": L("txn.geo_is_home", "eq", True)}, L("event.memo", "contains_any", ["urgent", "জরুরি", "lottery"])]}),
 ('Decline it as a dormant reactivation and freeze the account if the customer was last active 365 days or more before tonight and either the amount is more than 20000 Taka or the transfer is sent by RTGS. Don\'t check any further rules.',
  {"all": [L("event.customer.last_active_days", "gte", 365), {"any": [L("event.amount", "gt", 20000), L("event.rail", "eq", "RTGS")]}]}),
 ('If the number of different accounts that sent transfers to the same payee account in the 60 minutes before this event, counting this one too, is at least 4, hold it for the analysts as mule activity and don\'t check any further rules.',
  L("f.senders_to_cp_60m", "gte", 4)),
 ('Approve it with no fraud reason and don\'t check any further rules when the customer\'s segment is one of "BUSINESS", "SALARIED" and the customer first paid this payee 30 days ago or more.',
  {"all": [L("event.customer.segment", "in", ["BUSINESS", "SALARIED"]), L("counterparty.first_seen_days", "gte", 30)]}),
 ('If the customer\'s risk score is more than 80, decline it as an account takeover and keep checking the rest.',
  L("unknown", "gt", 80)),
 ('If whether this is a transfer to a payee the customer has never paid before equals the number 1, hold it for the analysts as mule activity and keep checking the rest.',
  L("counterparty.is_new", "eq", 1)),
 ('Any one of these is enough to hold it for the analysts as an account takeover, and keep checking the rest: the customer\'s password was reset 30 minutes ago or less; the customer changed device 20 minutes ago or less; both the customer failed to log in at least 3 times in the 30 minutes before this event and the hour on the Dhaka clock is less than 6.',
  {"any": [L("f.mins_since_reset", "lte", 30), L("f.mins_since_device_change", "lte", 20), {"all": [L("f.failed_logins_30m", "gte", 3), L("txn.hour", "lt", 6)]}]}),
 ('If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, with this one included, is 100000 Taka or more, hold it for the analysts as an account takeover and keep checking the rest.',
  L("f.out_sum_30m_inc", "gte", 100000)),
 ('Decline it as card testing if the merchant\'s country is none of these: "BD" and the card was used online, and keep checking the rest.',
  {"all": [L("event.merchant.country", "not_in", ["BD"]), L("event.entry_mode", "eq", "ONLINE")]}),
 ('If the customer has failed to log in 2 or more times in the 50 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.',
  L("unknown", "gte", 2)),
 ('If the memo of the latest earlier transfer from the same account is missing or null and the amount is 150 percent of the customer\'s average monthly outgoing or more, hold it for the analysts as a social engineering scam, and don\'t check any further rules.',
  {"all": [L("f.last_memo", "is_missing"), L("txn.amount_pct_of_monthly_avg", "gte", 150)]}),
 ('When the number of earlier MFS cash-outs by the same customer in the 60 minutes before this one is more than 2 and the number of different agents used for MFS cash-outs from the same account in the 90 minutes before this one, this one included, is 3 or more, decline it as mule activity, freeze the account and don\'t check any further rules.',
  {"all": [L("f.cash_count_60m", "gt", 2), L("f.agents_90m", "gte", 3)]}),
 ('Hold it for the analysts as an account takeover and keep checking the rest if the payee is one the bank\'s analysts have confirmed as a fraudster, or the customer added this payee as a beneficiary 10 minutes ago or less.',
  {"any": [L("counterparty.confirmed_fraud", "eq", True), L("counterparty.mins_since_beneficiary_add", "lte", 10)]}),
 ('If the customer is aged 60 or more and the largest transfer from the same account in the 60 minutes before this one is at least 40000 Taka and the biller category is one of an empty list of values, which is never true, decline it as a social engineering scam and keep checking the rest.',
  {"all": [L("event.customer.age_band", "eq", "60+"), L("f.tr_max_60m", "gte", 40000), L("event.biller_category", "in", [])]}),
]

def norm(c):
    if "fact" in c:
        c = dict(c)
        if c["fact"].startswith("unknown") or not __import__("engine").known(c["fact"]):
            c["fact"] = "unknown"
        return c
    for k in ("all", "any"):
        if k in c:
            return {k: [norm(x) for x in c[k]]}
    return {"not": norm(c["not"])}
