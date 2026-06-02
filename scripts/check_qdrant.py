import asyncio, sys
sys.path.insert(0, ".")
from qdrant_client import AsyncQdrantClient

async def main():
    client = AsyncQdrantClient(url="http://localhost:6333", timeout=30)
    results = await client.scroll(
        collection_name="kosovo_laws",
        limit=500,
        with_payload=["legal_domain", "amendment_status", "law_name"],
        with_vectors=False,
    )
    points = results[0]

    domains = {}
    statuses = {}
    for p in points:
        d = str(p.payload.get("legal_domain", "?"))
        s = str(p.payload.get("amendment_status", "?"))
        domains[d] = domains.get(d, 0) + 1
        statuses[s] = statuses.get(s, 0) + 1

    print("LEGAL DOMAINS (sample 500):")
    for k, v in sorted(domains.items(), key=lambda x: -x[1]):
        print(f"  {k}: {v}")

    print("\nAMENDMENT STATUS (sample 500):")
    for k, v in sorted(statuses.items(), key=lambda x: -x[1]):
        print(f"  {k}: {v}")

    labor = [p for p in points if "pun" in str(p.payload.get("law_name", "")).lower()]
    print(f"\nLabor-related chunks in sample: {len(labor)}")
    for p in labor[:5]:
        ln = str(p.payload.get("law_name", "?"))[:70]
        dm = p.payload.get("legal_domain")
        st = p.payload.get("amendment_status")
        print(f"  {ln} | domain={dm} | status={st}")

asyncio.run(main())
