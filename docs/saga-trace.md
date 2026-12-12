# The booking as a saga

Observed on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in `.venv`, PostgreSQL 18 on 5432 / replica 5433 / the card company on 5434, Redis 8.12 cache on 6379, broker `redis:8` on 6380). The databases were recreated with `docker compose down -v` before Step 3 and again before Step 4, so the ids match the sheet.

## Step 3: hold, charge, confirm

Checks: `python -m unittest` 37 tests OK, "Contracts: 3 kept, 0 broken." (40 green) - the two two-phase-commit tests deleted with `api_commit.py`. The five saga tests were written after the saga file, so they passed on their first run.

| Booking | What happened | saga_runs | Card company |
|---|---|---|---|
| R101, Maya, R7 | 201 | done, Booked | c-R101 charge 240.00 |
| R102, Ali, R7 | 402 DepositDeclined: 100 on his card | compensated, DepositDeclined | c-R102 declined 0.00 |

Ali's reservation is Cancelled, written in the same transaction as the decision - the room did not wait. Balances: ali 100.00, maya 260.00. Note 9001 for R101 was in the outbox, `sent = t`, and the app printed "Email for R101 sent (note 9001)."

The same app, keys and cancel against PostgreSQL (the P12b gap: a success without a deposit):
- `Idempotency-Key: k-7f3a` with maya-r8.json twice: 201 R103 both times, one charge c-R103. The same key with nora-r8.json: 422 IdempotencyKeyReused.
- `Idempotency-Key: k-ali` with ali-r7.json twice: 402 both times, two runs (R104, R105) compensated with declined records: a refusal frees its key (`release_for`), so the repeat is a new attempt.
- `DELETE /reservations/R103`: 204, then 404 NotFound; R103 Cancelled in psql; c-R103 stays charged (a cancel keeps the deposit). k-7f3a sent again afterwards still answered 201 R103 "Confirmed" - P11's rule, the repeat is not the current state.

## Step 4: a later step refused

Checks: 38 tests OK and "Contracts: 3 kept, 0 broken." (41 green) after the repeat test.

- Nora booked R8, 20-22 November, with `HOTEL_CRASH_AFTER_CHARGE=1`. curl.exe: "curl: (56) Recv failure: Connection was reset"; the app's last line: "HOTEL_CRASH_AFTER_CHARGE: c-R103 is charged and the run still says room_reserved - stopping now." psql: run R103 `room_reserved`, c-R103, no outcome; R103 R8 2026-11-20 to 2026-11-22 Pending; the card company: c-R103 charge 240.00.
- While the app was down, R103 held R8: the overlapping `INSERT ... ('R999', 'Omar', ..., 'R8', '2026-11-21', '2026-11-23', 'Confirmed')` typed in psql was refused: "conflicting key value violates exclusion constraint "reservations_no_overlap"".
- `UPDATE rooms SET in_service = false WHERE number = 'R8'` and `UPDATE accounts SET closed = true WHERE guest_email = 'nora@example.com'` (both "UPDATE 1"); app started normally. Its first line: "Recovery: R103 was room_reserved, now stuck." The charge was asked again under c-R103 and answered from the card company's record - still one row, c-R103 charge 240.00. R103 Cancelled; run `stuck | RoomWithdrawn | refund r-R103 refused: the card is closed`; Nora 260.00, closed.
- The in-tray (`SELECT reservation_id, state, outcome, note FROM saga_runs WHERE state NOT IN ('done', 'compensated')`) lists R103 alone. Nora is owed 240 EUR, and nothing automatic will pay it: a person has to reach her and pay it some other way (a bank transfer, a new card), then close the run by hand.
- The same with Maya's open card: R8 back in service, maya-r8.json booked with the crash switch (c-R104 charged, Maya 20.00), R8 out of service again, app started: "Recovery: R104 was room_reserved, now compensated." The card company: c-R104 charge 240.00 and r-R104 refund 240.00; Maya 260.00.
- Not in the sheet, the 503: with the payments service stopped, Omar booked R7 16-18 November: `503 DepositUnconfirmed` after 6.1 s in all (the charge and then the refund that voids it each failed to connect, with a 2 s connect timeout; how the 6.1 s split between them was not measured); run R105 `compensating`, R105 Cancelled at once. Payments started, app restarted: "Recovery: R105 was compensating, now compensated." The card company holds `c-R105 void 0.00` - the charge id can never be taken now - and Omar still has 500.00.

The money, before the Step 5 wipe: ali 100.00 (nothing moved), maya 260.00 (500 - 240 R101 - 240 R104 + 240 r-R104), nora 260.00 (500 - 240 R103: owed, stuck), omar 500.00. Outbox: 0 unsent; note 9001 in emails once. `pg_prepared_xacts`: 0 rows on both databases.
