from datetime import datetime

from app.rules.evaluator import evaluate
from app.validation import IN_TYPES, MONEY_TYPES


def ack():
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def verdict(state, event):
    ref = str(event["ref_seq"])
    original = state.responses.get(ref, {}).get("event")
    if not original:
        return
    hold = state.holds.get(ref)
    if hold and hold["open"]:
        if event["verdict"] == "FRAUD":
            state.accounts[hold["account_id"]] += hold["amount"]
        elif hold.get("recipient"):
            state.accounts[hold["recipient"]] += hold["amount"]
        hold["open"] = False
    if event["verdict"] == "FRAUD" and original["type"] == "TRANSFER":
        payee = original["counterparty"]["account_id"]
        if payee not in state.fraud_payees:
            state.fraud_payees.append(payee)


def apply_event(state, event):
    kind = event["type"]
    if kind not in MONEY_TYPES:
        if kind == "ANALYST_VERDICT":
            verdict(state, event)
        if kind == "SESSION_END":
            state.ended = True
        return ack()
    account, amount = event["account_id"], event["amount"]
    decision, reasons, matched, actions, facts = "APPROVE", ["NONE"], [], [], None
    matches = []
    if kind in IN_TYPES:
        state.accounts[account] += amount
    elif account in state.frozen:
        decision, reasons = "DECLINE", ["ACCOUNT_FROZEN"]
    elif state.accounts[account] < amount:
        decision, reasons = "DECLINE", ["INSUFFICIENT_FUNDS"]
    else:
        decision, reasons, matches, facts = evaluate(state, event)
        matched = [rule["id"] for rule in matches]
        hour = datetime.fromisoformat(event["ts"]).strftime("%Y-%m-%dT%H")
        if decision == "HOLD":
            if state.capacity.get(hour, 0) >= state.config["hold_capacity_per_hour"]:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                state.capacity[hour] = state.capacity.get(hour, 0) + 1
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"]["freeze"] for r in matches):
            if account not in state.frozen:
                state.frozen.append(account)
            actions = [{"type": "FREEZE", "account_id": account}]
        recipient = event["counterparty"]["account_id"] if kind == "TRANSFER" and event["rail"] == "INTERNAL" else None
        if decision in {"APPROVE", "HOLD"}:
            state.accounts[account] -= amount
            if decision == "APPROVE" and recipient:
                state.accounts[recipient] += amount
            elif decision == "HOLD":
                state.holds[str(event["seq"])] = {"account_id": account, "amount": amount,
                                                       "recipient": recipient, "open": True}
    response = {"decision": decision, "reason_codes": reasons, "matched_rules": matched,
                "actions": actions, "balance_after": state.accounts[account]}
    if facts is not None:
        response["facts"] = facts
    response["explanation"] = (f"{decision}; reasons={','.join(reasons)}; matched={','.join(matched) or 'none'}; "
                               f"facts={facts if facts is not None else 'rules not evaluated'}; "
                               f"available balance={state.accounts[account]} Taka.")
    return response
