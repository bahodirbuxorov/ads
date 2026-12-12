# ADR-003: Protect the booking rule in the database

- Status: accepted
- Date: 2026-12-12
- Supersedes: nothing. Extends ADR-001 (the modular monolith) and ADR-002 (the cache).

## Context

The booking rule is: a room never has two Confirmed reservations covering the
same night. Until now that rule lived only in `BookingService.reserve`, which
checks for an overlap and then saves. With one request at a time it holds. With
two requests at the same moment it does not: both read "no clash", both insert,
both commit, and the room is double-booked. `tools/race_http.py` reproduces it
every run (with `HOTEL_SLOW_STEP=1`), and `docs/interleaving.md` has the
statement-by-statement trace.

The anomaly is write skew, so Repeatable Read does not stop it, and
`SELECT ... FOR UPDATE` on the reservations themselves does not stop it either:
at check time there is no overlapping row to lock.

## Decision

Enforce the rule in PostgreSQL with an exclusion constraint:

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;

ALTER TABLE reservations
    ADD CONSTRAINT reservations_no_overlap
    EXCLUDE USING gist (
        room WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status = 'Confirmed');
```

Keep the existing pre-check in `BookingService.reserve`. The pre-check answers
the ordinary case with a readable `409 Unavailable`; the constraint is what
makes the rule true. When the constraint fires, `PostgresReservationStore.save`
recognises `reservations_no_overlap` and raises `OverlapRejected`, and
`BookingService` answers `Unavailable`, so a guest never sees a database error.
Every other `IntegrityError` (a duplicate id, for example) is re-raised as the
real fault it is. Reservation ids come from the sequence `reservation_ids`, so
the id is never the thing two requests collide on.

## Alternatives considered

**An in-process lock.** A lock around check-then-save. Correct with one
instance (`--race`: one guest accepted, one refused) and worthless with two: a
second process has its own lock and neither waits for the other. Measured: two
instances on 5080 and 5081 against one database gave two `201 Created` (R105 and
R106). Rejected: `docs/capacity.md` already plans for more instances.

**`SELECT ... FOR UPDATE` on a guard row.** One row per room in a
`room_booking_guard` table, locked at the start of every booking. Correct, and
the repair to reach for when a rule is too complicated for a constraint.
Measured cost: the losing booking waited **0.90 s** at its `FOR UPDATE` for a
room it was never going to get. Rejected because it serialises every booking for
a room, holds the lock until commit, and needs a guard row for every room
forever, including rooms added later.

**Optimistic version checking.** The same guard row with a `version` column,
updated with the old version in the `WHERE`; no match means someone else booked
first, so retry. Measured: nobody waited (the second read took 2.5 ms), and the
loser's `UPDATE` matched 0 rows, so it rolled back and did its work twice.
Correct, and better than a lock when clashes are rare. Rejected because it costs
retry code in every write path and still protects only code that remembers to
use it.

**Serializable isolation** (not tried today). Correct with no schema change,
but every transaction in the app would have to handle serialization failures
and retry, a larger change than this one rule needs. Worth revisiting if a
second write-skew rule appears.

## Consequences

- The rule is now true whichever code path writes a reservation: a direct
  `INSERT` in `psql` was refused with `conflicting key value violates exclusion
  constraint "reservations_no_overlap"`, and so will be any future endpoint or
  background job.
- The race tool now gives one `201` and one `409` against one instance and
  against two; the table holds one Confirmed row.
- A booking can fail with a constraint violation that the app must catch and map
  to `409`. The list store keeps the same promise (check and append under a
  lock), and two tests in `test_api.py` hold it: a simultaneous race and a
  `save` with the pre-check bypassed.
- The constraint covers only a rule that lives inside the `reservations` table.
  A rule spanning tables needs one of the rejected alternatives.
- Writing a reservation also maintains a GiST index, so writes cost slightly
  more. At the load in `docs/capacity.md` (3.33 searches a second at peak, about
  20 bookings a day) this does not matter.
- `db/init.sql` and the running database both had to change, because `init.sql`
  runs only when the database is created.
- The constraint could not be added while R7 still had two overlapping Confirmed
  reservations: R110 had to be cancelled before the `ALTER TABLE` would run. Any
  future constraint on live data needs the same clean-up step.

## When to revisit

- When a second rule needs protecting that does not fit in one table.
- When bookings become frequent enough for the GiST index writes to show up in a
  measurement.
- When reservations are written from more than one service, at which point the
  constraint becomes the only thing holding the rule.
