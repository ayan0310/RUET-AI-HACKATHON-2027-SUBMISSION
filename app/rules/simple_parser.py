"""Exact grammar fast path; unsupported wording always goes to the AI compiler."""
import re


REASONS = {"with no fraud reason": "NONE", "as an account takeover": "ACCOUNT_TAKEOVER",
           "as mule activity": "MULE_ACTIVITY", "as a social engineering scam": "SOCIAL_ENGINEERING_SCAM",
           "as card testing": "CARD_TESTING", "as a dormant reactivation": "DORMANT_REACTIVATION"}
AMOUNT_RULE = re.compile(
    r"If the amount is (?P<comparison>at least|more than|less than|no more than) "
    r"(?P<value>-?[0-9]+) Taka, (?P<decision>approve|hold|decline) it"
    r"(?P<analysts> for the analysts)? (?P<reason>" + "|".join(map(re.escape, REASONS)) + r")"
    r"(?P<freeze>, freeze the account)?, and (?P<stop>keep checking the rest|don't check any further rules)\.\Z")


def parse_amount_rules(source):
    translated = []
    for rule in source["rules"]:
        if not rule["enabled"]:
            continue
        match = AMOUNT_RULE.fullmatch(rule["text"])
        if not match:
            return None
        parts = match.groupdict()
        decision = parts["decision"].upper()
        if (parts["analysts"] and decision != "HOLD") or (parts["freeze"] and decision != "DECLINE"):
            return None
        translated.append({"id": rule["id"],
            "when": {"fact": "event.amount", "op": {"at least": "gte", "more than": "gt",
                     "less than": "lt", "no more than": "lte"}[parts["comparison"]], "value": int(parts["value"])},
            "then": {"decision": decision, "reason": REASONS[parts["reason"]], "freeze": bool(parts["freeze"])},
            "stop": parts["stop"] == "don't check any further rules"})
    return {"rules": translated}
