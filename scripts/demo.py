"""Synthetic banking and organizer-clarification demos through the real API.

The server uses GEMINI_API_KEY from .env; this client never needs the key.
"""
import argparse
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.demos import example


def run(base_url, number):
    title, events, expected = example(number)
    print(f"\nDemo {number}: {title}\n")
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=8) as client:
        client.get("/health").raise_for_status()
        original_responses = {}
        for event, wanted in zip(events, expected):
            response = client.post("/decide", json=event)
            actual = response.json()
            passed = response.status_code == 200 and all(actual.get(k) == v for k, v in wanted.items())
            identity = (event["session_id"], event["seq"])
            if identity in original_responses:
                passed = passed and actual == original_responses[identity]
            else:
                original_responses[identity] = actual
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
    parser.add_argument("example", type=int, choices=(1, 2, 3, 4))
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
