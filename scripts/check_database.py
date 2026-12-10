"""Check the configured database without displaying credentials or changing data."""
import asyncio
import os
import sys

import asyncpg
from dotenv import load_dotenv


async def check():
    load_dotenv()
    url = os.getenv("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not configured.")
        return 1
    connection = None
    try:
        connection = await asyncpg.connect(url, timeout=20)
        assert await connection.fetchval("SELECT 1") == 1
        print("Neon connection verified: SELECT 1 succeeded.")
        return 0
    except Exception as exc:
        # Connection exceptions can contain credentials; report only the class.
        print(f"Database check failed: {type(exc).__name__}")
        return 1
    finally:
        if connection:
            await connection.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(check()))
