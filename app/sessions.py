import asyncio
import copy
import logging
import time
from dataclasses import dataclass

from app.errors import CompilationError, ContestError
from app.ledger import ack, apply_event
from app.state import SessionState, fingerprint
from app.validation import validate, validate_accounts

logger = logging.getLogger("night_watch.sessions")


@dataclass
class Delivery:
    event: dict
    fingerprint: str
    future: asyncio.Future
    arrived: float


class SessionActor:
    def __init__(self, state, storage, compiler):
        self.state, self.storage, self.compiler = state, storage, compiler
        self.pending = {}
        self.wake = asyncio.Event()
        self.task = None
        self.failed = False

    async def submit(self, event):
        validate_accounts(event, self.state.accounts)
        key, payload = event["seq"], fingerprint(event)
        stored = self.state.responses.get(str(key))
        if stored:
            if stored["fingerprint"] != payload:
                raise ContestError("PAYLOAD_MISMATCH", 409)
            return stored["status"], copy.deepcopy(stored["body"])
        if key < self.state.next_seq:
            raise ContestError("STALE_SEQ", 409)
        if key in self.pending:
            delivery = self.pending[key]
            if delivery.fingerprint != payload:
                raise ContestError("PAYLOAD_MISMATCH", 409)
        else:
            delivery = Delivery(copy.deepcopy(event), payload, asyncio.get_running_loop().create_future(), time.monotonic())
            self.pending[key] = delivery
        self.wake.set()
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run(), name=f"night:{self.state.session_id}")
        return await asyncio.shield(delivery.future)

    async def run(self):
        try:
            while self.pending:
                self.wake.clear()
                next_seq = self.state.next_seq
                if next_seq not in self.pending:
                    # Wait once for this gap, then skip the entire absent range.
                    first_arrival = min(d.arrived for d in self.pending.values())
                    remaining = first_arrival + self.state.config["gap_timeout_ms"] / 1000 - time.monotonic()
                    if remaining > 0:
                        try:
                            await asyncio.wait_for(self.wake.wait(), remaining)
                            continue
                        except TimeoutError:
                            pass
                    next_seq = min(self.pending)
                    logger.info("gap_skip session=%s from=%s to=%s", self.state.session_id, self.state.next_seq, next_seq - 1)
                delivery = self.pending[next_seq]
                # Mutate a candidate. A failed commit never changes the live ledger.
                candidate = copy.deepcopy(self.state)
                event = delivery.event
                status = 200
                if event["type"] in {"SESSION_START", "RULES_UPDATE"}:
                    source = event["config"]["rules"] if event["type"] == "SESSION_START" else event["rules"]
                    try:
                        budget = min(6.5, delivery.arrived + 7.0 - time.monotonic())
                        if budget <= 0:
                            raise CompilationError("No compilation time remaining")
                        candidate.rules = await asyncio.wait_for(self.compiler.compile(source), budget)
                        body = ack()
                    except (CompilationError, TimeoutError) as exc:
                        detail = str(exc) if isinstance(exc, CompilationError) else "Compilation deadline exceeded"
                        logger.warning("compilation_failed session=%s seq=%s detail=%s", candidate.session_id, next_seq, detail)
                        status, body = 422, {"error": "COMPILATION_FAILED"}
                else:
                    body = apply_event(candidate, event)
                candidate.history.append(event)
                candidate.next_seq = next_seq + 1
                candidate.responses[str(next_seq)] = {"fingerprint": delivery.fingerprint, "event": event,
                                                      "status": status, "body": body}
                candidate.revision += 1
                await self.storage.save(candidate.dump(), self.state.revision)
                self.state = candidate
                del self.pending[next_seq]
                delivery.future.set_result((status, copy.deepcopy(body)))
        except asyncio.CancelledError:
            for delivery in self.pending.values():
                if not delivery.future.done():
                    delivery.future.cancel()
            raise
        except Exception as exc:
            self.failed = True
            logger.exception("session_failed session=%s", self.state.session_id)
            for delivery in self.pending.values():
                if not delivery.future.done():
                    delivery.future.set_exception(exc)
            self.pending.clear()


class SessionManager:
    def __init__(self, storage, compiler):
        self.storage, self.compiler = storage, compiler
        self.actors = {}
        self.lock = asyncio.Lock()

    async def decide(self, event):
        validate(event)
        session_id = event["session_id"]
        async with self.lock:
            actor = self.actors.get(session_id)
            if actor is None or actor.failed:
                snapshot = await self.storage.load(session_id)
                if snapshot:
                    state = SessionState.load(snapshot)
                elif event["type"] == "SESSION_START":
                    config = copy.deepcopy(event["config"])
                    state = SessionState(session_id, config,
                        {account["account_id"]: account["balance"] for account in config["accounts"]},
                        rules={"version": config["rules"]["version"], "default": config["rules"]["default"], "rules": []})
                else:
                    raise ContestError("UNKNOWN_SESSION")
                actor = SessionActor(state, self.storage, self.compiler)
                self.actors[session_id] = actor
        return await actor.submit(event)

    async def close(self):
        tasks = [actor.task for actor in self.actors.values() if actor.task and not actor.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
