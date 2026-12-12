# The interleaving that double-books R7

All outputs and timings below were measured on this machine on 2026-12-12
(Windows 11, Python 3.14.3, SQLAlchemy 2.1.6, psycopg 3.3.6, PostgreSQL 18 in
Docker). The ids are R103 and up rather than R101, because the running database
already held two reservations from P07/P08 when the sequence was created
(`setval` started it above them), and a sequence never hands a number back.

## What I ran

`tools/race_http.py` sends two `POST /reservations` for room R7, 2026-11-12 to
2026-11-14, at the same moment: one for Maya, one for Omar. The app ran with
`HOTEL_SLOW_STEP=1`.

```
Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.

Maya -> 201 Created   {"id":"R103","status":"Confirmed","notificationFailed":false}
Omar -> 201 Created   {"id":"R104","status":"Confirmed","notificationFailed":false}

Confirmed reservations for R7 on 12-14 Nov: 2
DOUBLE BOOKED: the room has two confirmed reservations for the same nights.
```

psql afterwards (the R102 row is a P07 booking for New Year, not part of the race):

```
  id  | room |  check_in  | check_out  |  status
------+------+------------+------------+-----------
 R102 | R7   | 2026-12-31 | 2027-01-02 | Confirmed
 R103 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
 R104 | R7   | 2026-11-12 | 2026-11-14 | Confirmed
(3 rows)
```

## The interleaving, statement by statement

| # | Maya's request | Omar's request | What the database holds |
|---|---|---|---|
| 1 | `BEGIN` (her own Session) | | no confirmed reservation for R7 on 12-14 Nov |
| 2 | `SELECT EXISTS (...)` -> false | | unchanged |
| 3 | | `BEGIN` (500 ms later) | unchanged |
| 4 | | `SELECT EXISTS (...)` -> false | unchanged: Maya has inserted nothing yet |
| 5 | `nextval` -> 103, `INSERT R103` | | R103 exists, uncommitted and invisible to Omar |
| 6 | | `nextval` -> 104, `INSERT R104` | both rows exist, each invisible to the other |
| 7 | `COMMIT` | | R103 is now visible to everyone |
| 8 | | `COMMIT` | R103 and R104 are both Confirmed for the same nights |

Both requests read "no clash", and both were telling the truth when they read
it. The gap between step 2 and step 5 (one second here, because of
`HOTEL_SLOW_STEP=1`) is the whole bug: the check and the save are two separate
statements, and another transaction fits between them.

## Which anomaly this is

Write skew: each transaction reads the same set of rows (the confirmed
reservations that overlap the stay), finds it empty, and then **inserts a
different row**. There is no lost update, because neither overwrites the other's
row. Repeatable Read does not stop it: it only promises that a row you read does
not change under you, and no row either transaction read changed. Serializable
would stop it, by detecting the read-write pattern and aborting one transaction.

## The invariant this breaks

> A room never has two Confirmed reservations covering the same night.

## Why locking the reservation rows cannot fix it

`SELECT ... FOR UPDATE` locks the rows a query returns, and at step 2 the
overlap query returns **none**. You cannot lock a row that does not exist yet,
so neither request waits and both go on to insert. That is why Step 5 locks a
guard row instead.

## The four repairs, and what each one cost

| Repair | Did it stop the double booking? | What it cost, measured |
|---|---|---|
| In-process lock | With one instance, yes. With two, no. | Nothing, and it is worth nothing once there are two processes. `python main.py --race` (list store, check and append under one `threading.Lock`) printed "Maya: Accepted R101 / Omar: Unavailable / Only one guest has R7." But two instances (5080 and 5081) on one PostgreSQL gave Maya 201 R105 and Omar 201 R106: double-booked again. |
| `SELECT ... FOR UPDATE` on a guard row | Yes | Omar waited **0.90 seconds** at his `FOR UPDATE` for a room he was never going to get (Maya's transaction was held open about 1 s). Every booking for a room queues behind the one in front, for as long as that transaction lasts. |
| Optimistic version checking | Yes | **Nobody waited**: Omar's plain read of `version = 0` took 2.5 ms while Maya's transaction was open. Maya's `UPDATE ... WHERE version = 0` matched 0 rows (1.2 ms), so she rolled back and did her work a second time, then saw 1 and refused. Cheap when clashes are rare, wasteful when they are common. |
| Exclusion constraint | Yes | Only covers a rule inside one table; the refusal arrives as SQLSTATE 23P01 that the app must turn into a readable 409; and it would not switch on until the rows that already broke it were cleaned up (R110 had to be cancelled). |

A rule that several processes must obey has to live in the thing they all
share: the database, not any one process's memory.

The two middle repairs are the pessimistic and the optimistic answer to the same
question: one makes the loser **wait**, the other makes the loser **redo**.

### How the guard-row timings were taken

Steps 5 and 6 were run as two PostgreSQL sessions (Maya = terminal A, Omar =
terminal B) from a small psycopg script, with A holding its transaction open
for about one second, so that both timelines could be timestamped on one clock.
The statements are exactly the ones in the sheet's terminals A and B; ids came
from `nextval`, because R101 and R102 already existed in this database.

Step 5, `SELECT ... FOR UPDATE`:

```
 0.03s  Maya   BEGIN
 0.03s  Maya   SELECT ... FOR UPDATE returned, so Maya holds the lock on R7
 0.04s  Maya   overlap check sees 0
 0.14s  Omar   BEGIN
 0.14s  Omar   SELECT ... FOR UPDATE  ... waiting ...
 1.04s  Maya   INSERT R107
 1.04s  Maya   COMMIT, which releases the lock
 1.04s  Omar   ... the wait ends, Omar now holds the lock
 1.04s  Omar   overlap check sees 1
 1.04s  Omar   refuses: Unavailable

Confirmed reservations for R7: 1
Omar waited 0.90 seconds for a room he was never going to get.
```

Step 6, optimistic version check:

```
 0.04s  Maya   BEGIN
 0.04s  Maya   reads version = 0   (a plain SELECT: no lock, no wait)
 0.04s  Maya   overlap check sees 0
 0.15s  Omar   BEGIN
 0.15s  Omar   reads version = 0   (took 2.5 ms: Omar did not wait)
 0.15s  Omar   overlap check sees 0
 0.15s  Omar   UPDATE ... WHERE version = 0 matched 1 row, so Omar owns the claim
 0.15s  Omar   INSERT R108
 0.15s  Omar   COMMIT
 1.06s  Maya   UPDATE ... WHERE version = 0 matched 0 rows (took 1.2 ms), so somebody else booked first
 1.06s  Maya   ROLLBACK, then try again
 1.06s  Maya   reads version = 1
 1.06s  Maya   overlap check sees 1
 1.06s  Maya   refuses: Unavailable

Confirmed reservations for R7: 1
Nobody waited for a lock. The request that lost did its work twice instead.
```

## What it took to turn the constraint on

The table held a double booking from the race (R109 and R110), and PostgreSQL
refused to create a constraint that existing rows already break:

```
ERROR:  could not create exclusion constraint "reservations_no_overlap"
DETAIL:  Key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)) conflicts with key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)).
```

After `UPDATE reservations SET status = 'Cancelled' WHERE id = 'R110';` the same
`ALTER TABLE` printed `ALTER TABLE`, and `DROP TABLE room_booking_guard;`
removed Step 5's table. In a real hotel somebody would have to telephone one of
the two guests.

A direct `INSERT` typed into psql, with the app not involved at all:

```
ERROR:  conflicting key value violates exclusion constraint "reservations_no_overlap"
DETAIL:  Key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-13,2026-11-15)) conflicts with existing key (room, daterange(check_in, check_out, '[)'::text))=(R7, [2026-11-12,2026-11-14)).
```

The race again, two instances, both restarted after the change:

```
Two bookings for R7, 2026-11-12 to 2026-11-14, sent at the same moment.
Maya -> http://localhost:5080   Omar -> http://localhost:5081

Maya -> 201 Created   {"id":"R111","status":"Confirmed","notificationFailed":false}
Omar -> 409 Conflict  {"title":"Unavailable","status":409,"detail":"The room is booked for at least one night of this stay."}

Confirmed reservations for R7 on 12-14 Nov: 1
CORRECT: one booking was accepted and one was refused.
```

Omar's 409 came from the constraint, not from the pre-check: his request also
passed the pre-check and took id R112 from the sequence before its INSERT was
refused (the sequence's `last_value` moved on). One instance gave the same
answer (Maya 201 R113, Omar 409). A fresh database built from the final
`db/init.sql` (a throwaway PostgreSQL 18 container on port 5433) gave exactly
the sheet's ids: Maya 201 R101, Omar 409, one confirmed row.

## What I kept

The exclusion constraint, with the pre-check left in front of it
(docs/adr-003-booking-concurrency.md). The constraint is the only one of the
four that no code path can forget; the pre-check keeps the ordinary case a clean
`409 Unavailable`.
