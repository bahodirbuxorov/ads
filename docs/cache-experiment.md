# Cache experiment: the free-room search

PostgreSQL is the source of truth. Redis keeps copies of search answers for 30 seconds.

## Measurements

1,000 searches for 12–14 Nov, one after another, with the measurement tool (`python tools/measure.py`).
Measured on this machine (Windows 11, Python 3.14.3, app and tool on the same laptop,
PostgreSQL 18 and Redis 8.12 in Docker Desktop); times on another laptop will differ.

| Run | Searches | Database queries | Cache hits | Average | p95 |
|---|---|---|---|---|---|
| No cache | 1,000 | 2,000 | 0 | 4.4 ms | 5.6 ms |
| Cache-aside, TTL 30 s | 1,000 | 2 | 999 | 2.0 ms | 2.6 ms |

Totals: 4.4 s without the cache, 2.0 s with it (cache misses: 0 and 1). A second run without
the cache gave 4.1 ms average and 5.7 ms p95; the table shows the first run.

S1 asks for p95 ≤ 1 second: both runs meet it here, with two rooms and one user; the cache
halves the average and the p95. The cache removes 1,998 of 2,000 database queries; with
40 rooms it would remove 39,960 of 40,000.

This answers both "To measure later" lines of docs/capacity.md: p95 of 1,000 searches is
5.6 ms without and 2.6 ms with the cache (target ≤ 1 s), and a search costs 2 database
queries (one per room) without the cache and 0 on a hit.

## Stale result (Step 5, before invalidation)

From an empty database and cache (`docker compose down -v`, `docker compose up -d`), the four
requests sent within one second:

1. Empty cache. Search 12–14 Nov: 200, R7 and R8 (a miss: the answer is cached for 30 s).
2. Maya books R7 for 12–14 Nov: 201 R101.
3. Search again within 30 s: 200, R7 and R8. STALE: R7 is booked.
4. Omar asks for R7 for 13–15 Nov: 409 Unavailable. Booking reads PostgreSQL,
   not the cache, so the booking rule still holds.

## After invalidation (Step 6)

A successful booking (201) or cancel (204) now sends INCR availability:version after the unit of
work. The same four requests, again from an empty database and cache:

1. Search 12–14 Nov: 200, R7 and R8 (miss, stored under availability:v0:2026-11-12:2026-11-14).
2. Maya books R7: 201 R101; the version becomes 1.
3. Search again: 200, R8 only. Fresh: the key availability:v1:2026-11-12:2026-11-14 missed and
   PostgreSQL was asked.
4. Omar asks for R7: 409 Unavailable.

GET /stats afterwards: {"searches":2,"databaseQueries":8,"cacheHits":0,"cacheMisses":2}
(2 + 2 for the two searches, 3 for Maya's booking, 1 for Omar's check that found an overlap).
Removing the invalidate line from POST makes the test
`test_a_booking_and_a_cancel_make_the_next_search_fresh` fail at its second search (R7 is back).

## Hot key and the next bottleneck (Step 7)

`python tools/measure.py 2026-12-31 2027-01-02` on this machine: 1,000 searches, 2 database
queries, 999 hits, 1 miss; average 2.0 ms, p95 2.7 ms, total 2.0 s.

- New Year: everyone searches 31 Dec–2 Jan, so one key answers almost every search:
  availability:v{version}:2026-12-31:2027-01-02. Even with several Redis servers that one key
  lives on one of them.
- Every booking raises the version, so in a busy sale each booking throws that copy away and
  the next search asks PostgreSQL again. Seen here: after Maya booked R7 for 31 Dec–2 Jan
  (201 R102) and one more search (R8 only), KEYS listed availability:v2:2026-12-31:2027-01-02
  next to the old availability:v1:… copy, which Redis deletes when its 30 seconds are over.
- Searches now cost Redis, not PostgreSQL. What is left for PostgreSQL is POST /reservations:
  3 questions per booking (HasOverlap, Count, Save), and they must be exact. Two bookings for
  R7 at the same moment can still both pass the check (`python main.py --race` still
  double-books). That is the next bottleneck: P09.
- Fixes for later, if the hot key itself becomes the limit: a short copy inside each app
  instance, or several copies of the key.
