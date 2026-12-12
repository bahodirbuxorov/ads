# The confirmation that was owed

Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, PostgreSQL 18 on 5432 / replica 5433 / payments 5434, Redis 8.12 cache on 6379, broker `redis:8` on 6380). The databases were recreated with `docker compose down -v` before Step 1, so Maya's booking is R101.

## Step 1: P12b's app, killed after the commit

- P12b's app, unchanged, started with `HOTEL_EMAIL_SECONDS=10`. Maya booked R7, 12-14 November: `201`, `{"id":"R101","status":"Confirmed","notificationFailed":false}`. `/stats` right after: `notificationsAccepted 1, notificationsCompleted 0, notificationsQueued 0` - the email was with the worker, in its ten seconds.
- 1.7 s after the booking the app was killed with `Stop-Process -Id (Get-NetTCPConnection -LocalPort 5080 -State Listen).OwningProcess -Force`. Its log ends at the second `GET /stats`: no "Draining the notification queue..." line, because no code runs on the way out.
- Started again normally: `/stats` all 0, `GET /reservations/R101` 200 from the replica, Confirmed. Eleven seconds later `/stats` still said accepted 0, completed 0. psql: R101 Maya R7 2026-11-12 to 2026-11-14 Confirmed; the payments database: maya@example.com 260.00.
- Nothing anywhere recorded that an email was owed: no table, no log line, no process. The queue lived only in the app's memory, and the booking and the deposit committed without it.

## Step 2: the outbox

Before: `docker compose down -v`, then `docker compose up -d --wait`, so init.sql created `outbox` (ids from 9001) and `emails`. Checks: `python -m unittest` 34 tests OK, "Contracts: 3 kept, 0 broken." (37 green). The three outbox tests were written with the code, not before it, so they passed on their first run.

- With the broker stopped (`docker compose stop broker`), Maya's booking still answered `201 R101`. psql: `9001 | BookingConfirmed | R101 | f`, emails 0. The app said once, and only once: "Email service: the broker did not answer - trying again every second." and, when it found note 9001 it could not publish, "Relay: the broker did not answer - trying again every second."
- `docker compose start broker`: within four seconds "Email service: reading again.", "Relay: publishing again.", "Email for R101 sent (note 9001)." The row became `sent = t`; emails held `9001 | R101`.
- With `HOTEL_CRASH_BEFORE_MARK=1` Nora booked R7, 20-22 November: `201 R102`, then the app's last line was "HOTEL_CRASH_BEFORE_MARK: note 9002 is published and not marked sent - stopping now." psql: 9002 `sent = f`; `XLEN notes` 2; emails still only 9001 (the email service had not read 9002 before the process died).
- Started normally: "Email for R102 sent (note 9002)." then "Note 9002 again: already handled, no second email." Outbox 9001 t, 9002 t; emails 9001 R101 and 9002 R102, once each; `XLEN notes` 3 - `XRANGE notes - +` shows note 9002 in two entries (1797074349867-0 and 1797074358704-0); `XPENDING notes email` 0.
- Publish first, then mark: a crash can repeat a note, never lose it. The email service's table of handled notes is what makes the repeat harmless - one delivery too many, one email.
- And the email service killed mid-burst (`tools/burst.py`, `HOTEL_EMAIL_SECONDS=1`, 30 bookings all 201 in 1.0 s): the app was killed 3 s later with 11 of the 30 emails recorded and 5 notes handed over but unacknowledged (`XPENDING` 5). After the restart all 33 notes in the database had exactly one emails row and `XPENDING` was 0: the unacknowledged notes were handed back, and none had been recorded, so each was simply sent. The confirmation survived the kill.
