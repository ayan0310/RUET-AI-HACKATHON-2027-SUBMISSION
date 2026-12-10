import asyncio
import copy
import json
import time
from pathlib import Path

import httpx
import pytest

from app.errors import ContestError
from app.validation import validate
from app.main import create_app
from app.sessions import SessionManager
from app.storage import SQLiteStorage
from tests.helpers import DirectCompiler, event, leaf, rule, ruleset, start


@pytest.fixture
async def manager():
    store = SQLiteStorage(":memory:")
    await store.open()
    manager = SessionManager(store, DirectCompiler())
    yield manager
    await manager.close()
    await store.close()


async def test_30_concurrent_debits_cannot_overspend(manager):
    await manager.decide(start(balance=1000))
    results = await asyncio.gather(*(manager.decide(event(i)) for i in range(2, 32)))
    assert [body["decision"] for _, body in results].count("APPROVE") == 10
    assert results[-1][1]["balance_after"] == 0
    assert sum(body["reason_codes"] == ["INSUFFICIENT_FUNDS"] for _, body in results) == 20


async def test_out_of_order_and_duplicate_in_flight(manager):
    await manager.decide(start())
    high = asyncio.create_task(manager.decide(event(3)))
    duplicate = asyncio.create_task(manager.decide(event(3)))
    await asyncio.sleep(0.002)
    low = await manager.decide(event(2))
    assert low[1]["balance_after"] == 900
    assert await high == await duplicate
    assert (await high)[1]["balance_after"] == 800
    assert len(manager.actors["S-1"].state.history) == 3


async def test_gap_skips_missing_range_and_late_copy_is_stale(manager):
    await manager.decide(start(gap=15))
    result = await manager.decide(event(30))
    assert result[1]["balance_after"] == 900
    with pytest.raises(ContestError, match="STALE_SEQ") as error:
        await manager.decide(event(2))
    assert error.value.status == 409


async def test_real_gap_timeout_skips_many_slots_in_one_wait(manager):
    await manager.decide(start(gap=1500))
    before = time.monotonic()
    status, response = await manager.decide(event(30))
    elapsed = time.monotonic() - before
    assert status == 200 and response["balance_after"] == 900
    assert 1.4 <= elapsed < 3


async def test_duplicate_replays_pre_update_balance_and_rules(manager):
    await manager.decide(start())
    first = await manager.decide(event(2))
    await manager.decide(event(3, "RULES_UPDATE", rules=ruleset([rule(decision="DECLINE", freeze=True)])))
    await manager.decide(event(4))
    reordered = dict(reversed(list(event(2).items())))
    assert await manager.decide(reordered) == first
    with pytest.raises(ContestError, match="PAYLOAD_MISMATCH"):
        await manager.decide(event(2, amount=101))


async def test_pending_payload_mismatch(manager):
    await manager.decide(start(gap=30))
    waiting = asyncio.create_task(manager.decide(event(3)))
    await asyncio.sleep(0)
    with pytest.raises(ContestError, match="PAYLOAD_MISMATCH"):
        await manager.decide(event(3, amount=200))
    await manager.decide(event(2))
    await waiting


async def test_invalid_event_does_not_consume_sequence(manager):
    await manager.decide(start())
    with pytest.raises(ContestError, match="INVALID_FIELD"):
        await manager.decide(event(2, amount=True))
    with pytest.raises(ContestError, match="UNKNOWN_ACCOUNT"):
        await manager.decide(event(2, account_id="A-missing"))
    assert (await manager.decide(event(2)))[1]["balance_after"] == 900


async def test_internal_hold_legit_and_repeated_verdict(manager):
    await manager.decide(start(rules=[rule()]))
    transfer = event(2, rail="INTERNAL", counterparty={"account_id": "A-2", "bank": "Byte City", "name": "Receiver", "first_seen": None})
    response = await manager.decide(transfer)
    assert response[1]["decision"] == "HOLD"
    assert manager.actors["S-1"].state.accounts == {"A-1": 900, "A-2": 100}
    await manager.decide(event(3, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
    await manager.decide(event(4, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
    assert manager.actors["S-1"].state.accounts == {"A-1": 900, "A-2": 200}


async def test_hold_fraud_release_capacity_not_restored(manager):
    await manager.decide(start(rules=[rule()], capacity=1))
    await manager.decide(event(2))
    await manager.decide(event(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
    assert manager.actors["S-1"].state.accounts["A-1"] == 1000
    result = (await manager.decide(event(4)))[1]
    assert result["decision"] == "APPROVE"
    assert result["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert result["matched_rules"] == ["R-1"]
    assert manager.actors["S-1"].state.fraud_payees == ["X-1"]


async def test_fraud_verdict_marks_payee_even_if_approved(manager):
    await manager.decide(start())
    await manager.decide(event(2))
    await manager.decide(event(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
    await manager.decide(event(4, "RULES_UPDATE", rules=ruleset([rule(when=leaf("counterparty.confirmed_fraud", "eq", True))])))
    assert (await manager.decide(event(5)))[1]["decision"] == "HOLD"


async def test_freeze_then_credit_and_early_pipeline_skip_rules(manager):
    await manager.decide(start(rules=[rule(decision="DECLINE", freeze=True)]))
    assert (await manager.decide(event(2)))[1]["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    credited = (await manager.decide(event(3, "SALARY_CREDIT", amount=200)))[1]
    assert credited["decision"] == "APPROVE" and credited["balance_after"] == 1200
    declined = (await manager.decide(event(4)))[1]
    assert declined["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert declined["matched_rules"] == [] and "facts" not in declined


async def test_internal_approve_and_hold_hour_rollover(manager):
    await manager.decide(start(capacity=1))
    await manager.decide(event(2, rail="INTERNAL", counterparty={"account_id": "A-2", "bank": "Byte", "name": "Receiver", "first_seen": None}))
    assert manager.actors["S-1"].state.accounts == {"A-1": 900, "A-2": 200}
    await manager.decide(event(3, "RULES_UPDATE", rules=ruleset([rule()])))
    assert (await manager.decide(event(4)))[1]["decision"] == "HOLD"
    assert (await manager.decide(event(5, seconds=3600)))[1]["decision"] == "HOLD"


async def test_rule_update_sees_prior_history_and_echoes_after_stop(manager):
    await manager.decide(start())
    await manager.decide(event(2, "LOGIN", seconds=10))
    await manager.decide(event(3, "SIM_SWAP", seconds=20))
    rules = [rule("R-A", leaf("f.failed_logins_45m", "gte", 1), stop=True),
             rule("R-B", leaf("f.mins_since_sim_swap", "lte", 60), priority=2),
             rule("R-C", leaf("f.out_count_10m", "gte", 0), enabled=False)]
    await manager.decide(event(4, "RULES_UPDATE", seconds=30, rules=ruleset(rules)))
    response = (await manager.decide(event(5, seconds=80)))[1]
    assert response["facts"] == {"f.failed_logins_45m": 1, "f.mins_since_sim_swap": 1}
    assert response["matched_rules"] == ["R-A"]


async def test_compilation_failure_and_duplicate(manager):
    first = start(rules=[rule(decision="DECLINE")])
    first["config"]["rules"]["version"] = "FAIL"
    assert await manager.decide(first) == (422, {"error": "COMPILATION_FAILED"})
    assert await manager.decide(first) == (422, {"error": "COMPILATION_FAILED"})
    assert (await manager.decide(event(2)))[1]["decision"] == "APPROVE"
    await manager.decide(event(3, "RULES_UPDATE", rules=ruleset([rule(decision="DECLINE")])))
    failed = ruleset([rule(decision="APPROVE")], version="FAIL")
    assert (await manager.decide(event(4, "RULES_UPDATE", rules=failed)))[0] == 422
    assert (await manager.decide(event(5)))[1]["decision"] == "DECLINE"


async def test_isolation_with_identical_account_ids(manager):
    await asyncio.gather(manager.decide(start("one", 100)), manager.decide(start("two", 1000)))
    a, b = await asyncio.gather(manager.decide(event(2, session="one")), manager.decide(event(2, session="two")))
    assert a[1]["balance_after"] == 0 and b[1]["balance_after"] == 900


async def test_restart_recovers_responses_and_ledger(tmp_path):
    path = str(tmp_path / "state.sqlite3")
    store = SQLiteStorage(path)
    await store.open()
    first = SessionManager(store, DirectCompiler())
    await first.decide(start())
    original = await first.decide(event(2))
    await first.close()
    await store.close()
    store2 = SQLiteStorage(path)
    await store2.open()
    restored = SessionManager(store2, DirectCompiler())
    assert await restored.decide(event(2)) == original
    assert (await restored.decide(event(3)))[1]["balance_after"] == 800
    await restored.close()
    await store2.close()


async def test_storage_failure_does_not_publish_uncommitted_balance(manager):
    await manager.decide(start())
    save = manager.storage.save
    async def fail(*args):
        raise RuntimeError("Injected write failure")
    manager.storage.save = fail
    with pytest.raises(RuntimeError, match="Injected"):
        await manager.decide(event(2))
    manager.storage.save = save
    assert (await manager.decide(event(2)))[1]["balance_after"] == 900


async def test_http_contract_and_json_validation():
    app = create_app(SQLiteStorage(":memory:"), DirectCompiler())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200 and health.json() == {"status": "ok"}
            for body in ("{", "null", "[]", "NaN"):
                response = await client.post("/decide", content=body)
                assert response.status_code == 400 and response.json() == {"error": "MALFORMED_JSON"}
            response = await client.post("/decide", json=event(2))
            assert response.status_code == 400 and response.json()["error"] == "UNKNOWN_SESSION"
            assert (await client.post("/decide", json=start())).json()["decision"] == "ACK"
            for change, expected in [({"amount": None}, "MISSING_FIELD"), ({"amount": 1.5}, "INVALID_FIELD"),
                                     ({"type": "UNKNOWN"}, "UNKNOWN_TYPE"), ({"rail": "BAD"}, "INVALID_FIELD")]:
                response = await client.post("/decide", json=event(2, **change))
                assert response.status_code == 400 and response.json()["error"] == expected
            assert (await client.post("/decide", json=event(2))).status_code == 200


async def test_browser_demo_serves_unique_valid_sessions_without_credentials(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "private-browser-test-key")
    app = create_app(SQLiteStorage(":memory:"), DirectCompiler())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            page = await client.get("/")
            assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
            assert 'data-demo="1"' in page.text and 'data-demo="2"' in page.text
            assert "private-browser-test-key" not in page.text
            for number, expected_count in ((1, 5), (2, 7), (3, 4), (4, 8)):
                response = await client.get(f"/demo/examples/{number}")
                assert response.status_code == 200
                scenario = response.json()
                assert len(scenario["events"]) == len(scenario["expected"]) == expected_count
                for delivery in scenario["events"]:
                    validate(delivery)
                another = (await client.get(f"/demo/examples/{number}")).json()
                assert another["events"][0]["session_id"] != scenario["events"][0]["session_id"]
                assert "private-browser-test-key" not in response.text
            assert (await client.get("/demo/examples/5")).status_code == 404


@pytest.mark.parametrize("balance,amount,minutes,new_payee,decision,remaining,reason", [
    (100000, 50000, 60, True, "DECLINE", 100000, "ACCOUNT_TAKEOVER"),
    (100000, 49999, 60, True, "APPROVE", 50001, "NONE"),
    (100000, 50000, 61, True, "APPROVE", 50000, "NONE"),
    (49999, 50000, 60, True, "DECLINE", 49999, "INSUFFICIENT_FUNDS"),
    (100000, 50000, 60, False, "APPROVE", 50000, "NONE"),
    (100000, 50000, 0, True, "DECLINE", 100000, "ACCOUNT_TAKEOVER"),
    (100000, 50000, 300, True, "APPROVE", 50000, "NONE"),
])
async def test_manual_browser_edges_against_engine(balance, amount, minutes, new_payee, decision, remaining, reason):
    class ManualCompiler:
        async def compile(self, source):
            return {"version": source["version"], "default": source["default"], "rules": [
                rule("R-DEMO", {"all": [leaf("f.mins_since_sim_swap", "lte", 60),
                     leaf("counterparty.is_new", "eq", True), leaf("event.amount", "gte", 50000)]},
                     decision="DECLINE", freeze=True, stop=True, priority=10)]}
    app = create_app(SQLiteStorage(":memory:"), ManualCompiler())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            scenario = (await client.post("/demo/manual", json={"balance": balance, "amount": amount,
                "sim_minutes": minutes, "new_payee": new_payee})).json()
            times = [e["ts"] for e in scenario["events"]]
            assert times == sorted(set(times))
            for delivery in scenario["events"]:
                validate(delivery)
                response = await client.post("/decide", json=delivery)
                assert response.status_code == 200
                if delivery["type"] == "TRANSFER":
                    body = response.json()
                    assert body["decision"] == decision and body["balance_after"] == remaining
                    assert body["reason_codes"] == [reason]
                    if reason == "ACCOUNT_TAKEOVER":
                        assert body["actions"] == [{"type": "FREEZE", "account_id": "A-DEMO"}]
                    elif reason == "INSUFFICIENT_FUNDS":
                        assert body["matched_rules"] == [] and not body.get("facts")


@pytest.mark.parametrize("change", [{"balance": True}, {"balance": -1}, {"amount": 0},
                                    {"sim_minutes": 301}, {"sim_minutes": 1.5}, {"new_payee": "true"}])
async def test_manual_browser_rejects_invalid_inputs(change):
    app = create_app(SQLiteStorage(":memory:"), DirectCompiler())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/demo/manual", json={"balance": 100000, "amount": 50000,
                "sim_minutes": 60, "new_payee": True, **change})
            assert response.status_code == 400 and response.json() == {"error": "INVALID_DEMO_FIELD"}


async def test_official_night_zero_engine_replay():
    night = json.loads((Path(__file__).parents[1] / "fixtures" / "night_0.json").read_text(encoding="utf-8"))
    takeover = rule("R-ATO-02", {"all": [leaf("f.mins_since_sim_swap", "lte", 60),
        leaf("counterparty.is_new", "eq", True), {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
        decision="DECLINE", freeze=True, stop=True, priority=10)
    hold = rule("R-ATO-03", {"all": [leaf("f.failed_logins_45m", "gte", 2), leaf("f.mins_since_sim_swap", "lte", 60)]}, priority=20)
    class NightZeroCompiler:
        async def compile(self, source):
            # Published translation from Rule Language §1.7; no runtime fixture shortcuts.
            return {"version": source["version"], "default": source["default"],
                    "rules": [copy.deepcopy(takeover)] + ([copy.deepcopy(hold)] if source["version"] == "R-2" else [])}
    storage = SQLiteStorage(":memory:")
    await storage.open()
    manager = SessionManager(storage, NightZeroCompiler())
    by_seq = {delivery["event"]["seq"]: delivery for delivery in night["deliveries"]}
    async def check(seq):
        expected = by_seq[seq]
        status, body = await manager.decide(expected["event"])
        assert status == expected["status"]
        for key, value in expected["body"].items():
            if key != "explanation":
                assert body.get(key) == value, (seq, key, body.get(key), value)
    await check(1)
    await check(2)
    await asyncio.gather(check(4), check(3))
    for seq in (5, 6, 7):
        await check(seq)
    await manager.close()
    await storage.close()
