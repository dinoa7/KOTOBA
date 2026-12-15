"""Smoke-test a running KOTOBA server: hit every main endpoint and exit 1 on
any unexpected status. Used in CI against a real uvicorn process, and handy
after deploying the demo.

  python scripts/smoke_test.py http://127.0.0.1:8000
"""

import sys

import httpx


def main(base: str) -> int:
    c = httpx.Client(base_url=base, timeout=30)
    failures = []

    def check(name, resp, ok=(200,)):
        good = resp.status_code in ok
        if not good:
            failures.append(name)
        print(f"{'OK  ' if good else 'FAIL'} {resp.status_code} {name}")
        return resp

    check("GET / (frontend)", c.get("/"))
    card = check(
        "POST /cards",
        c.post("/cards", json={"japanese": "猫が好きです。", "english": "I like cats.", "headword": "猫"}),
    ).json()
    check("GET /cards", c.get("/cards"))
    check("GET /review/due", c.get("/review/due"))
    check("POST /review/grade", c.post("/review/grade", json={"card_id": card["id"], "quality": 5}))
    check("GET /review/recent", c.get("/review/recent"))
    check("POST /review/undo", c.post("/review/undo"))
    check("GET /search?q=cat", c.get("/search", params={"q": "cat"}))
    check("GET /search?q=neko", c.get("/search", params={"q": "neko"}))
    check("POST /breakdown", c.post("/breakdown", json={"japanese": card["japanese"]}))
    check("POST /example", c.post("/example", json={"word": "猫"}))
    # 400 on an empty collection (no known vocabulary yet), 200 once seeded.
    check("POST /drill", c.post("/drill", json={"grammar_point": "te-form", "count": 1}), ok=(200, 400))
    check("GET /confusions", c.get("/confusions"))
    check("POST /mine/preview", c.post("/mine/preview", json={"text": "雨が降っています。傘を持って行きましょう。"}))
    check("GET /analytics", c.get("/analytics"))
    check("GET /api/stats", c.get("/api/stats"))

    print(f"FAILED: {failures}" if failures else "All smoke checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"))
