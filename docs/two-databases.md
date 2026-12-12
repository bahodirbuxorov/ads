# Two databases, one booking

Observed on this machine on 2026-12-12 (Windows 11, PostgreSQL 18 in Docker: the hotel database `db` on 5432, its replica on 5433, the payments database `payments` on 5434, all three with `max_prepared_transactions = 10`). Terminal 2 is `docker compose exec db psql -U hotel -d hotel`, Terminal 3 is `docker compose exec payments psql -U hotel -d payments`.

## One after the other (Step 2)

Omar books R8 for the night of 24 December: booking R901 and a deposit of 120 EUR.

| Moment | Hotel database | Payments database |
|--------|----------------|-------------------|
| Both pieces of work done | R901 written (`INSERT 0 1`), not committed | 120 taken from Omar (`UPDATE 1`), payment written (`INSERT 0 1`), not committed |
| The hotel database commits | `COMMIT`: R901 committed, everybody can see it | still not committed |
| The app dies before the second COMMIT (`\q` in Terminal 3) | R901 `Confirmed` | the transaction is rolled back: `payments_for_r901 = 0`, Omar still has 500.00 |

A booking with no payment. Nothing anywhere records that the two belonged together, so nothing will ever finish the second half. The only repair is by hand - `DELETE FROM reservations WHERE id = 'R901'` (`DELETE 1` here) - and only if somebody notices.

## Promises first (Step 2)

The same booking, R902, with `PREPARE TRANSACTION` instead of `COMMIT`.

| Moment | Hotel database | Payments database |
|--------|----------------|-------------------|
| Both prepared | `booking-R902` (owner hotel): nobody can see it, `r902_visible = 0` | `payment-R902` (owner hotel): Omar still shows 500.00 |
| Both psql sessions closed (`\q`), then opened again | still listed in `pg_prepared_xacts` | still listed in `pg_prepared_xacts` |
| Decision written | decisions: R902 commit | - |
| COMMIT PREPARED on both | R902 Confirmed | payment R902 120.00, Omar has 380.00 |
| Afterwards | `still_prepared = 0` | `still_prepared = 0` |

The promises outlived the sessions that made them. Whoever comes back - you, or a restarted coordinator - can finish the job, because each side is still holding its half.

## The coordinator killed between the phases (Step 5)

Before it, Step 3 had booked R101 (Nora, R8, 201), refused Ali (402), answered 503 in 2.09 s with the payments database stopped, and booked R104 (Maya, R8, 201) after it was started again. Maya had 260.00.

**What was left.** The app was started with `HOTEL_CRASH_BETWEEN_PHASES=1` and Maya booked R7 for 12-14 November (docs/requests/maya-r7.json). curl.exe printed `curl: (56) Recv failure: Connection was reset`, and the app's last line was:

```
HOTEL_CRASH_BETWEEN_PHASES: booking-R105 and payment-R105 are prepared and the decision is written; stopping before either database is told.
```

| | Hotel database | Payments database |
|---|---|---|
| `pg_prepared_xacts` | `booking-R105` (hotel) | `payment-R105` (payments) |
| decisions | R101, R104, R105, R902: all `commit` | - |
| What others see | R7 not booked for 12-14 November | Maya's balance 260.00: the 240 is neither taken nor free |

**Who waited, and on what.** With the app restarted normally, Omar booked R7 for 13-15 November (docs/requests/omar-r7.json). The pre-check found no committed booking (Maya's is only promised), his deposit was taken in his own payments transaction, and his INSERT then waited on Maya's promised row. curl.exe printed nothing at all. In the hotel database:

```
 pid | state  | wait_event_type |  wait_event   | blocked_by
-----+--------+-----------------+---------------+------------
 184 | active | Lock            | transactionid | {0}
```

Blocked by `{0}`: no process, a promise. In the payments database Omar's own session sat `idle in transaction` after its `INSERT INTO payments`, holding his uncommitted 240 while the request waited on the hotel side.

**The locks nobody holds** (`SELECT locktype, relation::regclass AS on_table, mode, pid FROM pg_locks WHERE pid IS NULL ORDER BY locktype, on_table;`):

| Database | Locks with no pid |
|---|---|
| Hotel | reservations AccessShareLock, reservations RowExclusiveLock, reservations_pkey AccessShareLock, reservations_no_overlap AccessShareLock, reservation_ids RowExclusiveLock, transactionid ExclusiveLock (6 rows) |
| Payments | accounts RowExclusiveLock, accounts_pkey RowExclusiveLock, payments RowExclusiveLock, transactionid ExclusiveLock (4 rows) |

Nothing timed out and nothing logged an error: R7 for those nights, and Maya's 240, stayed locked until a person acted.

**How it was finished.** The decisions table said `R105 | commit`, so both promises were committed - never the other way round:

1. Terminal 2: `COMMIT PREPARED 'booking-R105';` -> `COMMIT PREPARED`.
2. Omar's curl answered at once: `HTTP/1.1 409 Conflict`, `{"title":"Unavailable","status":409,"detail":"The room is booked for at least one night of this stay."}`. It had waited 29.9 s in all - exactly as long as it took to read the decision and commit; there is no timeout on that wait. His deposit was rolled back with his booking: Omar still has 380.00.
3. Terminal 3: `COMMIT PREPARED 'payment-R105';` -> `COMMIT PREPARED`.

Afterwards R7 has one reservation, `R105 | Maya | R7 | 2026-11-12 | 2026-11-14 | Confirmed`; Maya has 20.00, Omar 380.00; the payments table holds R101, R104, R105 (240.00 each) and R902 (120.00); `still_prepared = 0` on both databases.

The rule a recovery job would follow, done here by hand: list every promise (`SELECT gid FROM pg_prepared_xacts` on both databases), look up its reservation in the decisions table, and finish it that way - `commit` means `COMMIT PREPARED` on both; no row, or `abort`, means `ROLLBACK PREPARED` on both. This app does not do it by itself on start-up (ADR-007).
