from dataclasses import dataclass, field
from typing import Any


@dataclass
class SessionState:
    session_id: str
    config: dict
    accounts: dict[str, int]
    next_seq: int = 1
    rules: dict = field(default_factory=dict)
    history: list[dict] = field(default_factory=list)
    responses: dict[str, dict] = field(default_factory=dict)
    holds: dict[str, dict] = field(default_factory=dict)
    frozen: list[str] = field(default_factory=list)
    fraud_payees: list[str] = field(default_factory=list)
    capacity: dict[str, int] = field(default_factory=dict)
    ended: bool = False
    revision: int = 0

    def dump(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def load(cls, value: dict) -> "SessionState":
        return cls(**value)


def fingerprint(event: dict) -> str:
    """Canonical JSON preserves bool/number types and ignores object key order."""
    import json
    return json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
