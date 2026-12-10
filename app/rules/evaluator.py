import unicodedata

from app.features import Facts
from app.rules.policy import combine

OPERATORS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}


def equal(left, right):
    return type(left) is type(right) and left == right


def compare(fact, op, value):
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op in {"eq", "neq"}:
        if type(fact) is not type(value):
            return False
        return equal(fact, value) if op == "eq" else not equal(fact, value)
    if op in {"gt", "gte", "lt", "lte"}:
        if type(fact) is not int or type(value) is not int:
            return False
        return {"gt": lambda: fact > value, "gte": lambda: fact >= value,
                "lt": lambda: fact < value, "lte": lambda: fact <= value}[op]()
    if op in {"in", "not_in"}:
        if type(value) is not list or type(fact) not in (str, int, bool):
            return False
        found = any(equal(fact, candidate) for candidate in value)
        return found if op == "in" else not found
    if op == "contains_any":
        if type(fact) is not str or type(value) is not list or any(type(v) is not str for v in value):
            return False
        normalize = lambda text: unicodedata.normalize("NFC", text).lower()
        return any(normalize(part) in normalize(fact) for part in value)
    return False


def condition(node, facts):
    if "all" in node:
        return all(condition(child, facts) for child in node["all"])
    if "any" in node:
        return any(condition(child, facts) for child in node["any"])
    if "not" in node:
        return not condition(node["not"], facts)
    return compare(facts.read(node["fact"]), node["op"], node.get("value"))


def references(node):
    if "fact" in node:
        return {node["fact"]}
    if "not" in node:
        return references(node["not"])
    result = set()
    for child in node.get("all", node.get("any", [])):
        result.update(references(child))
    return result


def evaluate(state, event):
    facts = Facts(state, event)
    rules = sorted((r for r in state.rules.get("rules", []) if r["enabled"]),
                   key=lambda r: (r["priority"], r["id"]))
    # Echo all referenced non-event facts, independent of short-circuit/stop.
    names = set().union(*(references(rule["when"]) for rule in rules)) if rules else set()
    echoed = {name: facts.read(name) for name in sorted(names) if not name.startswith("event.")}
    matches = []
    for rule in rules:
        if condition(rule["when"], facts):
            matches.append(rule)
            if rule["stop"]:
                break
    decision, reasons = combine(matches, state.rules["default"])
    return decision, reasons, matches, echoed
