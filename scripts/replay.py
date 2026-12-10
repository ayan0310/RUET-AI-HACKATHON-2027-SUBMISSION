"""Replay official deliveries, preserving concurrent out-of-order waves."""
import argparse
import asyncio
import copy
import json
import sys
import uuid
from pathlib import Path

import httpx


async def replay(url, fixture):
    night = json.loads(Path(fixture).read_text(encoding="utf-8"))
    deliveries = copy.deepcopy(night["deliveries"])
    session = "replay-" + uuid.uuid4().hex
    for delivery in deliveries:
        delivery["event"]["session_id"] = session
    failures = []
    async with httpx.AsyncClient(base_url=url.rstrip("/"), timeout=90) as client:
        health = await client.get("/health")
        health.raise_for_status()
        async def send(delivery):
            response = await client.post("/decide", json=delivery["event"], timeout=8)
            expected, actual = delivery["body"], response.json()
            problems = []
            if response.status_code != delivery["status"]:
                problems.append(f"status {response.status_code} != {delivery['status']}")
            for key, value in expected.items():
                if key != "explanation" and actual.get(key) != value:
                    problems.append(f"{key}: {actual.get(key)!r} != {value!r}")
            seq = delivery["event"]["seq"]
            print(f"seq={seq} {'FAIL: ' + '; '.join(problems) if problems else 'PASS'}")
            failures.extend(problems)
        done = set()
        for delivery in deliveries:
            seq = delivery["event"]["seq"]
            if seq in done:
                continue
            if delivery["wave"] == "ooo":
                block = delivery.get("block", 0)
                wave = [d for d in deliveries if d["wave"] == "ooo" and d.get("block", 0) == block]
                config = night.get("waves", [])[block] if block < len(night.get("waves", [])) else {}
                order = config.get("order", [d["event"]["seq"] for d in wave])
                ordered = sorted(wave, key=lambda d: order.index(d["event"]["seq"]))
                tasks = []
                for d in ordered:
                    tasks.append(asyncio.create_task(send(d)))
                    await asyncio.sleep(0.025)
                    done.add(d["event"]["seq"])
                await asyncio.gather(*tasks)
            else:
                await send(delivery)
                done.add(seq)
    return bool(failures)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base_url")
    parser.add_argument("--fixture", default=str(Path(__file__).parents[1] / "fixtures" / "night_0.json"))
    args = parser.parse_args()
    sys.exit(asyncio.run(replay(args.base_url, args.fixture)))
