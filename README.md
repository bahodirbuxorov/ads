# Hotel booking app

Course project for "Advanced Software Design & Architecture" (practicals P03 to P12c). It is a small hotel booking app that grows across the practicals. Its core rule: one room, one night, at most one guest.

Language: Python 3.10+ (developed on 3.14). The app is a web app (FastAPI + Uvicorn) with its data in PostgreSQL 18 (SQLAlchemy + psycopg) and Redis 8 (redis-py), all run in Docker. Install the packages once in a virtual environment:

```
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Architecture at the end of P12c

A modular monolith (ADR-001): four modules with public contracts, borders checked by import-linter, and the HTTP plumbing outside them.

```
 phone / curl ──HTTP──> app (main.py, port 5080)
                          │  POST /reservations ── the booking saga (api_saga.py)
                          │     1. hold: reservation Pending + saga_runs row  ──> db (hotel database, 5432)
                          │     2. charge c-R<n> ─────────────────────────────> payments (the card company, 5434)
                          │     3. confirm: Confirmed + outbox note           ──> db
                          │        (refused later? release the room, refund r-R<n>; stuck -> the in-tray)
                          │  relay loop: oldest unsent note ──XADD──> broker (Redis stream "notes", 6380) ──> then sent = true
                          │  email service loop: XREADGROUP ──> emails table (note id once) ──> email ──> XACK
                          │  GET /reservations/{id}, search misses ──> replica (5433), or db for 5 s after your own write
                          │  GET /rooms/availability ──> cache (Redis, 6379, 30 s TTL)
                          │  PUT /reservations/{id}/special-request ── version vector, clashes kept for the front desk
```

| Job | Where it is decided | ADR |
|---|---|---|
| A room is never sold twice | Inside one database: exclusion constraint `reservations_no_overlap` (Pending holds the room too) | ADR-003 |
| A booking and its deposit | A saga: hold, charge at the card company, confirm; progress in `saga_runs`; recovery at start | ADR-008 (supersedes ADR-007's two-phase commit) |
| The confirmation email | The transactional outbox: relay publishes first, marks second; the email service records each note id once | ADR-008 (replaces ADR-004's queue in memory) |
| A retried booking | Idempotency-Key claimed in the saga's first step | ADR-005 |
| Reads that may be a moment old | The replica, except for 5 s after your own write (cookie) | ADR-006 |
| The free-room search | Redis cache-aside, 30 s TTL, version invalidation | ADR-002 |
| The guest's special request | Version vectors: same/newer stored, older 409 VersionStale, neither 409 EditClash (both kept) | ADR-008 |

## Run

```
docker compose up -d --wait   # db 5432 (db/init.sql), replica 5433 (P12), payments = the card company 5434 (db/payments.sql), cache 6379, broker 6380 (P12c)
python main.py                # the API on http://localhost:5080 (contract: GET /openapi.yaml, counters: GET /stats); first it drives every unfinished saga on ("Recovery: ...")
python main.py --demo         # the P06 console demo, on lists in memory, booking through the saga
python main.py --race         # two guests book the same room at the same moment (the list store refuses one)
docker compose down           # stop everything, keep the data (down -v deletes it; needed after a change to db/*.sql so the init scripts run again)
```

Environment switches (PowerShell: `$env:NAME = "1"; python main.py`; clear with `Remove-Item Env:NAME`):

| Variable | Effect |
|---|---|
| `HOTEL_PORT` | Port of the API (5080). A second instance on 5081 shares the same databases. |
| `HOTEL_DB_PORT`, `HOTEL_REPLICA_PORT`, `HOTEL_PAYMENTS_PORT`, `HOTEL_REDIS_PORT`, `HOTEL_BROKER_PORT` | Host ports if 5432 / 5433 / 5434 / 6379 / 6380 are taken (change docker-compose.yml to match). |
| `HOTEL_SLOW_STEP` | Seconds between the overlap check and the save (P09 race). |
| `HOTEL_EMAIL_SECONDS` | Seconds per email in the email service (a slow mail server). |
| `HOTEL_READ_YOUR_WRITES_SECONDS` | How long a writer's reads stay on the primary (5). |
| `HOTEL_CRASH_BEFORE_MARK=1` | P12c Step 2: the app dies after the relay publishes a note, before it marks it sent. |
| `HOTEL_CRASH_AFTER_CHARGE=1` | P12c Step 4: the app dies after the card company says Charged, before saga_runs says so. |

Tools and checks:

```
python tools/measure.py       # 1,000 searches: average, p95 and the GET /stats difference (P08)
python tools/race_http.py [http://localhost:5081]   # with HOTEL_SLOW_STEP=1: two bookings for R7 at once -> one 201, one 409 (P09)
python tools/burst.py         # 30 bookings as fast as possible; from P12c all 201, the emails follow from the outbox (P10)
docker compose exec db psql -U hotel -d hotel          # the hotel database
docker compose exec payments psql -U hotel -d payments # the card company
docker compose exec broker redis-cli XRANGE notes - +  # the notes on the broker
```

The in-tray - every booking nobody is driving, read by a person every day:

```
SELECT reservation_id, state, outcome, note FROM saga_runs WHERE state NOT IN ('done', 'compensated') ORDER BY reservation_id;
```

Example requests: docs/api-check.md (curl.exe with the bodies in docs/requests/: maya-r7, maya-r8, nora-r7, nora-r8, omar-r7, omar-r8, ali-r7, and for the special request maya-late-checkout, maya-early-check-in, front-desk-extra-bed).

## API (docs/openapi.yaml, version 1.6.0)

- `GET /rooms/availability?checkIn&checkOut[&limit&after]` - free rooms, cursor pages, cached.
- `POST /reservations` (optional `Idempotency-Key`) - 201 booked; 400 InvalidRequest / InvalidDates / UnknownRoom; 402 DepositDeclined; 409 Unavailable / RoomWithdrawn / BookingInProgress (Retry-After 1); 422 IdempotencyKeyReused; 503 DepositUnconfirmed.
- `GET /reservations/{id}` - Pending, Confirmed or Cancelled, with `specialRequest` and `version`; header Hotel-Read-From.
- `PUT /reservations/{id}/special-request` - body `{"specialRequest": ..., "basedOn": {...}}`; 200 with the new version, 409 VersionStale or EditClash, 400, 404.
- `DELETE /reservations/{id}` - 204 cancelled (the deposit is kept), 404.
- `GET /stats` - search counters (the four notification counters stay 0 from P12c).

## Test

```
python -m unittest -v   # 45 tests
lint-imports            # "Contracts: 3 kept, 0 broken." - 48 green checks in all
```

- `test_booking_service.py` (8): the P04 behaviour tests, booking through the saga in memory.
- `test_api.py` (25): 8 API tests (TestClient, in-memory store, cache on a dictionary; 2 concurrency), 2 deposit tests, 1 repeat-while-unfinished test (409 BookingInProgress), 3 special-request tests, 4 read-replica tests, 4 safe-retry tests, 3 tests of the P10 queue class (kept in notifications/internal.py, no longer wired).
- `test_outbox.py` (3): publish before mark; a relay killed before marking publishes again; a note handed over twice is one email.
- `test_saga.py` (5): done with one charge; declined frees room and key; out of service is refunded; a refused refund leaves the run stuck; a resumed run charges once.
- `test_versions.py` (4): same, older, newer (and advance), clash.

## Layout

- `hotel_booking/` - the modular monolith; each module has a public contract (`__init__.py`) and internal code:
  - `rooms/`: Room, RoomCatalog and FrontDesk (`catalog.py`); internal: InMemoryRoomCatalog, PostgresRoomCatalog, InMemoryFrontDesk, PostgresFrontDesk (`rooms.in_service`)
  - `reservations/`: DateRange, Guest, Reservation, ReservationStatus Pending/Confirmed/Cancelled, HOLDS_THE_ROOM (`domain.py`); BookingService with hold / can_confirm / confirm / release / cancel / edit_special_request, ReservationStore, DEPOSIT_PER_NIGHT (`booking.py`); IdempotencyStore with release_for (`idempotency.py`); MACHINE, compare, advance, SpecialRequestState/Edit (`versions.py`); internal: the in-memory and PostgreSQL stores (savepoint INSERT, a deadlocked INSERT retried once, FOR UPDATE on the special request, ON CONFLICT DO NOTHING clashes)
  - `payments/`: CardCompany, ChargeStatus, RefundStatus; internal: InMemoryCardCompany and PostgresCardCompany (one decision per request id, a refund of nothing voids the charge id), STARTING_BALANCES
  - `notifications/`: Confirmation, NotificationSender, NotificationCounts; `outbox.py` (OutboxNotificationSender, relay_one, PostgresOutbox, OutboxRelay), `broker.py` (RedisStreamBroker - the only file that knows the broker is Redis), `email_service.py` (handle, PostgresEmailLog, EmailService); internal: EmailNotificationSender, SmsNotificationSender, QueuedNotificationSender (P10, no longer wired)
- `hotel_booking/api.py` - the HTTP API (outside the modules), problem details, Stats, CountingReservationStore, `to_http` for the saga's answers, `edit_to_http` / `parse_edit`
- `hotel_booking/api_saga.py` - BookingSaga (hold, charge, confirm, refund; compare-and-set on saga_runs; resume_unfinished), Outcome, SagaRun, SagaAnswer, HotelWork, PostgresSagaLog, InMemorySagaLog
- `hotel_booking/api_reads.py` - ReadYourWrites (hotel-wrote-at cookie), ReadFrom, Hotel-Read-From (P12); `api_cache.py` - AvailabilityCache (P08); `api_retry.py` - `with_backoff` (P11)
- `main.py` - the wiring and the only app file that names internal code: engines, one hotel transaction per saga step, the unit of work for cancels and edits (commits when its work returns), the replica reads, the recovery at start, the relay and the email service on their own connections, the crash switches
- `db/init.sql` - rooms (in_service), reservations (Pending, special_request, version, exclusion constraint), reservation_ids, idempotency_keys, the replication slot, decisions (P12b, no longer written), outbox, emails, saga_runs, clashes; `db/payments.sql` - the card company: accounts (closed), charges; `db/pg_hba.conf` - lets the replica in
- `docker-compose.yml` - db, replica, payments (postgres:18), cache (redis:8-alpine), broker (redis:8, appendonly, appendfsync always, volume broker-data)
- `pyproject.toml` - the three import-linter contracts; `requirements.txt` - the Python packages
- `tools/` - measure.py (P08), race_http.py (P09), burst.py (P10, P12c)

## Docs

- Requirements and design: `docs/requirements.md` (R1-R6), `docs/quality-scenarios.md` (S1-S6), `docs/contexts.md` (four contexts, context map), `docs/l04-notes.md`, `docs/capacity.md`, `docs/design-notes.md` (short answers per practical, P03 to P12c), `docs/diagrams.drawio` (UML; open with app.diagrams.net)
- Contract and checks: `docs/openapi.yaml` (1.6.0), `docs/api-check.md`
- Decisions: `docs/adr-001-modular-monolith.md`, `adr-002-cache-availability.md`, `adr-003-booking-concurrency.md`, `adr-004-notification-concurrency.md`, `adr-005-idempotent-booking.md`, `adr-006-read-replica.md`, `adr-007-two-phase-commit.md` (superseded), `adr-008-sagas-and-one-database.md`
- Observations on this machine: `docs/cache-experiment.md` (P08), `docs/interleaving.md` (P09), `docs/queue-trace.md` (P10), `docs/replica-lag.md` (P12), `docs/two-databases.md` and `docs/two-phase-cost.md` (P12b), `docs/outbox-trace.md`, `docs/saga-trace.md`, `docs/clash-report.md` (P12c)

## Progress

- [x] P03: requirements, UML diagrams, in-memory booking app v1 (known race condition, fixed in P09)
- [x] P04: SOLID clean-up: characterization tests, protocols for store and sender, split into modules, rule R6, SMS sender (8 tests)
- [x] P05: quality scenarios S1–S6, four bounded contexts, rule owners, context map (design only, code unchanged)
- [x] P06: modular monolith: four modules (rooms, reservations, payments, notifications), Confirmation message, import-linter border checks (8 tests + 3 contracts), ADR-001
- [x] P07: capacity estimate, PostgreSQL in Docker, OpenAPI contract, HTTP API on port 5080, PostgreSQL stores (12 tests + 3 contracts, seven requests checked, booking survives a restart)
- [x] P08: measured the search (GET /stats, tools/measure.py), Redis cache-aside with TTL 30 s and version invalidation: 2,000 -> 2 database queries per 1,000 searches, ADR-002 (14 tests + 3 contracts)
- [x] P09: reproduced the double booking (tools/race_http.py, HOTEL_SLOW_STEP, HOTEL_PORT, id sequence), compared four repairs (in-process lock, FOR UPDATE, version check, exclusion constraint), kept the exclusion constraint, ADR-003 (16 tests + 3 contracts)
- [x] P10: measured the email inside the request (30 bookings 30.5 s), moved it to a bounded queue with one worker (booking ~20 ms), burst with tools/burst.py (capacity 10: 11 accepted / 19 refused and counted), four counters on GET /stats, drain on shutdown, ADR-004 (19 tests + 3 contracts)
- [x] P11: Idempotency-Key on POST /reservations (failing retry test first: 409 for Maya's own room), idempotency_keys table, key claimed in the booking's transaction, repeat answers the first 201, reused key 422, retry helper with backoff/full jitter/deadline, openapi 1.3.0, ADR-005 (23 tests + 3 contracts)
- [x] P12: streaming replica (db/pg_hba.conf, replication slot, port 5433), lag measured (docs/replica-lag.md), GET /reservations/{id} on the replica, the empty refresh reproduced with replay paused, read-your-writes with the hotel-wrote-at cookie (5 s), replica stopped async vs remote_apply, openapi 1.4.0, ADR-006 (27 tests + 3 contracts)
- [x] P12b: payments database on 5434 (accounts, payments), max_prepared_transactions=10 on all three servers, decisions table; R901 half-booked by hand vs R902 from two promises; deposit 120 EUR a night (402 DepositDeclined, 503 NotBooked), two-phase commit coordinator with its own pools; 2PC costs 5.1 -> 10.8 ms median; coordinator killed between the phases and R105 finished by hand from the decisions table; openapi 1.5.0, ADR-007 (31 tests + 3 contracts)
- [x] P12c: lost an email by killing P12b's app after the commit; transactional outbox (outbox + emails tables, relay publish-then-mark, broker = second Redis with a stream, email service that records each note id) - broker stopped: 201 and the note waited; killed before the mark: note 9002 twice in the stream, one email; the booking as a saga with the payments database as a card company (Pending, saga_runs, c-/r- request ids, 402 DepositDeclined, 409 RoomWithdrawn / BookingInProgress, 503 DepositUnconfirmed), two-phase commit removed; killed after the charge: recovery at start, still one charge, R103 stuck in the in-tray (refund refused, card closed), R104 compensated with a refund; version vectors on the special request (200, 409 VersionStale, 409 EditClash kept in clashes); openapi 1.6.0, ADR-008, ADR-007 superseded (45 tests + 3 contracts = 48 green)
