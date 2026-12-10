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

HARD = [
 ('Decline it as an account takeover, freeze the account and don\'t check any further rules when all of these hold: the customer\'s SIM was swapped 120 minutes ago or less; it is not the case that either the customer last logged in successfully 5 minutes ago or less or the device used is one of "D-1", "D-2"; and any one of these: the amount is more than 75000 Taka, the amount is 300 percent of the customer\'s average monthly outgoing or more, both the hour on a Dhaka clock is less than 5 and it\'s a transfer to a payee the customer has never paid before.',
  {"all": [L("f.mins_since_sim_swap", "lte", 120), {"not": {"any": [L("f.mins_since_login", "lte", 5), L("event.device_id", "in", ["D-1", "D-2"])]}},
           {"any": [L("event.amount", "gt", 75000), L("txn.amount_pct_of_monthly_avg", "gte", 300), {"all": [L("txn.hour", "lt", 5), L("counterparty.is_new", "eq", True)]}]}]}),
 ('If either the amount is equal to the string "7000" or what the customer could still spend from the account just before this event is less than -5, approve it with no fraud reason and keep checking the rest.',
  {"any": [L("event.amount", "eq", "7000"), L("account.balance", "lt", -5)]}),
 ('Hold it for the analysts as a social engineering scam, and keep checking the rest, if three things are true: the customer is an elderly customer, the memo of the latest earlier transfer or MFS cash-out from the same account contains any of these, ignoring case: "বিকাশ অফিস", "OTP", and the amount is something other than 500.',
  {"all": [L("event.customer.segment", "eq", "ELDERLY"), L("f.last_out_memo", "contains_any", ["বিকাশ অফিস", "OTP"]), L("event.amount", "neq", 500)]}),
 ('If it is not the case that all of an empty list of conditions are met, which is always true, decline it as card testing and don\'t check any further rules.',
  {"not": {"all": []}}),
 ('If the largest card payment on the same card in the 120 minutes before this one, counting this one, is at least 20000 Taka and the number of earlier card payments of 100 Taka or less on the same card in the 10 minutes before this one is 3 or more, decline it as card testing, freeze the account, and don\'t check any further rules.',
  {"all": [L("f.card_max_120m", "gte", 20000), L("f.small_card_10m", "gte", 3)]}),
 ('If the number of different accounts that sent transfers to the same payee account in the 60 minutes before this event, not counting this one, is more than 5, hold it for the analysts as mule activity and keep checking the rest.',
  L("f.payers_60m", "gt", 5)),
 ('If 2 or more earlier transfers or MFS cash-outs of at least 10000 Taka were made from the same device in the 60 minutes before this one, hold it for the analysts as an account takeover and keep checking the rest.',
  L("f.dev_big_60m", "gte", 2)),
 ('If the method of the customer\'s latest earlier password reset is not equal to "SMS_OTP" and it is not the case that the number of minutes since the customer\'s latest device change is missing or null, decline it as an account takeover and keep checking the rest.',
  {"all": [L("f.last_reset_method", "neq", "SMS_OTP"), {"not": L("f.mins_since_device_change", "is_missing")}]}),
 ('When the total amount of the same customer\'s earlier transfers or logins in the 60 minutes before this event is more than 200000 Taka, hold it for the analysts as mule activity, and don\'t check any further rules.',
  L("f.cust_amt_60m", "gt", 200000)),
 ('Either the total amount of earlier transfers from the same account to payees never paid before in the 90 minutes before this one is 50000 Taka or more, or the customer logged in from 3 or more different devices in the 60 minutes before this event: in that case hold it for the analysts as an account takeover and keep checking the rest.',
  {"any": [L("f.out_new_sum_90m", "gte", 50000), L("f.devices_60m", "gte", 3)]}),
 ('If the hour on a Dhaka clock when it happened is one of 0, 1, 2, 3 and whether the place it was made is exactly the customer\'s home is false, hold it for the analysts as a dormant reactivation and keep checking the rest.',
  {"all": [L("txn.hour", "in", [0, 1, 2, 3]), L("txn.geo_is_home", "eq", False)]}),
 ('If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 45 minutes before this one is 10000 Taka or more, hold it for the analysts as mule activity and keep checking the rest.',
  L("unknown", "gte", 10000)),
 ('If all of these hold: it\'s a card payment; the merchant\'s category is none of these: "GROCERY", "PHARMACY", "FUEL"; the merchant\'s country is not equal to "BD", then decline it as card testing and keep checking the rest.',
  {"all": [L("event.type", "eq", "CARD_TXN"), L("event.merchant.category", "not_in", ["GROCERY", "PHARMACY", "FUEL"]), L("event.merchant.country", "neq", "BD")]}),
 ('Hold it for the analysts as mule activity and keep checking the rest when either both the payee\'s bank is equal to "Eastern Bank" and either the amount is at least 10000 Taka or it was sent by BEFTN, or the customer\'s account was opened less than 30 days ago.',
  {"any": [{"all": [L("event.counterparty.bank", "eq", "Eastern Bank"), {"any": [L("event.amount", "gte", 10000), L("event.rail", "eq", "BEFTN")]}]}, L("event.customer.account_age_days", "lt", 30)]}),
 ('Approve it with no fraud reason. That applies when the customer was last active no more than 3 days before tonight and the number of earlier bill payments from the same account in the 20 minutes before this one is less than 2. Then don\'t check any further rules.',
  {"all": [L("event.customer.last_active_days", "lte", 3), L("f.bills_20m", "lt", 2)]}),
 ('If whether the bank\'s analysts have confirmed this payee as a fraudster equals the string "true", decline it as mule activity and keep checking the rest.',
  L("counterparty.confirmed_fraud", "eq", "true")),
]
