"""Two synthetic banking demos through the app's real HTTP API.

The server uses GEMINI_API_KEY from .env; this client never needs the key.
"""
import argparse
import json
import sys
import uuid

import httpx


CUSTOMER = {"id": "C-DEMO", "segment": "SALARIED", "age_band": "26-35",
            "account_age_days": 1000, "last_active_days": 1,
            "avg_monthly_out": 30000, "home_geo": "Rajshahi"}


def envelope(session, seq, kind, clock, **fields):
    stamp = f"2026-12-10T{clock}+06:00"
    return {"session_id": session, "seq": seq, "type": kind,
            "ts": stamp, "received_at": stamp, **fields}


def start(session, balance, text):
    return envelope(session, 1, "SESSION_START", "22:00:00", config={
        "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-DEMO", "customer_id": "C-DEMO", "balance": balance}],
        "rules": {"version": "DEMO-1", "default": {"decision": "APPROVE", "reason": "NONE"},
                  "rules": [{"id": "R-DEMO", "priority": 10, "enabled": True, "text": text}]}})


def transfer(session, seq, clock, amount):
    return envelope(session, seq, "TRANSFER", clock, customer=CUSTOMER, account_id="A-DEMO",
                    amount=amount, rail="NPSB", device_id="D-DEMO", geo="Dhaka",
                    counterparty={"account_id": "X-DEMO", "bank": "Demo Bank", "name": "Demo Payee", "first_seen": None})


def example(number):
    session = f"demo-{number}-{uuid.uuid4().hex}"
    if number == 1:
        title = "Decline an account takeover and freeze the account"
        text = ("If all of these conditions are met: the customer's latest SIM swap was 60 minutes ago or less, "
                "it's a transfer to a payee this customer has never paid before, and the amount is at least 50000 Taka, "
                "then decline it as an account takeover, freeze the account, and don't check any further rules.")
        events = [start(session, 100000, text),
                  envelope(session, 2, "SIM_SWAP", "22:05:00", customer=CUSTOMER),
                  transfer(session, 3, "22:15:00", 60000),
                  transfer(session, 4, "22:16:00", 1000),
                  envelope(session, 5, "SESSION_END", "22:17:00")]
        expected = [{"decision": "ACK"}, {"decision": "ACK"},
                    {"decision": "DECLINE", "balance_after": 100000,
                     "reason_codes": ["ACCOUNT_TAKEOVER"], "actions": [{"type": "FREEZE", "account_id": "A-DEMO"}]},
                    {"decision": "DECLINE", "balance_after": 100000, "reason_codes": ["ACCOUNT_FROZEN"]},
                    {"decision": "ACK"}]
    else:
        title = "Hold a suspicious payment and release its funds after a FRAUD verdict"
        text = ("If both the customer has failed to log in 2 or more times in the 45 minutes before this event "
                "and the amount is at least 10000 Taka, then hold it for the analysts as an account takeover, "
                "and keep checking the rest.")
        events = [start(session, 50000, text),
                  envelope(session, 2, "LOGIN", "22:01:00", customer=CUSTOMER, device_id="D-DEMO", geo="Dhaka", success=False),
                  envelope(session, 3, "LOGIN", "22:02:00", customer=CUSTOMER, device_id="D-DEMO", geo="Dhaka", success=False),
                  transfer(session, 4, "22:05:00", 15000),
                  envelope(session, 5, "ANALYST_VERDICT", "22:06:00", ref_seq=4, verdict="FRAUD"),
                  envelope(session, 6, "SALARY_CREDIT", "22:07:00", customer=CUSTOMER, account_id="A-DEMO", amount=5000, source="Demo Employer"),
                  envelope(session, 7, "SESSION_END", "22:08:00")]
        expected = [{"decision": "ACK"}, {"decision": "ACK"}, {"decision": "ACK"},
                    {"decision": "HOLD", "balance_after": 35000, "reason_codes": ["ACCOUNT_TAKEOVER"]},
                    {"decision": "ACK"}, {"decision": "APPROVE", "balance_after": 55000}, {"decision": "ACK"}]
    return title, events, expected


def run(base_url, number):
    title, events, expected = example(number)
    print(f"\nDemo {number}: {title}\n")
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=8) as client:
        client.get("/health").raise_for_status()
        for event, wanted in zip(events, expected):
            response = client.post("/decide", json=event)
            actual = response.json()
            passed = response.status_code == 200 and all(actual.get(k) == v for k, v in wanted.items())
            print(f"seq={event['seq']} {event['type']}: {'PASS' if passed else 'FAIL'}")
            print(json.dumps(actual, ensure_ascii=False, indent=2))
            if not passed:
                print("Expected fields:", json.dumps(wanted))
                if response.status_code == 422:
                    print("Rule compilation failed. Check the server log, Gemini access, and free-tier quota.")
                return 1
    print("\nDemo passed.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("example", type=int, choices=(1, 2))
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    try:
        sys.exit(run(args.url, args.example))
    except httpx.ConnectError:
        print("Cannot connect. Start uvicorn on port 8765 first.")
        sys.exit(1)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"Demo request failed: {type(exc).__name__}")
        sys.exit(1)
