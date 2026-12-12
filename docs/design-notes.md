# P03 design notes

## Why design before code
Low-level design decides which classes the app has (Guest, Room, DateRange, Reservation, ReservationStore, EmailSender, BookingService), what data each one keeps and which methods it has, and which class calls which. Each rule then gets exactly one home, for example the overlap rule lives only in DateRange.overlaps(), so the website and the reception desk can never give different answers.

## Where the methods live
- Cancel() lives in Reservation, because cancelling only changes the reservation's own status (Confirmed → Cancelled) and the reservation is the only object that owns that status.
- HasOverlap(room, stay) lives in ReservationStore, because only the store can see all the reservations; it asks each one Blocks(room, stay).

## Activity traces
- Omar, R7, 13–15 November, while Maya has 12–14: first diamond, is check-out after check-in? Yes. Second diamond, does a Confirmed booking share a night? Yes, the 13th. The request ends at "Unavailable · save nothing".
- Nora, R7, 14–16 November, while Maya has 12–14: first diamond, is check-out after check-in? Yes. Second diamond, does a Confirmed booking share a night? No (Maya leaves on the 14th, so they share no night). The request goes on to "Save the reservation as Confirmed", "Send the confirmation email" and ends at "Accepted + reservation id" (Accepted R102).
- Omar, R8, 15–15 November: first diamond, is check-out after check-in? No (15 is not after 15). The request ends at "InvalidDates · save nothing"; the second diamond is never reached.

## Prediction
Nora (R7, 14–16) does not share a night with Maya (12–14), so I expect "Accepted R102": R101 is Maya's and Omar's refused request saves nothing, so Nora's is the second saved reservation.
Result after running: the program printed "Nora books R7 14-16 Nov: Accepted R102", as predicted. All nine lines matched the expected output.

## The race
Prediction: R7 will have 2 Confirmed reservations for 12–14 November, because Omar's check runs while Maya is still in the slow step and has not saved yet.

What I observed (Python 3.14.3, Windows 11, `python hotel_booking.py --race`, run 3 times, about 0.75 s per run): every run printed "Maya: Accepted R101", "Omar: Accepted R102", "Confirmed reservations for R7 on 12-14 Nov: 2" and "Double booking! Both requests checked before either one saved." This matched my prediction and the expected output.

Explanation: both requests called store.has_overlap() and got false before either one called store.save(), so each saved on an answer that was already out of date. The problem sits in Reserve between the check `self.store.has_overlap(room, stay)` and the act `self.store.save(reservation)` (the gap made longer by the slow step); this is a check-then-act race condition, which P09 fixes in the database.

# P04 design notes

## Refactoring
A refactoring changes how the code is organised (names, files, which class depends on which) but must not change anything the app does for the guest: same answers, same messages, same bugs.

Must stay the same:
- The tests from Step 2: all 6 still pass after every move.
- The demo output: the same nine lines as in P03.
- The race demo: still "Double booking!", because refactoring does not fix bugs.

## What our code breaks
- BookingService asks for exactly ReservationStore (D: dependency inversion).
  In P07 we would have to edit BookingService just to use a database.
- BookingService's constructor asks for exactly EmailSender (D and O: dependency inversion, open/closed).
  To send SMS confirmations we would have to open BookingService and change its constructor and reserve(); and a test cannot plug in a sender that fails, so we cannot prove that a failed email keeps the booking.

## Proof
Observed on this machine (Python 3.14.3, Windows 11), after the refactoring and before the Step 7 changes:
- Tests: `python -m unittest -v` ran 6 tests, all passed (OK), the same 6 that passed on the P03 code before the first move.
- Demo: `python main.py` printed the same nine lines as `python hotel_booking.py` did before the refactoring (I saved both outputs and compared them with diff: no difference).
- Race: `python main.py --race` still double-books: run 3 times, every run printed "Maya: Accepted R101", "Omar: Accepted R102", "Confirmed reservations for R7 on 12-14 Nov: 2" and "Double booking! ..." (about 0.8–0.9 s per run).

After Step 7 (fake sender, R6, SMS): 8 tests pass, the demo is still identical to P03, and the race still double-books. The new R6 test failed first with "RuntimeError: The mail server is down." (7 tests, errors=1) and passed after the change in reserve(); booking.py was not edited for the SMS step.

# P06 design notes

## Before
Observed on this machine (Python 3.14.3, Windows 11), on the P05 code before any move:
- Tests: `python -m unittest -v` ran 8 tests, all passed (OK).
- Demo: `python main.py` printed the nine expected lines, from "Free rooms 12-14 Nov: R7, R8" to "Confirmation emails sent: 2" (saved to compare at the end).
- Race: `python main.py --race` still double-books: "Maya: Accepted R101", "Omar: Accepted R102", "Confirmed reservations for R7 on 12-14 Nov: 2", "Double booking! ..." (about 0.8 s).

## Modules

| Module | Public contract (others may use) | Internal code (only the module, the wiring and the tests) |
| --- | --- | --- |
| Rooms | Room, the room catalog promise | InMemoryRoomCatalog |
| Reservations | BookingService, BookingResult, Reservation, DateRange, Guest, ReservationStatus, the store promise | InMemoryReservationStore |
| Payments | PaymentStatus, the payment service promise | SimulatedPaymentService |
| Notifications | Confirmation, the notification sender promise | EmailNotificationSender, SmsNotificationSender |

In Python each module is a package under `hotel_booking/`: `__init__.py` (and `rooms/catalog.py`, `reservations/booking.py`, `reservations/domain.py`) is the public contract, `internal.py` is the internal code. `main.py` is the only app file that imports an `internal` module; the tests do too, to build the app for one situation.

## Architecture rules
Checked by import-linter (`lint-imports`, contracts in `pyproject.toml`):
1. Reservations uses only the public contracts of other modules: BookingService may use the Notifications contract, never the email sender.
2. Rooms does not depend on any other module: it knows nothing about reservations, money or messages.
3. Payments and Notifications do not depend on Reservations: the arrows point one way, from Reservations outwards (no dependency circle).

## Broken on purpose
Adding `from hotel_booking.notifications.internal import EmailNotificationSender` to `hotel_booking/reservations/booking.py` broke rule 1 ("Reservations uses only the public contracts of other modules BROKEN", "Contracts: 2 kept, 1 broken.", exit code 1); the message named `hotel_booking.reservations.booking -> hotel_booking.notifications.internal (l.8)`, while the 8 tests still passed. After removing the line: 3 kept, 0 broken.

## After
Observed on this machine (Python 3.14.3, Windows 11, import-linter 2.17 in `.venv`), after all moves:
- Tests and checks: `python -m unittest -v` ran 8 tests, all passed (OK); `lint-imports` printed the three contracts KEPT and "Contracts: 3 kept, 0 broken." (11 green).
- Demo: `python main.py` printed the same nine lines as in Before (compared with diff: no difference).
- Race: `python main.py --race` run 3 times, every run printed "Maya: Accepted R101", "Omar: Accepted R102", "Confirmed reservations for R7 on 12-14 Nov: 2" and "Double booking! ..." (0.83–0.87 s per run). Same as Before: the move fixed no bug, P09 fixes the race.

# P07 design notes

Before: on the P06 code, `python -m unittest` ran 8 tests (OK) and `lint-imports` printed "Contracts: 3 kept, 0 broken." (11 green). The P07 capacity estimate (docs/capacity.md) gives a peak of 3.33 searches a second = 200 a minute, the same as the first line of docs/l04-notes.md.

## API decisions
1. Free rooms come in text order of the room number, so R10 comes before R7; `after` compares text the same way, so every client knows where the next page starts.
2. Clients compare the problem's `title` (Unavailable, InvalidDates, UnknownRoom, InvalidRequest, NotFound); `detail` is a sentence for people and may change.
3. The room type is not a fixed list in the contract: it is catalog data from the rooms table (Standard, Deluxe, ...), so a new type needs no API change.

## API tests
- GET /rooms/availability?checkIn=2026-11-12&checkOut=2026-11-14 -> 200 and exactly R7 Standard, R8 Deluxe, "next":null.
- POST Maya R7 12–14 Nov -> 201 {"id":"R101","status":"Confirmed","notificationFailed":false}; then POST Omar R7 13–15 Nov -> 409 Unavailable.
- POST Omar R8 15–15 Nov -> 400 application/problem+json {"title":"InvalidDates","status":400,"detail":"checkOut must be after checkIn."}.
- POST Maya, then DELETE /reservations/R101 twice -> 204, then 404 NotFound.

Changing 409 to 201 in the second test made it fail ("AssertionError: 201 != 409", FAILED (failures=1)); changed back, it passes.

## After
Observed on this machine (Windows 11, Python 3.14.3 in `.venv`, FastAPI 0.162.0, Uvicorn 0.54.0, SQLAlchemy 2.1.6, psycopg 3.3.6, PostgreSQL 18 in Docker on port 5432):
- Checks: `python -m unittest -v` ran 12 tests, OK (8 behaviour + 4 API); `lint-imports`: "Contracts: 3 kept, 0 broken." (15 green). `--demo` printed the nine P06 lines; `--race` still double-books (R101 and R102, 2 confirmed; P09 fixes it).
- Seven answers: from an empty database (`docker compose down -v`, `up -d`) all seven requests of docs/api-check.md answered exactly the expected status and body.
- Restart check: Maya booked again (201 R102), the app was stopped and started, and the search answered only R8; psql showed R101 Cancelled and R102 Confirmed.

# P08 design notes

## Cache rule
Booking never reads the cache: POST and DELETE /reservations ask PostgreSQL through BookingService; only GET /rooms/availability reads Redis (docs/adr-002-cache-availability.md).

## After
Observed on this machine (Windows 11, Python 3.14.3 in `.venv`, redis-py 8.1.0, PostgreSQL 18 and Redis 8.12 (`redis:8-alpine`) in Docker on ports 5432 and 6379):
- Checks: `python -m unittest -v` ran 14 tests, OK (8 behaviour + 6 API); `lint-imports`: "Contracts: 3 kept, 0 broken." (17 green). `--demo` printed the nine P06 lines; `--race` still double-books (R101 and R102, 2 confirmed; P09 fixes it).
- Measurements (1,000 searches for 12–14 Nov, docs/cache-experiment.md): no cache 2,000 database queries, average 4.4 ms, p95 5.6 ms; cache-aside with TTL 30 s 2 queries, 999 hits, 1 miss, average 2.0 ms, p95 2.6 ms.
- Stale result and fix: without invalidation the search after Maya's booking still listed R7 (Omar still got 409 from PostgreSQL); with INCR availability:version after every 201 and 204 the same search answered R8 only.

# P09 design notes

## Booking rule under concurrency
The rule "a room never has two Confirmed reservations for the same night" is enforced by PostgreSQL's exclusion constraint `reservations_no_overlap`; the pre-check in `BookingService.reserve` stays in front of it for a readable 409 (docs/interleaving.md, docs/adr-003-booking-concurrency.md). Reservation ids come from the sequence `reservation_ids`, not from counting rows.

## After
Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, SQLAlchemy 2.1.6, psycopg 3.3.6, PostgreSQL 18 and Redis 8.12 (`redis:8-alpine`) in Docker on ports 5432 and 6379):
- Checks: `python -m unittest -v` ran 16 tests, OK (8 behaviour + 8 API); `lint-imports`: "Contracts: 3 kept, 0 broken." (19 green). With the list store's lock removed, both new tests fail.
- `--race` now prints "Only one guest has R7." (Maya Accepted R101, Omar Unavailable).
- Before the fix, `HOTEL_SLOW_STEP=1`: one instance gave 201 R103 + 201 R104; two instances (5080/5081) gave 201 R105 + 201 R106 — two Confirmed rows each time.
- Guard row: `FOR UPDATE` made the loser wait 0.90 s; the version check made nobody wait and the loser redo its work.
- The `ALTER TABLE` was refused until R110 (a double booking) was cancelled. After it: a direct psql INSERT was refused; the race gave 201 + 409 with one instance and with two; a fresh database from db/init.sql gave Maya 201 R101, Omar 409, one Confirmed row.
- `docs/l05-notes.md` does not exist in this folder, so the L05 answers could not be re-read.

# P10 design notes

## Concurrency model for the confirmation email
- Actor: rejected - one mailbox per room would also serialise bookings and move the booking rule out of the database, which ADR-003 keeps there.
- Reactive pipeline: rejected - there is only one stage, so protocol-level backpressure across stages has nothing to compose.
- Fork-join: rejected - the email is not a part of the booking, and nobody waits for it to finish.
- Structured concurrency: rejected - the work must outlive the request that causes it; this shape guarantees the opposite.
- Software transactional memory: rejected - there is no shared mutable state to compose; the queue is the only shared thing.
- Kept: a bounded in-memory queue with one worker and counted rejections, because the request causes but does not own this work, it has one stage, and it needs a limit chosen on purpose.
- What it still cannot do: survive the process dying - a killed process loses every queued confirmation and records nothing (transactional outbox, P17). Recorded in docs/adr-004-notification-concurrency.md.

## After
Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, Uvicorn 0.54.0, PostgreSQL 18 and Redis 8.12 (`redis:8-alpine`) in Docker on ports 5432 and 6379; details in docs/queue-trace.md):
- Checks: `python -m unittest -v` ran 19 tests, OK (8 behaviour + 8 API + 3 queue); `lint-imports`: "Contracts: 3 kept, 0 broken." (22 green). `--demo` and `--race` unchanged ("Only one guest has R7.").
- `HOTEL_EMAIL_SECONDS=1`, email inside the request: burst of 30 all 201, slowest 1.05 s, total 30.5 s; one in-process booking 1.01 s.
- Queued sender: one booking 201 in 20 ms over HTTP (0.04 ms in-process). Capacity 10,000: 30 accepted, 0 rejected, 29 queued. Capacity 10: 30 bookings 201, notifications 11 accepted / 19 rejected / 10 queued; 11 s later 11 completed, 0 queued.
- Stop after a burst: "Draining the notification queue..." then `NotificationCounts(accepted=11, rejected=19, completed=11, queued=0)`, 11.0 s. Without the drain (in-process): accepted 10, completed 4, queued 6 - invariant holds, and the six die with the process.

# P11 design notes

## Step 1 - the bug, as a test
`test_the_same_key_twice_makes_one_booking_and_returns_the_same_id` posts Maya's R7 booking twice with `Idempotency-Key: k-7f3a` and expects 201 twice with the same body and one booking; against the P10 app the retry got `409 Unavailable` (`AssertionError: 201 != 409`) - for Maya's own room.

## Step 4 - what the duplicate key means
A 23505 (unique violation) on the INSERT into `idempotency_keys` means "this key was used before": `PostgresIdempotencyStore.claim` rolls back to its savepoint, reads `request_hash` and `reservation_id`, and the endpoint answers 201 with that reservation and books nothing. Any other database error is re-raised.

## Step 5 - a reused key
Same key, different hash (another room, dates or guest) -> `422 IdempotencyKeyReused`, never the stored booking and never a new one. docs/openapi.yaml 1.3.0 documents the header and the 422.

## Step 6 - retry helper
`hotel_booking/api_retry.py`: `with_backoff(operation, deadline_ms)` - ceiling 100 ms doubling to 3200 ms, full jitter (`randint(0, ceiling)`), and it stops when the clock (attempts included) plus the next wait would pass the deadline, re-raising the last failure.

## After
Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, PostgreSQL 18 and Redis 8.12 (`redis:8-alpine`) in Docker on ports 5432 and 6379; database recreated with `docker compose down -v` for the new table):
- Checks: `python -m unittest -v` ran 23 tests, OK (8 behaviour + 8 API + 4 safe-retry + 3 queue); `lint-imports`: "Contracts: 3 kept, 0 broken." (26 green). `--demo` printed the nine P06 lines; `--race` "Only one guest has R7.".
- Over HTTP against PostgreSQL: first POST with k-7f3a 201 R101, the retry 201 R101 byte for byte; the same key for R8 422 IdempotencyKeyReused; a second key 201 R102; no key 201/409 as in P10; a keyed booking refused with 409 left no key row. Stored hash `99c8ae707a99eb75c0e74a65960b1c56` = PostgreSQL's `md5('Maya|maya@example.com|R7|2026-11-12|2026-11-14')`.
- After cancelling R101, the retry with k-7f3a still answered 201 R101 "Confirmed" (ADR-005: the repeat is not the current state).
- `HOTEL_SLOW_STEP=1`: two POSTs with one key, 0.2 s apart -> both 201 R107; the second took 1.04 s, waiting behind the first transaction on the primary key. `tools/race_http.py` still 201 + 409, one Confirmed row; 5 keyed races (two keys, one room, same instant) gave 201 + 409 every time, and no deadlock was observed, so the once-retried deadlocked INSERT did not run here.

# P12 design notes

## Step 3 - the empty refresh
The refresh said 404 because the booking page read the replica, and the replica (replay paused with `pg_wal_replay_pause()`, `bytes_behind` 15880 on the primary) had received R101 but not applied it yet: it answered truthfully about the rows it had, while R101 was already committed on the primary. After `pg_wal_replay_resume()` the same read answered 200 from the replica. (Observed on this machine: POST 201 R101, GET 404 `hotel-read-from: replica`, then 200.)

## Step 4 - her own reads
`ReadYourWrites` (hotel_booking/api_reads.py) sets `hotel-wrote-at` (ms since 1970, Max-Age 5) after a 201 and a 204; the booking page and a search that misses the cache ask it where to read. Live, with replay paused: Maya's R8 booking 201 R102, her refresh with the cookie 200 `hotel-read-from: primary`, the same read without a cookie 404 `replica`, and with the cookie six seconds later 404 `replica`. A cancel's cookie sent R104's page (status Cancelled) and the search to the primary.

## After
Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, PostgreSQL 18 primary on 5432 and replica on 5433, Redis 8.12 (`redis:8-alpine`) on 6379; database recreated with `docker compose down -v` so init.sql creates the slot):
- Step 1: `streaming | async`, `pg_is_in_recovery = t`, INSERT on the replica: "cannot execute INSERT in a read-only transaction"; log "started streaming WAL from primary at 0/3000000"; two "Connection refused / waiting for db..." lines before it, as expected.
- Step 3: 25 tests, one failure (`200 != 404` in the replica-behind test), then 27 tests OK and "Contracts: 3 kept, 0 broken." (30 green) after Step 4.
- Lag, Step 5 and the commit cost: docs/replica-lag.md. ADR-006: docs/adr-006-read-replica.md. The primary is back to `async`.

# P12b design notes

## Step 1 - the payments database
`payments` (postgres:18, port 5434, db/payments.sql: accounts with Maya, Omar, Nora 500 and Ali 100, plus the 30 burst guests at 500; payments with one row per reservation). `-c max_prepared_transactions=10` on db, the replica and payments; the decisions table at the end of db/init.sql. Recreated with `docker compose down -v` (this project's volumes only) so both scripts ran.

## Step 3 - the coordinator
`BookingService` takes `DEPOSIT_PER_NIGHT * stay.nights()` (120 EUR a night) after the id and before the save: Declined -> 402 DepositDeclined, Unavailable -> 503 NotBooked. `PostgresPaymentService` runs a conditional `UPDATE accounts ... AND balance >= :amount` and the payments row in the request's payments session, and records `taken_for`. `hotel_booking/api_commit.py`: `TwoPhaseCommit` (prepare all, decision, commit all; abort writes `abort` and rolls back every participant asked, except one PostgreSQL answered "no"), `PostgresParticipant`, `PostgresDecisionLog`. The unit of work in main.py: non-2xx rolls back both; 2xx without a deposit commits the hotel database alone; 2xx with a deposit hands both sessions to the coordinator. The coordinator has its own pools (2 connections each, pool_pre_ping); payments has a 2 s connect timeout.

## After
Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, PostgreSQL 18 on 5432 / replica 5433 / payments 5434, Redis 8.12 (`redis:8-alpine`) on 6379):
- Step 1: `SHOW max_prepared_transactions` = 10 on all three; four accounts (ali 100.00, maya/nora/omar 500.00); decisions = 0.
- Step 2: docs/two-databases.md (R901 booked with no payment; R902 finished from two promises that outlived their sessions).
- Step 3: two deposit tests failed first (import error), 29 tests OK; two coordinator tests failed first, then 31 tests OK and "Contracts: 3 kept, 0 broken." (34 green). Live: nora-r8 201 R101, ali-r7 402 DepositDeclined, payments stopped -> maya-r8 503 NotBooked in 2.09 s, started again -> 201 R104. Decisions R101/R104/R902 commit, payments 240/240/120, balances ali 100, maya 260, nora 260, omar 380, nothing prepared.
- Step 4: docs/two-phase-cost.md (5.1 ms vs 10.8 ms median). Step 5: docs/two-databases.md (R105, Omar blocked by {0} for 29.9 s, finished by hand). ADR-007: docs/adr-007-two-phase-commit.md.

# P12c design notes

If the hotel could keep its own money, the deposit would move back inside one database: the booking and its deposit in one transaction (or the P12b two-phase commit between two databases it owns), with no saga, no Pending, no refund that can fail and no in-tray.

Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, PostgreSQL 18 on 5432 / replica 5433 / card company 5434, Redis 8.12 cache (`redis:8-alpine`) on 6379, broker `redis:8` on 6380 - `docker pull redis:8` worked this time):
- Start: broker PONG; P12b checks 31 tests OK + "Contracts: 3 kept, 0 broken." (34 green).
- P12b's gap - the unit of work's "success without a deposit" branch against PostgreSQL, before the rewrite: a keyed retry (k-gap1, nora-r7) answered 201 R107 twice with one decision row and one payment; DELETE R107 204 then the row was Cancelled; nothing left prepared on either database. It held. The same calls after the saga: docs/saga-trace.md (k-7f3a twice 201 R103, DELETE 204 then 404) and after Step 5 (k-nora8 twice 201 R103, DELETE 204, 404).
- Checks at each step: 37 green (34 tests) after Step 2, 40 (37) after Step 3 with test_commit.py deleted, 41 (38) after Step 4, 48 (45 tests + "Contracts: 3 kept, 0 broken.") after Step 5. The new tests were written alongside their code, so they did not fail first.
- Step 1, 2: docs/outbox-trace.md. Steps 3, 4: docs/saga-trace.md. Step 5: docs/clash-report.md. Step 6: docs/adr-008-sagas-and-one-database.md; ADR-007 superseded.
- One fix the sheet's Python left implicit: `unit_of_work` (cancel, special request) commits whenever its work returns. P11's rule "roll back on any non-2xx" would have rolled back the clashes row of a 409 EditClash.
- One fix for PostgreSQL only: `PostgresReservationStore.find` builds the reservation with its stored status (a reservation is born Pending now) and hands back the same object when one request asks twice (can_confirm, then confirm or release), so `save_changes` writes the change that was made.
- `tools/burst.py` with `HOTEL_EMAIL_SECONDS=1`: 30 bookings 201 in 1.0 s (slowest 81 ms), `/stats` notification counters 0, outbox 0 unsent at once. The app was killed 3 s later with 11 of the 30 emails recorded and 5 notes pending at the broker; after the restart all 33 notes of the database had exactly one emails row, `XPENDING` 0, and no "again" line - the pending notes had never been recorded, so they were simply sent.
- `tools/race_http.py` with `HOTEL_SLOW_STEP=1`: 201 R104 for Maya, 409 Unavailable for Omar. `--demo` and `--race` still print the P06 lines through the saga in memory.
- The sheet's final check list, run twice. Before the Step 5 wipe (docs/saga-trace.md): outbox 0 unsent, every note in emails once; the in-tray held only R103, stuck on purpose; balances ali 100, maya 260, nora 260 (240 owed by a person), omar 500 = 500 (Ali 100) minus charges plus refunds. On the state left in the volumes (the docs/api-check.md re-run, after `down -v`): outbox 2 notes, 0 unsent, emails 2 distinct; in-tray empty; maya 20.00 = 500 - c-R101 240 - c-R102 240 (R101 cancelled, deposit kept), ali 100, nora 500, omar 500; `pg_prepared_xacts` 0 on db and payments. Then `docker compose down` (volumes kept).
