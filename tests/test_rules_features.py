import copy
import json

import httpx
import pytest

from app.errors import CompilationError
from app.features import FEATURES, Facts
from app.rules.compiler import RuleCompiler, validate_compilation
from app.rules.evaluator import compare, evaluate
from app.state import SessionState
from app.storage import SQLiteStorage
from app.validation import validate
from tests.helpers import event, leaf, rule, ruleset, start


def state(history=None, rules=None):
    cfg = start()["config"]
    return SessionState("S-1", cfg, {"A-1": 1000, "A-2": 100}, history=history or [],
                        rules={"version": "V", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules or []})


@pytest.mark.parametrize("fact,op,value,expected", [
    (True, "eq", 1, False), (True, "neq", 1, False), (1, "eq", True, False),
    (1, "gte", True, False), (True, "gt", 0, False),
    (None, "neq", 1, False), (None, "not_in", [], False), (None, "is_missing", 123, True),
    ("", "is_missing", None, False), ("", "contains_any", [""], True),
    ("Café", "contains_any", ["CAFE\u0301"], True), ("টাকা বোনাস", "contains_any", ["বোনাস"], True),
    ("7000", "eq", 7000, False), (1, "in", [True], False), (1, "not_in", [True], True),
    ("BD", "in", [], False), ("BD", "not_in", [], True), ("BD", "contains_any", [], False),
    (" Cash ", "eq", "Cash", False), (2**60, "gte", 2**59, True),
])
def test_strict_operators(fact, op, value, expected):
    assert compare(fact, op, value) is expected


def test_nested_missing_and_multi_match_policy():
    rules = [rule("R-β", {"any": []}, priority=0),
             rule("R-B", {"not": leaf("f.undefined_risk", "neq", 1)}, reason="MULE_ACTIVITY", priority=1),
             rule("R-A", {"all": []}, decision="DECLINE", reason="ACCOUNT_TAKEOVER", priority=1),
             rule("R-C", {"all": []}, reason="MULE_ACTIVITY", priority=2)]
    decision, reasons, matches, facts = evaluate(state(rules=rules), event(2))
    assert decision == "DECLINE"
    assert reasons == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
    assert [r["id"] for r in matches] == ["R-A", "R-B", "R-C"]
    assert facts == {"f.undefined_risk": None}


def history():
    return [event(1, "SIM_SWAP", seconds=0), event(2, "PASSWORD_RESET", seconds=60),
            event(3, "LOGIN", seconds=120), event(4, "LOGIN", seconds=180, success=True),
            event(5, "DEVICE_CHANGE", seconds=240), event(6, "BENEFICIARY_ADD", seconds=300),
            event(7, seconds=360, amount=10000, memo="Cash"), event(8, seconds=420, amount=200),
            event(9, "MFS_CASHOUT", seconds=480, amount=80, agent_id="AG-1"),
            event(10, "MFS_CASHOUT", seconds=540, amount=120, agent_id="AG-2"),
            event(11, "CARD_TXN", seconds=600, amount=50), event(12, "CARD_TXN", seconds=660, amount=150),
            event(13, "BILL_PAY", seconds=720, amount=70)]


FEATURE_EXPECTATIONS = {
    "agents_90m": 2, "bills_20m": 1, "card_30m": 2, "card_cnt_5m": 2,
    "card_count_10m": 2, "card_max_120m": 150, "card_max_30m": 150, "card_txn_15m": 2,
    "cash_count_60m": 2, "cash_max_45m": 120, "cashouts_10m": 2, "cp_senders_30m": 1,
    "cust_amt_60m": 10200, "dev_big_60m": 1, "dev_fail_30m": 1, "dev_people_60m": 1,
    "devices_60m": 1, "failed_25m": 1, "failed_logins_20m": 1, "failed_logins_30m": 1,
    "failed_logins_45m": 1, "failed_logins_60m": 1, "last_memo": None, "last_out_memo": None,
    "last_reset_method": "SMS_OTP", "mins_since_device_change": 9, "mins_since_fail": 11,
    "mins_since_login": 10, "mins_since_out": 1, "mins_since_reset": 12, "mins_since_sim_swap": 13,
    "new_device": "D-2", "out_cnt_60m": 7, "out_count_10m": 7, "out_count_15m": 7,
    "out_count_20m": 7, "out_count_25m": 7, "out_count_30m": 7, "out_new_sum_90m": 10200,
    "out_sum_30m_inc": 10970, "out_sum_15m": 10670, "out_sum_30m": 10670,
    "out_sum_60m": 10670, "out_sum_90m": 10670, "payers_60m": 1, "senders_15m": 1,
    "senders_to_cp_60m": 1, "small_card_10m": 1, "tr_max_60m": 10000,
}


@pytest.mark.parametrize("name,expected", list(FEATURE_EXPECTATIONS.items()))
def test_published_feature_values(name, expected):
    current = event(14, seconds=780, amount=300, card_id="K-1")
    assert Facts(state(history()), current).read("f." + name) == expected


def test_every_published_feature_has_an_expectation():
    assert set(FEATURES) == {"f." + name for name in FEATURE_EXPECTATIONS}


@pytest.mark.parametrize("seconds,expected", [(599, 1), (600, 1), (601, 0)])
def test_inclusive_history_window_boundary(seconds, expected):
    s = state([event(2, seconds=0)])
    assert Facts(s, event(3, seconds=seconds)).read("f.out_count_10m") == expected


def test_current_event_inclusion_and_missing_group_keys():
    current = event(2, "CARD_TXN", amount=250)
    facts = Facts(state(), current)
    assert facts.read("f.card_max_120m") == 250
    assert facts.read("f.card_max_30m") is None
    assert facts.read("f.card_count_10m") == 0
    assert facts.read("f.out_sum_30m_inc") == 250
    assert Facts(state(), event(2)).read("f.card_count_10m") is None
    assert facts.read("counterparty.is_new") is None


def test_distinct_is_typed_and_key_isolation():
    past = [event(2, "MFS_CASHOUT", agent_id=1), event(3, "MFS_CASHOUT", agent_id=True),
            event(4, "MFS_CASHOUT", agent_id="1"), event(5, "MFS_CASHOUT", account_id="A-2", agent_id="other")]
    # Typed historical values intentionally exercise the feature contract independently of input validation.
    assert Facts(state(past), event(6)).read("f.agents_90m") == 3


def test_builtins_calendar_floor_and_undefined_fields():
    current = event(14, seconds=780, amount=333)
    current["customer"]["avg_monthly_out"] = 0
    current["counterparty"]["first_seen"] = "2026-12-09"
    current["risk_score"] = 999
    facts = Facts(state(history()), current)
    assert facts.read("account.balance") == 1000
    assert facts.read("txn.hour") == 22
    assert facts.read("txn.geo_is_home") is False
    assert facts.read("txn.amount_pct_of_monthly_avg") == 33300
    assert facts.read("counterparty.first_seen_days") == 1
    assert facts.read("counterparty.mins_since_beneficiary_add") == 8
    assert facts.read("event.risk_score") is None
    assert facts.read("f.out_count_7m") is None
    assert facts.read("event.amount") == 333


@pytest.mark.parametrize("mutate,code", [
    (lambda e: e.pop("customer"), "MISSING_FIELD"),
    (lambda e: e.update(ts="2026-12-10T22:00:00Z"), "INVALID_FIELD"),
    (lambda e: e.update(seq=True), "INVALID_FIELD"),
    (lambda e: e["counterparty"].pop("first_seen"), "MISSING_FIELD"),
    (lambda e: e["counterparty"].update(first_seen="2026-02-30"), "INVALID_FIELD"),
    (lambda e: e.update(memo=123), "INVALID_FIELD"),
])
def test_schema_errors(mutate, code):
    e = event(2)
    mutate(e)
    with pytest.raises(Exception, match=code):
        validate(e)


async def test_openai_compiler_schema_cache_and_version_reuse(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    requests = []
    translated = {"rules": [{k: v for k, v in rule().items() if k not in {"priority", "enabled"}}]}
    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert payload["text"]["format"]["strict"] is True
        assert "f.cash_max_45m" in payload["instructions"]
        assert "event.amount" in payload["instructions"]
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(translated)}]}]})
    storage = SQLiteStorage(":memory:")
    await storage.open()
    compiler = RuleCompiler(storage, httpx.AsyncClient(transport=httpx.MockTransport(handle)), provider="openai")
    source = ruleset([rule()])
    compiled = await compiler.compile(source)
    source["version"] = "new-version"
    source["rules"][0]["priority"] = 50
    second = await compiler.compile(source)
    assert len(requests) == 1
    assert compiled["rules"][0]["then"]["decision"] == "HOLD"
    assert second["version"] == "new-version" and second["rules"][0]["priority"] == 50
    await compiler.close()
    await storage.close()


async def test_compiler_refusal_does_not_cache(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    storage = SQLiteStorage(":memory:")
    await storage.open()
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
        "status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "No"}]}]})))
    compiler = RuleCompiler(storage, client, provider="openai")
    with pytest.raises(CompilationError):
        await compiler.compile(ruleset([rule()]))
    assert storage.db.execute("SELECT count(*) FROM compilations").fetchone()[0] == 0
    await compiler.close()
    await storage.close()


async def test_compiler_missing_key_and_empty_rules(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    storage = SQLiteStorage(":memory:")
    await storage.open()
    compiler = RuleCompiler(storage, provider="openai")
    assert (await compiler.compile(ruleset()))["rules"] == []
    with pytest.raises(CompilationError, match="not configured"):
        await compiler.compile(ruleset([rule()]))
    await compiler.close()
    await storage.close()


def test_compiler_rejects_missing_rules_and_invalid_freeze():
    source = ruleset([rule()])
    with pytest.raises(CompilationError):
        validate_compilation(source, {"rules": []})
    invalid = rule(freeze=True)
    with pytest.raises(CompilationError, match="Only declines"):
        validate_compilation(source, {"rules": [{k: v for k, v in invalid.items() if k not in {"priority", "enabled"}}]})
