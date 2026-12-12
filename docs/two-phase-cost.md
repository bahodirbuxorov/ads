# What two-phase commit costs

Measured with the Step 4 tool (`python tools/commit_cost.py`, removed in P12c with the coordinator - ADR-008) on 2026-12-12: the same job - one row in each database - 200 times each way, after 20 to warm up, the hotel database and the payments database both in Docker Desktop on one Windows 11 laptop (PostgreSQL 18, Python 3.14 with psycopg).

| Run | One after the other (median) | Two-phase commit (median) | Two-phase adds |
|-----|------------------------------|---------------------------|----------------|
| 1   | 5.1 ms (95th 6.1 ms)         | 10.8 ms (95th 12.8 ms)    | 5.7 ms         |
| 2   | 5.2 ms (95th 6.8 ms)         | 10.9 ms (95th 14.5 ms)    | 5.7 ms         |
| 3   | 5.1 ms (95th 6.0 ms)         | 10.7 ms (95th 12.6 ms)    | 5.6 ms         |

Why about twice as long here (the course laptop measured about two and a half): one after the other writes to disk twice (two commits). Two-phase commit writes five times - two PREPAREs, the decision row, two COMMIT PREPAREDs - and each waits for its own disk; on this machine the extra round trips and flushes came to about 5.7 ms per booking.

What the number does not show: for the whole ~11 ms the room and the guest's money are locked, not for a moment at the end - and if the coordinator dies between the phases they stay locked until somebody finishes the promise (docs/two-databases.md, Step 5: Omar waited 29.9 s). With the two databases in different cities, every one of those five writes would also wait for the network.
