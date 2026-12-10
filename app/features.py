"""The published feature table, expressed as data; no inferred feature windows."""
from dataclasses import dataclass
from datetime import date, datetime

from app.validation import OUT_TYPES

EVENT_FIELDS = {
    "type", "amount", "account_id", "customer.id", "customer.segment", "customer.age_band",
    "customer.account_age_days", "customer.last_active_days", "customer.avg_monthly_out",
    "customer.home_geo", "geo", "device_id", "rail", "memo", "counterparty.account_id",
    "counterparty.bank", "counterparty.name", "counterparty.first_seen", "agent_id", "card_id",
    "merchant.id", "merchant.category", "merchant.country", "entry_mode", "biller_category",
    "source", "source_country", "success", "old_device_id", "new_device_id", "method",
    "beneficiary.account_id", "beneficiary.bank", "beneficiary.name", "ref_seq", "verdict",
}
BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def get(obj, path):
    for part in path.split("."):
        if not isinstance(obj, dict) or part not in obj:
            return None
        obj = obj[part]
    return obj


def typed(value):
    return (type(value).__name__, value)


@dataclass(frozen=True)
class Feature:
    types: tuple[str, ...]
    key: str
    window: int | None = None
    aggregation: str = "count"
    include_current: bool = False
    predicate: str = ""
    value: str = "amount"

    def description(self):
        return (f"{self.aggregation}; events={','.join(self.types)}; same key={self.key}; "
                f"inclusive window minutes={self.window}; include current={self.include_current}; "
                f"filter={self.predicate or 'none'}; value={self.value}. "
                "No matching events: count/sum/distinct=0, max/last/since=missing. "
                "Missing current grouping key always means missing.")


FEATURES = {}


def add(name, types, key="account_id", window=None, aggregation="count", include=False, predicate="", value="amount"):
    FEATURES["f." + name] = Feature(tuple(types), key, window, aggregation, include, predicate, value)


add("agents_90m", ["MFS_CASHOUT"], window=90, aggregation="distinct", include=True, value="agent_id")
add("bills_20m", ["BILL_PAY"], window=20)
for name, window in [("card_30m", 30), ("card_cnt_5m", 5), ("card_count_10m", 10), ("card_txn_15m", 15)]:
    add(name, ["CARD_TXN"], "card_id", window)
add("card_max_120m", ["CARD_TXN"], "card_id", 120, "max", True)
add("card_max_30m", ["CARD_TXN"], "card_id", 30, "max")
add("cash_count_60m", ["MFS_CASHOUT"], "customer.id", 60)
add("cash_max_45m", ["MFS_CASHOUT"], window=45, aggregation="max")
add("cashouts_10m", ["MFS_CASHOUT"], window=10)
add("cp_senders_30m", ["TRANSFER"], "counterparty.account_id", 30, "distinct", True, value="account_id")
add("cust_amt_60m", ["TRANSFER", "LOGIN"], "customer.id", 60, "sum")
add("dev_big_60m", ["TRANSFER", "MFS_CASHOUT"], "device_id", 60, predicate="amount_gte_10000")
add("dev_fail_30m", ["LOGIN"], "device_id", 30, predicate="failed")
add("dev_people_60m", ["LOGIN", "TRANSFER"], "device_id", 60, "distinct", value="customer.id")
add("devices_60m", ["LOGIN"], "customer.id", 60, "distinct", value="device_id")
add("failed_25m", ["LOGIN"], "customer.id", 25, predicate="failed")
for window in (20, 30, 45, 60):
    add(f"failed_logins_{window}m", ["LOGIN"], "customer.id", window, predicate="failed")
add("last_memo", ["TRANSFER"], aggregation="last", value="memo")
add("last_out_memo", ["TRANSFER", "MFS_CASHOUT"], aggregation="last", value="memo")
add("last_reset_method", ["PASSWORD_RESET"], "customer.id", aggregation="last", value="method")
for name, types, key, predicate in [
    ("device_change", ["DEVICE_CHANGE"], "customer.id", ""),
    ("fail", ["LOGIN"], "customer.id", "failed"),
    ("login", ["LOGIN"], "customer.id", "successful"),
    ("out", sorted(OUT_TYPES), "account_id", ""),
    ("reset", ["PASSWORD_RESET"], "customer.id", ""),
    ("sim_swap", ["SIM_SWAP"], "customer.id", ""),
]:
    add("mins_since_" + name, types, key, aggregation="since", predicate=predicate)
add("new_device", ["DEVICE_CHANGE"], "customer.id", aggregation="last", value="new_device_id")
add("out_cnt_60m", sorted(OUT_TYPES), window=60)
for window in (10, 15, 20, 25, 30):
    add(f"out_count_{window}m", sorted(OUT_TYPES), window=window)
add("out_new_sum_90m", ["TRANSFER"], window=90, aggregation="sum", predicate="new_payee")
add("out_sum_30m_inc", sorted(OUT_TYPES), window=30, aggregation="sum", include=True)
for window in (15, 30, 60, 90):
    add(f"out_sum_{window}m", sorted(OUT_TYPES), window=window, aggregation="sum")
add("payers_60m", ["TRANSFER"], "counterparty.account_id", 60, "distinct", value="account_id")
add("senders_15m", ["TRANSFER"], "counterparty.account_id", 15, "distinct", True, value="account_id")
add("senders_to_cp_60m", ["TRANSFER"], "counterparty.account_id", 60, "distinct", True, value="account_id")
add("small_card_10m", ["CARD_TXN"], "card_id", 10, predicate="amount_lte_100")
add("tr_max_60m", ["TRANSFER"], window=60, aggregation="max")


def qualifies(event, predicate):
    if predicate == "failed":
        return event.get("success") is False
    if predicate == "successful":
        return event.get("success") is True
    if predicate == "amount_gte_10000":
        return type(event.get("amount")) is int and event["amount"] >= 10000
    if predicate == "amount_lte_100":
        return type(event.get("amount")) is int and event["amount"] <= 100
    if predicate == "new_payee":
        return get(event, "counterparty.first_seen") is None
    return True


class Facts:
    def __init__(self, state, event):
        self.state, self.event = state, event
        self.now = datetime.fromisoformat(event["ts"])
        self.cache = {}

    def read(self, name):
        if name not in self.cache:
            self.cache[name] = self.compute(name)
        return self.cache[name]

    def compute(self, name):
        e, state = self.event, self.state
        if name.startswith("event."):
            path = name[6:]
            return get(e, path) if path in EVENT_FIELDS else None
        if name in BUILTINS:
            if e["type"] not in OUT_TYPES:
                return None
            if name == "account.balance":
                return state.accounts[e["account_id"]]
            if name == "txn.hour":
                return self.now.hour
            if name == "txn.geo_is_home":
                return e["geo"] == e["customer"]["home_geo"] if "geo" in e else None
            if name == "txn.amount_pct_of_monthly_avg":
                return e["amount"] * 100 // max(1, e["customer"]["avg_monthly_out"])
            if e["type"] != "TRANSFER":
                return None
            cp = e["counterparty"]
            if name == "counterparty.is_new":
                return cp["first_seen"] is None
            if name == "counterparty.first_seen_days":
                return (self.now.date() - date.fromisoformat(cp["first_seen"])).days if cp["first_seen"] else None
            if name == "counterparty.confirmed_fraud":
                return cp["account_id"] in state.fraud_payees
            if name == "counterparty.mins_since_beneficiary_add":
                for past in reversed(state.history):
                    if (past["type"] == "BENEFICIARY_ADD" and
                        get(past, "customer.id") == e["customer"]["id"] and
                        get(past, "beneficiary.account_id") == cp["account_id"]):
                        return int((self.now - datetime.fromisoformat(past["ts"])).total_seconds() // 60)
                return None
        spec = FEATURES.get(name)
        if spec is None:
            return None
        key = get(e, spec.key)
        if key is None:
            return None
        matches = []
        # Preserve the full history: newly introduced rules may read old events.
        candidates = state.history + [e] if spec.include_current else state.history
        for past in candidates:
            if past["type"] not in spec.types or typed(get(past, spec.key)) != typed(key):
                continue
            delta = (self.now - datetime.fromisoformat(past["ts"])).total_seconds()
            if delta < 0 or (spec.window is not None and delta > spec.window * 60):
                continue
            if qualifies(past, spec.predicate):
                matches.append(past)
        if spec.aggregation == "count":
            return len(matches)
        if spec.aggregation == "since":
            return int((self.now - datetime.fromisoformat(matches[-1]["ts"])).total_seconds() // 60) if matches else None
        if spec.aggregation == "last":
            return get(matches[-1], spec.value) if matches else None
        values = [get(past, spec.value) for past in matches if get(past, spec.value) is not None]
        if spec.aggregation == "distinct":
            return len({typed(value) for value in values})
        values = [value for value in values if type(value) is int]
        if spec.aggregation == "sum":
            return sum(values)
        return max(values) if values else None
