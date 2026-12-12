# ADR-008: which of the hotel's jobs are sagas, and which stay inside one database

## Status

Accepted - P12c. Supersedes ADR-007.

## Context

From P12c the guests' money is with a card company: another company's system, which commits every charge and refund at once and offers exactly two calls, each carrying a request id the hotel makes. It will never hold a transaction open for the hotel, so ADR-007's two-phase commit cannot include it - P12b proved two-phase commit works, but only between databases the hotel owns.

Step 1 (docs/outbox-trace.md) also lost a confirmation email for good: P12b's app was killed 1.7 s after booking R101 committed, while the email sat in the queue in memory. After the restart R101 was Confirmed, Maya had 260.00, `/stats` said 0 everywhere, and nothing anywhere knew an email was owed.

And the front desk's tablet keeps its own copy of a booking when the Wi-Fi drops: two edits of one special request can be made without seeing each other, and nothing told an out-of-date edit from a real clash.

## Decision

| Job | Decided | How |
|---|---|---|
| A room is never sold twice | Inside one database | The exclusion constraint `reservations_no_overlap`. A Pending reservation holds the room too. |
| A booking and its deposit | A saga | Hold (Pending), charge `c-R<n>` at the card company, confirm; progress in `saga_runs`. |
| The confirmation email | The outbox | A row in the confirmation's own transaction; relay, broker (a Redis stream), email service. |
| A cancel | Inside one database | The status changes; the deposit is not given back (ADR-007's rule, kept). |
| The guest's special request | Version vectors | One counter per machine; a clash is kept, never decided by a clock. |

- The saga is orchestrated by the app (`hotel_booking/api_saga.py`). Each step commits on its own system at once, and its state is written in the same hotel transaction as the step's own change, compare-and-set first (`UPDATE saga_runs ... WHERE state = :from_state`; 0 rows and the step stops). A request id is made once per step and sent unchanged on every retry; the card company answers a request id it has seen from its own record. Step 4 showed it: after the crash the charge was sent again under c-R103 and the card company still had one row.
- When a later step is refused, the transaction that decides "not booked" also lets the room go and frees the Idempotency-Key. Only the money waits: the refund `r-R<n>` follows, and the run ends `compensated`, or `stuck` when the card company refuses it.
- A run nobody is driving - `stuck`, or left halfway - is listed by one query, the in-tray, which somebody reads every day: `SELECT * FROM saga_runs WHERE state NOT IN ('done', 'compensated')`.
- When the app starts, before it takes a request, it drives every unfinished run on from its state ("Recovery: R103 was room_reserved, now stuck.").
- The relay publishes a note before it marks it sent; the email service skips a note id it has recorded. Every note is recorded once, by its id, although one may be delivered twice (Step 2: note 9002 twice in the stream, one email). The email itself goes out twice only if its record does not commit after it was sent - the service stops, or the database fails, in between.
- A special-request edit carries the version it was based on, in the body. The app compares it with the stored version counter by counter under `FOR UPDATE`: the same or newer is stored and counted as machine A; older is refused (409 VersionStale); neither is a clash, kept in `clashes` for the front desk (409 EditClash).

## Consequences

- A booking is visibly half-made while its saga runs: Pending in the database, and held. Every query that asks "is this room free?" has to count Pending - the database does not know what it means.
- A guest's statement can show a charge and a refund for a booking that was never confirmed (R104 in Step 4: c-R104 charge 240, r-R104 refund 240).
- A stuck run needs a person: the money is owed and nothing automatic will pay it (R103: Nora is owed 240).
- Recovery happens only when the app starts, however long it was down; a refund the card company could not be reached for waits until then. A real orchestrator would also retry on a timer.
- A booking now costs three hotel transactions and one or two calls to the card company instead of one transaction; with the card company stopped, the guest waited 6.1 s for 503 DepositUnconfirmed (Step 4: a failed charge, then a failed refund, each with a 2 s connect timeout; the split was not measured), and the charge id is voided so it can never be taken later.
- The outbox and emails tables grow with every booking, and nothing here deletes from them. An emails row must outlive every repeat of its note: delete it too early and the duplicate emails come back.
- The broker is a second Redis written to disk on every note (`appendfsync always`): a booking's email can wait for it, the booking does not. With the broker stopped, bookings still answered 201 and the notes waited in the outbox.
- HOTEL_QUEUE_CAPACITY and HOTEL_WORKERS are no longer read: the queue in memory they sized is gone. The four notification counters on GET /stats stay 0.
- The unit of work for a cancel or an edit commits when its work returns, whatever the status code, and rolls back only on an exception: every refusal has written nothing, and a 409 EditClash must keep the clash it recorded.
- Contract 1.6.0 changes what clients see: a repeat sent while its booking is still being made answers 409 BookingInProgress, where P11 waited and answered 201; 402, 409 and 503 leave a Cancelled reservation; 409 and 503 can leave a charge and a refund; Cancelled also means never confirmed; notificationFailed is always false.

## Rejected

- Two-phase commit with the card company: it does not speak `PREPARE TRANSACTION`, and would not let the hotel hold its locks if it did.
- A choreographed saga, each module reacting to the last one's event: nobody would own the question "is this booking finished?", and the hotel's booking is a process with a name and an in-tray.
- Keeping the confirmation in a queue in memory: an email is owed only as long as the process lives (Step 1).
- Marking a note sent before publishing it: a crash in between loses the email for ever; publishing first only repeats it, and a repeat is cheap to make harmless.
- Last-write-wins on the special request: a clock would keep one edit and drop the other without a word (docs/clash-report.md). An `If-Match` header with a single version number: it can only say "matches" or "does not" (412), while the tablet makes this a write with four answers, one of which records the edit.
