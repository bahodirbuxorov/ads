# ADR-002: Cache the free-room search in Redis

Status: Accepted, 12 December 2026

## Context
Every search asks PostgreSQL once per room. Measured on this machine (docs/cache-experiment.md),
1,000 searches for 12–14 Nov cost 2,000 database queries with two rooms; at the estimated
peak with 40 rooms that is 133 queries a second (docs/capacity.md). A search answer changes
only when someone books or cancels. The booking rule (S2: one room, one night, at most one
guest) must never depend on an old copy.

## Decision
Cache-aside in Redis for GET /rooms/availability only. The key is
availability:v{version}:{checkIn}:{checkOut}, the value is the free room numbers in text
order (such as "R7,R8"), the TTL is 30 seconds. A successful booking (201) or cancel (204)
raises availability:version after the unit of work has saved the change. POST and DELETE
never read the cache: PostgreSQL is the source of truth.

## Alternatives considered
- No cache: always fresh and simplest, but every search costs one query per room.
- TTL only: simple, but a search can show a booked room for up to 30 seconds
  (seen in docs/cache-experiment.md, "Stale result").
- Invalidation only: fresh after every change, but one missed invalidation keeps
  a wrong copy until Redis restarts.

## Consequences
+ 1,000 searches for the same stay cost 2 database queries instead of 2,000
  (999 hits, 1 miss); measured on this machine the p95 fell from 5.6 ms to 2.6 ms
  and the average from 4.4 ms to 2.0 ms (docs/cache-experiment.md).
+ If an invalidation is ever missed, the copy is wrong for at most 30 seconds.
- Every booking or cancel makes every cached search unreachable: in a busy sale
  (the New Year hot key) the hit rate falls.
- Redis is one more program to run. The app starts only when Redis answers PING. While
  Redis is down, searches get no answer, and a booking or cancel is saved in PostgreSQL
  but answers with an error, because the version cannot be raised. There is no fallback
  to PostgreSQL yet.
- Two misses at the same moment both ask PostgreSQL.

## Revisit when
Bookings, not searches, limit the app (P09), or the hit rate measured under
load (P23) is much lower than in docs/cache-experiment.md.
