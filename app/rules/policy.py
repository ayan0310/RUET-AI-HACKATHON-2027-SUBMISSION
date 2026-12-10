"""Explicit assumption: severity wins; unique reasons retain match order.

The provided statement does not specify multi-match combination. Keep this
policy isolated so organizer clarification can change it without engine edits.
"""
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def combine(matches, default):
    if not matches:
        return default["decision"], [default["reason"]]
    decision = max((rule["then"]["decision"] for rule in matches), key=SEVERITY.__getitem__)
    reasons = list(dict.fromkeys(rule["then"]["reason"] for rule in matches))
    return decision, reasons
