# ADR-007: a booking and its deposit commit together, with two-phase commit

## Status

Superseded by ADR-008 (P12c). Accepted in P12b; from P12c the deposit is taken by a card company that does not speak `PREPARE TRANSACTION` - see docs/adr-008-sagas-and-one-database.md.

## Context

From P12b a booking takes a deposit of 120 EUR a night from the guest's account. The accounts are in a second PostgreSQL - the payments database, port 5434 - which commits on its own. Committing the two one after the other leaves a moment in which half the job is done: in Step 2 (docs/two-databases.md) the hotel database committed booking R901, the app died before the payments COMMIT, and the payments database rolled the deposit back - R901 Confirmed, no payment, Omar still 500.00, and nothing anywhere recorded that the two belonged together. Only a hand-typed `DELETE` repaired it.

## Decision

- The app is the coordinator (`hotel_booking/api_commit.py`, wired in `main.py`; both removed in P12c). A booking that took a deposit is committed with two-phase commit, in this order:
  1. The work: the deposit in the request's payments transaction (a conditional `UPDATE accounts` and the `payments` row), then the booking in the request's hotel transaction. Neither is committed.
  2. Phase one: `PREPARE TRANSACTION 'booking-R<n>'` on the hotel database, then `PREPARE TRANSACTION 'payment-R<n>'` on payments.
  3. The decision: `INSERT INTO decisions (reservation_id, decision) VALUES ('R<n>', 'commit')` in the hotel database, in its own transaction on the coordinator's own pool, committed before anybody is told.
  4. Phase two: `COMMIT PREPARED` on the hotel database, then on payments, from the coordinator's own small pools (COMMIT PREPARED may not run inside a transaction, and must never wait for a connection a request holds).
- A no from either side means abort and nothing is booked: a declined deposit answers 402 DepositDeclined before anybody is asked to promise; a payments database that does not answer within the 2-second connect timeout answers 503 NotBooked; a PREPARE that fails writes `abort` and rolls back every promise that was asked for, and answers 503 NotBooked.
- Once the decision is written, nothing is undone. A COMMIT PREPARED that fails is printed as "Not finished" and finished later, by hand - never rolled back - and the guest is still told 201. If the decision itself cannot be written, both stay prepared and the request answers 500: a person decides.
- A request that took no deposit (a cancel, a retry answered from its Idempotency-Key, a refused booking) commits - or rolls back - on the hotel database alone.
- `max_prepared_transactions` is 10 on the hotel database, its replica (it must allow at least as many as the primary, or it stops replaying) and the payments database.
- The deposit is not given back when a guest cancels.

## Consequences

- No booking without its payment and no payment without its booking, through a crash: in Step 5 the coordinator was killed between the phases and booking-R105 and payment-R105 were both still there to finish.
- Every booking writes to disk five times instead of two: 5.7 ms more at the median on this laptop (5.1 ms one after the other against 10.8 ms with two-phase commit, docs/two-phase-cost.md), and a network round trip more per write if the databases were apart.
- The locks are held for the whole exchange: while a booking is prepared, nobody can book that room for those nights and nobody can spend that guest's money.
- If the app dies between the phases, those rows stay locked - with no error and no timeout - until somebody finishes them from the decisions table. In Step 5 Omar's booking for R7 waited 29.9 s on a lock held by `{0}` (no process) until R105 was committed by hand, then answered 409. There is no automatic recovery: somebody has to watch `pg_prepared_xacts` on both databases and finish every promise the way the decisions table says (`commit` -> COMMIT PREPARED on both; no row or `abort` -> ROLLBACK PREPARED on both).
- A prepared transaction also uses one of the ten slots on each server; ten stuck promises would refuse every further booking with 503.
- The confirmation email is queued before the commit, so a booking aborted at its last step can still have sent one. P12c's outbox fixes that.
- It works only because both databases are ours. A card company's system does not speak `PREPARE TRANSACTION`; for that, the answer is a saga (L06.4, P12c).

## Rejected

- One after the other: the half-finished booking of Step 2 (R901 booked, nobody paid). No ordering of the two COMMITs removes the gap between them.
- One database for both: the cheapest correct answer, and the right one if the hotel could keep the money in its own database. Here the payments database stands for a separate system.
- A saga - commit each step, and undo by compensation when a later one fails: no locks held across two systems, but the half-finished states are visible to others, and an undo can itself fail. L06.4, built in P12c.
- Automatic recovery on start-up: the right thing in production, but not built in this practice; the decisions table and docs/two-databases.md are the manual procedure.
