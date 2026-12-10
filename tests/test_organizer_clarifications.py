"""Regression cases for the organizer's decision, reason, and retry clarifications."""
import asyncio
import copy
import itertools
import json
from datetime import datetime, timedelta

import pytest

from app.errors import ContestError
from app.rules.evaluator import evaluate
from app.sessions import SessionManager
from app.state import SessionState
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


def later_delivery(original, seconds=600):
    duplicate = copy.deepcopy(original)
    duplicate["received_at"] = (datetime.fromisoformat(original["received_at"]) + timedelta(seconds=seconds)).isoformat()
    return duplicate


@pytest.mark.parametrize("order", list(itertools.permutations(["APPROVE", "HOLD", "DECLINE"])))
async def test_strictest_wins_in_every_evaluation_order(manager, order):
    reasons = {"APPROVE": "NONE", "HOLD": "MULE_ACTIVITY", "DECLINE": "ACCOUNT_TAKEOVER"}
    rules = [rule("R-" + decision, decision=decision, reason=reasons[decision], priority=index)
             for index, decision in enumerate(order)]
    await manager.decide(start(rules=rules))
    result = (await manager.decide(event(2)))[1]
    assert result["decision"] == "DECLINE"
    assert result["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert result["matched_rules"] == ["R-" + decision for decision in order]
    assert result["balance_after"] == 1000


async def test_only_winning_reasons_are_unique_and_ordered(manager):
    await manager.decide(start(rules=[
        rule("R-A", decision="APPROVE", reason="NONE", priority=1),
        rule("R-H", decision="HOLD", reason="SOCIAL_ENGINEERING_SCAM", priority=2),
        rule("R-D2", decision="DECLINE", reason="MULE_ACTIVITY", priority=3),
        rule("R-D1", decision="DECLINE", reason="CARD_TESTING", priority=3),
        rule("R-D3", decision="DECLINE", reason="CARD_TESTING", priority=4)]))
    result = (await manager.decide(event(2)))[1]
    assert result["reason_codes"] == ["CARD_TESTING", "MULE_ACTIVITY"]
    assert result["matched_rules"] == ["R-A", "R-H", "R-D1", "R-D2", "R-D3"]


async def test_hold_wins_over_approve_and_none_is_a_valid_winning_reason(manager):
    await manager.decide(start(rules=[rule("R-A", decision="APPROVE", reason="CARD_TESTING", priority=1),
                                    rule("R-H", decision="HOLD", reason="NONE", priority=2)]))
    result = (await manager.decide(event(2)))[1]
    assert result["decision"] == "HOLD" and result["reason_codes"] == ["NONE"]
    assert result["matched_rules"] == ["R-A", "R-H"]


@pytest.mark.parametrize("decision", ["APPROVE", "HOLD", "DECLINE"])
@pytest.mark.parametrize("reasons", [
    ["NONE", "CARD_TESTING", "MULE_ACTIVITY", "NONE", "CARD_TESTING"],
    ["CARD_TESTING", "MULE_ACTIVITY", "NONE"],
])
async def test_none_is_suppressed_only_when_other_winning_reasons_exist(manager, decision, reasons):
    rules = [rule(f"R-{index}", decision=decision, reason=reason, priority=index)
             for index, reason in enumerate(reasons)]
    await manager.decide(start(rules=rules))
    result = (await manager.decide(event(2)))[1]
    assert result["decision"] == decision
    assert result["reason_codes"] == ["CARD_TESTING", "MULE_ACTIVITY"]
    assert result["matched_rules"] == [r["id"] for r in rules]


@pytest.mark.parametrize("decision", ["APPROVE", "HOLD", "DECLINE"])
async def test_only_none_winning_reasons_remain_a_single_none(manager, decision):
    await manager.decide(start(rules=[rule("R-1", decision=decision, reason="NONE"),
                                    rule("R-2", decision=decision, reason="NONE")]))
    result = (await manager.decide(event(2)))[1]
    assert result["reason_codes"] == ["NONE"]


async def test_stop_rule_prevents_later_stricter_rule_but_keeps_prior_winner(manager):
    await manager.decide(start(rules=[
        rule("R-A", decision="APPROVE", reason="NONE", priority=1),
        rule("R-H", decision="HOLD", reason="MULE_ACTIVITY", stop=True, priority=2),
        rule("R-D", when=leaf("f.out_count_10m", "gte", 0), decision="DECLINE", reason="CARD_TESTING", priority=3)]))
    result = (await manager.decide(event(2)))[1]
    assert result["decision"] == "HOLD" and result["reason_codes"] == ["MULE_ACTIVITY"]
    assert result["matched_rules"] == ["R-A", "R-H"]
    assert result["facts"] == {"f.out_count_10m": 0}


async def test_later_weaker_stop_cannot_erase_earlier_decline_or_freeze(manager):
    await manager.decide(start(rules=[
        rule("R-D", decision="DECLINE", reason="CARD_TESTING", freeze=True, priority=1),
        rule("R-A", decision="APPROVE", reason="NONE", stop=True, priority=2),
        rule("R-H", decision="HOLD", reason="MULE_ACTIVITY", priority=3)]))
    result = (await manager.decide(event(2)))[1]
    assert result["decision"] == "DECLINE" and result["reason_codes"] == ["CARD_TESTING"]
    assert result["matched_rules"] == ["R-D", "R-A"]
    assert result["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]


async def test_disabled_or_nonmatching_declines_never_win(manager):
    await manager.decide(start(rules=[
        rule("R-disabled", decision="DECLINE", reason="CARD_TESTING", enabled=False),
        rule("R-no-match", when=leaf("event.amount", "gt", 100), decision="DECLINE", reason="CARD_TESTING"),
        rule("R-A", decision="APPROVE", reason="NONE")]))
    result = (await manager.decide(event(2)))[1]
    assert result["decision"] == "APPROVE" and result["reason_codes"] == ["NONE"]
    assert result["matched_rules"] == ["R-A"]


def test_default_is_used_only_when_no_rule_matches():
    config = start()["config"]
    state = SessionState("S-1", config, {"A-1": 1000}, rules={
        "default": {"decision": "DECLINE", "reason": "CARD_TESTING"},
        "rules": [rule(decision="APPROVE", reason="NONE")]})
    assert evaluate(state, event(2))[:2] == ("APPROVE", ["NONE"])
    state.rules["rules"][0]["when"] = {"any": []}
    assert evaluate(state, event(2))[:2] == ("DECLINE", ["CARD_TESTING"])


async def test_capacity_override_replaces_reasons_but_preserves_all_matched_rules(manager):
    await manager.decide(start(capacity=0, rules=[
        rule("R-A", decision="APPROVE", reason="NONE", priority=1),
        rule("R-H", decision="HOLD", reason="MULE_ACTIVITY", priority=2)]))
    result = (await manager.decide(event(2)))[1]
    assert result["decision"] == "APPROVE" and result["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert result["matched_rules"] == ["R-A", "R-H"] and result["balance_after"] == 900


async def test_duplicate_new_received_time_replays_original_after_rule_change_and_end(manager):
    await manager.decide(start())
    original = event(2)
    first = await manager.decide(original)
    await manager.decide(event(3, "RULES_UPDATE", rules=ruleset([rule(decision="DECLINE", freeze=True)])))
    await manager.decide(event(4))
    await manager.decide(event(5, "SALARY_CREDIT", amount=500))
    await manager.decide(event(6, "SESSION_END"))
    assert await manager.decide(later_delivery(original)) == first
    state = manager.actors["S-1"].state
    assert state.accounts["A-1"] == 1400 and len(state.history) == 6
    assert state.responses["2"]["event"]["received_at"] == original["received_at"]


async def test_many_inflight_duplicates_with_distinct_received_times_apply_once(manager):
    await manager.decide(start(gap=1000))
    original = event(3)
    calls = [asyncio.create_task(manager.decide(later_delivery(original, seconds=i))) for i in range(30)]
    await asyncio.sleep(0.01)
    await manager.decide(event(2))
    results = await asyncio.gather(*calls)
    assert all(result == results[0] for result in results)
    state = manager.actors["S-1"].state
    assert state.accounts["A-1"] == 800 and len(state.history) == 3


async def test_start_retries_during_compilation_share_one_compile_and_never_reset_balance(manager):
    entered, release = asyncio.Event(), asyncio.Event()
    class GateCompiler(DirectCompiler):
        calls = 0
        async def compile(self, source):
            self.calls += 1
            entered.set()
            await release.wait()
            return await super().compile(source)
    compiler = GateCompiler()
    manager.compiler = compiler
    beginning = start()
    original = asyncio.create_task(manager.decide(beginning))
    await asyncio.wait_for(entered.wait(), 1)
    retries = [asyncio.create_task(manager.decide(later_delivery(beginning, seconds=i))) for i in range(1, 6)]
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(original, *retries)
    assert compiler.calls == 1 and all(result == results[0] for result in results)
    await manager.decide(event(2))
    assert await manager.decide(later_delivery(beginning)) == results[0]
    assert manager.actors["S-1"].state.accounts["A-1"] == 900
    assert len(manager.actors["S-1"].state.history) == 2


async def test_verdict_retry_changes_neither_refund_nor_history(manager):
    await manager.decide(start(rules=[rule()]))
    await manager.decide(event(2))
    verdict = event(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD")
    original = await manager.decide(verdict)
    assert await manager.decide(later_delivery(verdict)) == original
    result = (await manager.decide(event(4, "SALARY_CREDIT", amount=1)))[1]
    assert result["balance_after"] == 1001
    assert len(manager.actors["S-1"].state.history) == 4


async def test_duplicate_hold_after_verdict_does_not_reserve_again_or_change_history(manager):
    await manager.decide(start(rules=[rule(when=leaf("f.out_count_10m", "gte", 1))]))
    approved = event(2)
    original_approve = await manager.decide(approved)
    for seconds in (10, 20, 30):
        assert await manager.decide(later_delivery(approved, seconds)) == original_approve
    held = event(3)
    original_hold = await manager.decide(held)
    assert original_hold[1]["facts"] == {"f.out_count_10m": 1}
    await manager.decide(event(4, "ANALYST_VERDICT", ref_seq=3, verdict="FRAUD"))
    assert await manager.decide(later_delivery(held)) == original_hold
    result = (await manager.decide(event(5, "SALARY_CREDIT", amount=100)))[1]
    assert result["balance_after"] == 1000
    state = manager.actors["S-1"].state
    assert len(state.history) == 5 and sum(state.capacity.values()) == 1


@pytest.mark.parametrize("change", [
    {"amount": 101}, {"ts": "2026-12-10T22:00:01+06:00"},
    {"memo": "changed"}, {"extra": True},
])
async def test_received_at_exception_does_not_hide_other_payload_changes(manager, change):
    await manager.decide(start())
    original = event(2)
    await manager.decide(original)
    changed = later_delivery(original)
    changed.update(change)
    with pytest.raises(ContestError, match="PAYLOAD_MISMATCH") as error:
        await manager.decide(changed)
    assert error.value.status == 409


async def test_only_top_level_received_at_is_ignored_and_json_types_remain_strict(manager):
    await manager.decide(start())
    original = event(2, metadata={"received_at": "original", "flag": 1})
    first = await manager.decide(original)
    assert await manager.decide(later_delivery(original)) == first
    for metadata in ({"received_at": "changed", "flag": 1}, {"received_at": "original", "flag": True}):
        with pytest.raises(ContestError, match="PAYLOAD_MISMATCH"):
            await manager.decide(later_delivery(event(2, metadata=metadata)))


@pytest.mark.parametrize("received", [None, True, "not-a-timestamp", "2026-12-10T21:00:00+06:00"])
async def test_duplicate_still_requires_valid_received_at(manager, received):
    await manager.decide(start())
    original = event(2)
    first = await manager.decide(original)
    invalid = {**original, "received_at": received}
    with pytest.raises(ContestError) as error:
        await manager.decide(invalid)
    assert error.value.status == 400
    assert await manager.decide(later_delivery(original)) == first


async def test_skipped_seq_is_stale_even_when_received_at_changes(manager):
    await manager.decide(start(gap=5))
    await manager.decide(event(3))
    with pytest.raises(ContestError, match="STALE_SEQ"):
        await manager.decide(later_delivery(event(2)))


@pytest.mark.parametrize("legacy", [False, True])
async def test_restart_and_legacy_fingerprints_accept_new_arrival_time(manager, legacy):
    await manager.decide(start())
    original = event(2)
    first = await manager.decide(original)
    if legacy:
        snapshot = copy.deepcopy(manager.actors["S-1"].state.dump())
        revision = snapshot["revision"]
        snapshot["revision"] += 1
        for record in snapshot["responses"].values():
            record["fingerprint"] = json.dumps(record["event"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        await manager.storage.save(snapshot, revision)
    await manager.close()
    restored = SessionManager(manager.storage, DirectCompiler())
    try:
        assert await restored.decide(later_delivery(original)) == first
        assert (await restored.decide(event(3)))[1]["balance_after"] == 800
        assert len(restored.actors["S-1"].state.history) == 3
    finally:
        await restored.close()


@pytest.mark.parametrize("kind", ["SESSION_START", "RULES_UPDATE"])
async def test_compilation_failure_duplicate_replays_422_without_recompiling(manager, kind):
    class CountingCompiler(DirectCompiler):
        calls = 0
        async def compile(self, source):
            self.calls += 1
            return await super().compile(source)
    compiler = CountingCompiler()
    manager.compiler = compiler
    if kind == "SESSION_START":
        original = start()
        original["config"]["rules"]["version"] = "FAIL"
    else:
        await manager.decide(start())
        original = event(2, "RULES_UPDATE", rules=ruleset(version="FAIL"))
    first = await manager.decide(original)
    calls = compiler.calls
    assert first == (422, {"error": "COMPILATION_FAILED"})
    assert await manager.decide(later_delivery(original)) == first
    assert compiler.calls == calls
