import copy
import json
from datetime import datetime, timedelta

from app.errors import CompilationError
from app.rules.compiler import validate_compilation

CUSTOMER = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
            "last_active_days": 1, "avg_monthly_out": 10000, "home_geo": "Rajshahi"}


def event(seq, kind="TRANSFER", session="S-1", seconds=None, **overrides):
    ts = (datetime.fromisoformat("2026-12-10T22:00:00+06:00") + timedelta(seconds=seq if seconds is None else seconds)).isoformat()
    e = {"session_id": session, "seq": seq, "type": kind, "ts": ts, "received_at": ts}
    if kind not in {"SESSION_START", "SESSION_END", "RULES_UPDATE", "ANALYST_VERDICT"}:
        e["customer"] = copy.deepcopy(CUSTOMER)
    if kind in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"}:
        e.update(account_id="A-1", amount=100)
    if kind == "TRANSFER":
        e.update(rail="NPSB", device_id="D-1", geo="Dhaka",
                 counterparty={"account_id": "X-1", "bank": "Other Bank", "name": "Payee", "first_seen": None})
    if kind == "LOGIN":
        e.update(device_id="D-1", geo="Dhaka", success=False)
    if kind == "MFS_CASHOUT":
        e.update(agent_id="AG-1", geo="Dhaka")
    if kind == "CARD_TXN":
        e.update(card_id="K-1", merchant={"id": "M-1", "category": "GROCERY", "country": "BD"}, entry_mode="ONLINE")
    if kind == "BILL_PAY":
        e["biller_category"] = "ELECTRICITY"
    if kind == "SALARY_CREDIT":
        e["source"] = "Employer"
    if kind == "REMITTANCE_IN":
        e["source_country"] = "MY"
    if kind == "PASSWORD_RESET":
        e.update(device_id="D-1", method="SMS_OTP")
    if kind == "DEVICE_CHANGE":
        e.update(old_device_id="D-1", new_device_id="D-2")
    if kind == "BENEFICIARY_ADD":
        e["beneficiary"] = {"account_id": "X-1", "bank": "Other Bank", "name": "Payee"}
    e.update(copy.deepcopy(overrides))
    return e


def leaf(fact="event.amount", op="gte", value=0):
    return {"fact": fact, "op": op, "value": value}


def rule(ident="R-1", when=None, decision="HOLD", reason="ACCOUNT_TAKEOVER", freeze=False, stop=False, priority=1, enabled=True):
    return {"id": ident, "priority": priority, "enabled": enabled,
            "when": when if when is not None else {"all": []},
            "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


def ruleset(rules=None, version="V-1", default="APPROVE"):
    return {"version": version, "default": {"decision": default, "reason": "NONE"},
            "rules": [{"id": r["id"], "priority": r["priority"], "enabled": r["enabled"],
                       "text": json.dumps({k: v for k, v in r.items() if k not in {"enabled", "priority"}})}
                      for r in (rules or [])]}


def start(session="S-1", balance=1000, rules=None, capacity=5, gap=15):
    return event(1, "SESSION_START", session, config={
        "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": capacity, "gap_timeout_ms": gap,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance},
                     {"account_id": "A-2", "customer_id": "C-2", "balance": 100}],
        "rules": ruleset(rules)})


class DirectCompiler:
    """Test-only translator: JSON test texts isolate engine correctness from AI."""
    async def compile(self, source):
        if source["version"] == "FAIL":
            raise CompilationError("Injected failure")
        return validate_compilation(source, {"rules": [json.loads(r["text"]) for r in source["rules"] if r["enabled"]]})
