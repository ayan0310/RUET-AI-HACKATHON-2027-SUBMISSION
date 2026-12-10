"""Organizer policy: strictest matched decision wins; only its reasons count."""
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def combine(matches, default):
    if not matches:
        return default["decision"], [default["reason"]]
    decision = max((rule["then"]["decision"] for rule in matches), key=SEVERITY.__getitem__)
    reasons = list(dict.fromkeys(rule["then"]["reason"] for rule in matches
                                if rule["then"]["decision"] == decision))
    reasons = [reason for reason in reasons if reason != "NONE"] or ["NONE"]
    return decision, reasons
