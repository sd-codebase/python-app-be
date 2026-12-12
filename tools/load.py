"""Local load check, old backend against new: python - < tools/load.py  (inside the api container).

Each virtual student repeats the reads an app makes. Then every app generates tests at the same time
(4 per app, the per-minute limit), which is the heaviest thing the server does.
"""
import asyncio
import statistics
import time

import httpx

APPS = {"jeemains": 9001, "neet": 9002, "jeeadvanced": 9003, "mpscgs": 9004, "mhtcetpcm": 9005,
        "mhtcetpcb": 9006, "policebharti": 9007}
PHONE = "9999999999"


def client(side, app):
    base = "http://127.0.0.1:8000" if side == "new" else f"http://oldapi:{APPS[app]}"
    return httpx.AsyncClient(base_url=base, headers={"X-App-Key": app}, timeout=120,
                             limits=httpx.Limits(max_connections=200))


async def sign_in(c):
    await c.post("/api/auth/send-whatsapp-otp", json={"phone": PHONE})
    r = await c.post("/api/auth/verify-whatsapp-otp", json={"phone": PHONE, "otp": "123456"})
    c.headers["Authorization"] = f"Bearer {r.json()['data']['access_token']}"


def pct(values, p):
    return sorted(values)[min(len(values) - 1, int(len(values) * p))]


async def reads(side, students, rounds=10):
    async with client(side, "jeemains") as c:
        await sign_in(c)
        course = (await c.get("/api/courses/")).json()["data"][0]["id"]
        paths = ["/api/courses/", f"/api/subjects/?course_id={course}", "/api/set-tests?skip=0&limit=50",
                 "/api/tests/attempts/history", "/api/user-tests"]
        took, bad = [], 0

        async def student():
            nonlocal bad
            for _ in range(rounds):
                for path in paths:
                    t = time.perf_counter()
                    r = await c.get(path)
                    took.append(time.perf_counter() - t)
                    bad += r.status_code != 200

        start = time.perf_counter()
        await asyncio.gather(*[student() for _ in range(students)])
        total = time.perf_counter() - start
    print(f"{side:4} reads  students={students:4} requests={len(took):5} errors={bad} "
          f"per_second={len(took) / total:6.0f} median={statistics.median(took) * 1000:6.0f}ms p95={pct(took, .95) * 1000:6.0f}ms")


async def generate(side):
    async def one_app(app):
        async with client(side, app) as c:
            await sign_in(c)
            sets = (await c.get("/api/set-tests?skip=0&limit=50")).json()["data"]
            course = (await c.get("/api/courses/")).json()["data"][0]["id"]
            full = next((s for s in sets if s.get("test_type") == "course"), None)
            if not full:
                return []

            async def one():
                t = time.perf_counter()
                r = await c.post("/api/user-tests/generate", json={"set_test_id": full["id"], "reference_id": course})
                if r.status_code != 202:
                    return (app, f"http {r.status_code}", 0)
                test_id = r.json()["data"]["id"]
                while True:
                    s = (await c.get(f"/api/user-tests/{test_id}/status")).json()["data"]["generation_status"]
                    if s in ("completed", "failed"):
                        took = time.perf_counter() - t
                        await c.delete(f"/api/user-tests/{test_id}")
                        return (app, s, took)
                    await asyncio.sleep(0.3)

            return await asyncio.gather(*[one() for _ in range(3)])

    start = time.perf_counter()
    done = [x for app in await asyncio.gather(*[one_app(a) for a in APPS]) for x in app]
    took = [t for _, s, t in done if s == "completed"]
    other = sorted({f"{a}:{s}" for a, s, _ in done if s != "completed"})
    print(f"{side:4} generate together={len(done)} completed={len(took)} median={statistics.median(took):.1f}s "
          f"slowest={max(took):.1f}s wall={time.perf_counter() - start:.1f}s other={other}")


async def main():
    for side in ("old", "new"):
        for students in (10, 100):
            await reads(side, students)
    for side in ("old", "new"):
        await generate(side)


asyncio.run(main())
