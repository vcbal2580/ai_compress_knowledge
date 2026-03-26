"""
AI Warehouse MVP Demo
=====================
Run the server first:
    cd f:/AI/ai_warehouse
    pip install -e .
    cp .env.example .env   # then fill in OPENAI_API_KEY
    uvicorn src.ai_warehouse.api.server:app --reload

Then run this script:
    python scripts/demo.py
"""

import asyncio
import json
import sys

import httpx

BASE_URL = "http://localhost:8000"
ADMIN_SECRET = "changeme-admin-secret"  # must match .env ADMIN_SECRET


async def main() -> None:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        # ── Health check ──────────────────────────────────────────────────────
        print("Checking server health...")
        r = await client.get("/health")
        r.raise_for_status()
        print(f"  ✓ Server up: {r.json()}\n")

        # ── Create tenant ─────────────────────────────────────────────────────
        print("Creating demo tenant...")
        r = await client.post(
            "/admin/tenants",
            json={"name": "Demo Corp", "email": "demo@example.com", "plan": "free"},
            headers={"x-admin-secret": ADMIN_SECRET},
        )
        if r.status_code == 400 and "already exists" in r.text.lower():
            print("  ⚠ Tenant already exists; re-run with a fresh DB.\n")
            sys.exit(1)
        r.raise_for_status()
        tenant = r.json()
        api_key: str = tenant["api_key"]
        print(f'  ✓ Tenant ID : {tenant["tenant_id"]}')
        print(f"  ✓ API Key   : {api_key}\n")

        headers = {"Authorization": f"Bearer {api_key}"}
        end_user_id = "alice"
        session_id = None

        # ── Simulate a multi-turn conversation ────────────────────────────────
        turns = [
            "Hi! I'm building a Python backend using FastAPI and PostgreSQL.",
            "My team name is 'RocketLabs' and we're targeting the EU market.",
            "The main pain point is handling 10k concurrent users on a single server.",
            "We decided to use asyncio throughout and avoid any blocking I/O.",
            "What connection pool size would you recommend for asyncpg?",
            "Thanks. By the way, what framework did I say we're using?",   # memory test
        ]

        print(f"Starting conversation for end_user_id='{end_user_id}'...")
        for i, msg in enumerate(turns, 1):
            print(f"\n  [Turn {i}] User: {msg[:70]}{'...' if len(msg) > 70 else ''}")
            r = await client.post(
                "/v1/chat",
                json={
                    "end_user_id": end_user_id,
                    "session_id": session_id,
                    "message": msg,
                    "options": {"include_debug": True},
                },
                headers=headers,
            )
            r.raise_for_status()
            data = r.json()
            session_id = data["session_id"]
            print(f"  [Turn {i}] AI  : {data['reply'][:120]}{'...' if len(data['reply']) > 120 else ''}")
            print(
                f"           tokens={data['usage']['prompt_tokens']}+{data['usage']['completion_tokens']}"
                f"  retrieved={data['usage']['retrieved_chunks_count']}"
            )
            if data.get("debug", {}).get("retrieved_chunks"):
                for chunk in data["debug"]["retrieved_chunks"]:
                    print(f"           ↳ retrieved chunk dist={chunk['distance']:.4f}: {chunk['document_preview'][:80]}...")

        # ── Check compressed memory ───────────────────────────────────────────
        print(f"\nChecking session memory (session={session_id[:8]}...)...")
        r = await client.get(
            f"/v1/users/{end_user_id}/sessions/{session_id}/memory",
            headers=headers,
        )
        r.raise_for_status()
        mem = r.json()
        print(f"  total_turns       : {mem['total_turns']}")
        print(f"  compressed_chunks : {mem['compressed_chunks']}")
        if mem["compression_ratio"]:
            print(f"  compression_ratio : {mem['compression_ratio']}×")
        for chunk in mem["chunks"]:
            print(f"\n  Chunk {chunk['chunk_id'][:8]}:")
            print(f"    Summary  : {chunk['summary']}")
            print(f"    KeyFacts : {json.dumps(chunk['key_facts'], ensure_ascii=False)}")
            print(f"    Tokens   : {chunk['raw_tokens']} → {chunk['compressed_tokens']}")

        # ── List user sessions ────────────────────────────────────────────────
        print(f"\nListing sessions for '{end_user_id}'...")
        r = await client.get(f"/v1/users/{end_user_id}/sessions", headers=headers)
        r.raise_for_status()
        sessions = r.json()
        print(f"  Found {len(sessions)} session(s).")

        print("\n✅  Demo complete!")


if __name__ == "__main__":
    asyncio.run(main())
