import re
from datetime import date, datetime

from app.errors import ContestError

OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_TYPES = OUT_TYPES | IN_TYPES
FIELDS = {
    "SESSION_START": {"config": dict}, "SESSION_END": {}, "RULES_UPDATE": {"rules": dict},
    "ANALYST_VERDICT": {"ref_seq": int, "verdict": str},
    "BENEFICIARY_ADD": {"customer": dict, "beneficiary": dict},
    "BILL_PAY": {"customer": dict, "account_id": str, "amount": int, "biller_category": str},
    "CARD_TXN": {"customer": dict, "account_id": str, "amount": int, "card_id": str,
                 "merchant": dict, "entry_mode": str},
    "DEVICE_CHANGE": {"customer": dict, "old_device_id": str, "new_device_id": str},
    "LOGIN": {"customer": dict, "device_id": str, "geo": str, "success": bool},
    "MFS_CASHOUT": {"customer": dict, "account_id": str, "amount": int, "agent_id": str, "geo": str},
    "PASSWORD_RESET": {"customer": dict, "device_id": str, "method": str},
    "REMITTANCE_IN": {"customer": dict, "account_id": str, "amount": int, "source_country": str},
    "SALARY_CREDIT": {"customer": dict, "account_id": str, "amount": int, "source": str},
    "SIM_SWAP": {"customer": dict},
    "TRANSFER": {"customer": dict, "account_id": str, "amount": int, "rail": str,
                 "device_id": str, "geo": str, "counterparty": dict},
}
CUSTOMER = {"id": str, "segment": str, "age_band": str, "account_age_days": int,
            "last_active_days": int, "avg_monthly_out": int, "home_geo": str}
ENUMS = {
    "rail": {"NPSB", "BEFTN", "RTGS", "INTERNAL"}, "entry_mode": {"ONLINE", "POS"},
    "verdict": {"FRAUD", "LEGIT"},
    "segment": {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"},
    "age_band": {"18-25", "26-35", "36-45", "46-59", "60+"},
}
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00\Z")


def timestamp(value):
    if not isinstance(value, str) or not STAMP.fullmatch(value):
        raise ContestError("INVALID_FIELD")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ContestError("INVALID_FIELD") from None


def require(obj, fields):
    for key, expected in fields.items():
        if key not in obj or obj[key] is None:
            raise ContestError("MISSING_FIELD")
        if type(obj[key]) is not expected:
            raise ContestError("INVALID_FIELD")
        if key in ENUMS and obj[key] not in ENUMS[key]:
            raise ContestError("INVALID_FIELD")


def validate(event):
    if type(event) is not dict:
        raise ContestError("MALFORMED_JSON")
    require(event, {"session_id": str, "seq": int, "type": str, "ts": str, "received_at": str})
    if not event["session_id"] or event["seq"] < 1:
        raise ContestError("INVALID_FIELD")
    if event["type"] not in FIELDS:
        raise ContestError("UNKNOWN_TYPE")
    ts, received = timestamp(event["ts"]), timestamp(event["received_at"])
    if received < ts:
        raise ContestError("INVALID_FIELD")
    require(event, FIELDS[event["type"]])
    if "amount" in FIELDS[event["type"]] and event["amount"] <= 0:
        raise ContestError("INVALID_FIELD")
    if "customer" in FIELDS[event["type"]]:
        require(event["customer"], CUSTOMER)
        if any(event["customer"][key] < 0 for key in ("account_age_days", "last_active_days", "avg_monthly_out")):
            raise ContestError("INVALID_FIELD")
    if event["type"] in {"TRANSFER", "MFS_CASHOUT"} and event.get("memo") is not None:
        if type(event["memo"]) is not str:
            raise ContestError("INVALID_FIELD")
    if event["type"] == "TRANSFER":
        cp = event["counterparty"]
        require(cp, {"account_id": str, "bank": str, "name": str})
        if "first_seen" not in cp:
            raise ContestError("MISSING_FIELD")
        if cp["first_seen"] is not None:
            if type(cp["first_seen"]) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cp["first_seen"]):
                raise ContestError("INVALID_FIELD")
            try:
                date.fromisoformat(cp["first_seen"])
            except ValueError:
                raise ContestError("INVALID_FIELD") from None
    if event["type"] == "BENEFICIARY_ADD":
        require(event["beneficiary"], {"account_id": str, "bank": str, "name": str})
    if event["type"] == "CARD_TXN":
        require(event["merchant"], {"id": str, "category": str, "country": str})
    if event["type"] == "ANALYST_VERDICT" and event["ref_seq"] < 1:
        raise ContestError("INVALID_FIELD")
    if event["type"] == "SESSION_START":
        if event["seq"] != 1:
            raise ContestError("INVALID_FIELD")
        cfg = event["config"]
        require(cfg, {"night_start": str, "night_end": str, "hold_capacity_per_hour": int,
                      "gap_timeout_ms": int, "accounts": list, "rules": dict})
        if timestamp(cfg["night_end"]) <= timestamp(cfg["night_start"]):
            raise ContestError("INVALID_FIELD")
        if cfg["hold_capacity_per_hour"] < 0 or cfg["gap_timeout_ms"] < 0:
            raise ContestError("INVALID_FIELD")
        ids, customers = set(), set()
        for account in cfg["accounts"]:
            if type(account) is not dict:
                raise ContestError("INVALID_FIELD")
            require(account, {"account_id": str, "customer_id": str, "balance": int})
            if account["balance"] < 0 or account["account_id"] in ids or account["customer_id"] in customers:
                raise ContestError("INVALID_FIELD")
            ids.add(account["account_id"])
            customers.add(account["customer_id"])
    return event


def validate_accounts(event, accounts):
    if event["type"] not in MONEY_TYPES:
        return
    if event["account_id"] not in accounts:
        raise ContestError("UNKNOWN_ACCOUNT")
    if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
        if event["counterparty"]["account_id"] not in accounts:
            raise ContestError("UNKNOWN_ACCOUNT")
