import json
import copy

import httpx
import pytest

from app.errors import CompilationError
from app.rules.compiler import DEFAULT_GEMINI_MODEL, RuleCompiler, gemini_schema, schema, validate_condition
from app.storage import SQLiteStorage
from tests.helpers import leaf, rule, ruleset


def translation():
    compiled = rule(when={"all": [leaf("f.mins_since_sim_swap", "lte", 60),
                                 leaf("counterparty.is_new", "eq", True)]})
    return {"rules": [{k: v for k, v in compiled.items() if k not in {"priority", "enabled"}}]}


def completed(body):
    body = copy.deepcopy(body)
    for compiled in body.get("rules", []):
        compiled["when"] = json.dumps(compiled["when"])
    return {"status": "completed", "steps": [
        {"type": "thought", "signature": "not-json-output"},
        {"type": "model_output", "content": [{"type": "text", "text": json.dumps(body)}]}]}


def test_gemini_transport_keeps_recursive_validation_local():
    assert "$defs" not in gemini_schema()
    assert gemini_schema()["properties"]["rules"]["items"]["properties"]["when"]["type"] == "string"
    assert schema()["$defs"]["condition"]["anyOf"][3]["properties"]["not"] == {"$ref": "#/$defs/condition"}
    with pytest.raises(CompilationError):
        validate_condition({"not": None})


@pytest.fixture
async def storage():
    storage = SQLiteStorage(":memory:")
    await storage.open()
    yield storage
    await storage.close()


async def test_gemini_compilation_headers_schema_and_cached_metadata(storage, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    calls = []
    def handle(request):
        calls.append(request)
        assert request.url == "https://generativelanguage.googleapis.com/v1beta/interactions"
        assert request.headers["x-goog-api-key"] == "test-gemini-key"
        assert "test-gemini-key" not in str(request.url)
        assert request.headers["Api-Revision"] == "2026-05-20"
        payload = json.loads(request.content)
        assert payload["model"] == DEFAULT_GEMINI_MODEL
        assert payload["store"] is False
        assert payload["response_format"]["mime_type"] == "application/json"
        assert payload["response_format"]["schema"]["properties"]["rules"]["items"]["properties"]["when"]["type"] == "string"
        assert "f.failed_logins_45m" in payload["system_instruction"]
        assert payload["generation_config"]["thinking_level"] == "minimal"
        assert set(json.loads(payload["input"])) == {"rules"}
        return httpx.Response(200, json=completed(translation()))
    compiler = RuleCompiler(storage, httpx.AsyncClient(transport=httpx.MockTransport(handle)), provider="gemini")
    source = ruleset([rule()])
    result = await compiler.compile(source)
    source["version"] = "new"
    source["rules"][0]["priority"] = 99
    again = await compiler.compile(source)
    assert result["rules"][0]["when"] == translation()["rules"][0]["when"]
    assert again["version"] == "new" and again["rules"][0]["priority"] == 99
    assert len(calls) == 1
    await compiler.close()


@pytest.mark.parametrize("status,body", [
    (429, {"error": {"status": "RESOURCE_EXHAUSTED"}}),
    (403, {"error": {"status": "PERMISSION_DENIED"}}),
    (200, {"status": "incomplete", "steps": []}),
    (200, {"status": "completed", "steps": [{"type": "model_output", "content": []}]}),
    (200, completed({"rules": []})),
])
async def test_gemini_failure_is_not_cached_or_sent_to_openai(storage, monkeypatch, status, body):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_API_KEY", "unused-paid-key")
    calls = []
    def handle(request):
        calls.append(request)
        assert request.url.host == "generativelanguage.googleapis.com"
        return httpx.Response(status, json=body)
    compiler = RuleCompiler(storage, httpx.AsyncClient(transport=httpx.MockTransport(handle)), provider="gemini")
    with pytest.raises(CompilationError):
        await compiler.compile(ruleset([rule()]))
    assert len(calls) == 1
    assert storage.db.execute("SELECT count(*) FROM compilations").fetchone()[0] == 0
    await compiler.close()


async def test_gemini_cache_is_separate_for_each_model(storage, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    calls = []
    def handle(request):
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(200, json=completed(translation()))
    for model in ("gemini-model-one", "gemini-model-two"):
        monkeypatch.setenv("GEMINI_MODEL", model)
        compiler = RuleCompiler(storage, httpx.AsyncClient(transport=httpx.MockTransport(handle)), provider="gemini")
        await compiler.compile(ruleset([rule()]))
        await compiler.close()
    assert calls == ["gemini-model-one", "gemini-model-two"]


async def test_missing_gemini_key_gives_clear_failure(storage, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    compiler = RuleCompiler(storage, provider="gemini")
    with pytest.raises(CompilationError, match="GEMINI_API_KEY is not configured"):
        await compiler.compile(ruleset([rule()]))
    await compiler.close()


async def test_gemini_invalid_condition_json_is_rejected_without_cache(storage, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    response = completed(translation())
    payload = json.loads(response["steps"][1]["content"][0]["text"])
    payload["rules"][0]["when"] = "not valid JSON"
    response["steps"][1]["content"][0]["text"] = json.dumps(payload)
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response)))
    compiler = RuleCompiler(storage, client, provider="gemini")
    with pytest.raises(CompilationError):
        await compiler.compile(ruleset([rule()]))
    assert storage.db.execute("SELECT count(*) FROM compilations").fetchone()[0] == 0
    await compiler.close()


async def test_provider_auto_selection_and_explicit_override(storage, monkeypatch):
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    auto = RuleCompiler(storage)
    assert auto.provider == "gemini"
    await auto.close()
    monkeypatch.setenv("AI_PROVIDER", "openai")
    explicit = RuleCompiler(storage)
    assert explicit.provider == "openai"
    await explicit.close()
