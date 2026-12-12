# ADR-004: Send confirmation emails from a bounded queue

- Status: accepted
- Date: 2026-12-12
- Supersedes: nothing. Extends ADR-003 (the booking rule in the database).

## Context

Sending the confirmation email inside the booking request made a booking that does under a
millisecond of in-process work take a full second (`docs/queue-trace.md`, measured on this machine:
one booking 1.01 s, thirty bookings 30.5 s with a one-second sender). The guest waits for a mail
server for no reason: the room is already theirs the moment the reservation is committed, and the
email tells them something the 201 response has already told them. A mail server that is down
rather than slow would make a booking that succeeded look like one that failed.

Taking it out of the request needs somewhere to put it, and the obvious first answer - an
unbounded queue - trades a slow request for an unbounded memory leak. A burst of 30 bookings left
29 jobs in memory; a burst of 30,000 would leave 30,000, and the process would eventually die
taking the bookings with it.

## Decision

Send confirmations from a **bounded in-memory queue** drained by a background worker
(`QueuedNotificationSender` in `hotel_booking/notifications/internal.py`, wired in `main.py`).

- The queue holds 10 jobs (`HOTEL_QUEUE_CAPACITY`) and there is 1 worker (`HOTEL_WORKERS`).
- When the queue is full a job is **refused and counted** (`put_nowait`, catching `queue.Full`),
  not waited for. The booking still succeeds: a confirmation is not a booking.
- Four counters are published through the Notifications contract (`NotificationCounts`) on
  `GET /stats`: `notificationsAccepted`, `notificationsRejected`, `notificationsCompleted` and
  `notificationsQueued`, with the invariant `accepted = completed + queued` once nothing is in flight.
- Stopping the app drains the queue before the worker stops (`close(drain=True)` in `main.py`).
- `BookingService` does not change: the queued sender keeps the `NotificationSender` promise.

The concurrency model is **one bounded queue with a worker** - the simplest thing that has a
limit, for work the request causes but does not own, with one stage, no one waiting for it, and no
shared state beyond the queue itself. The alternatives below are all reasonable and all bigger or
the wrong shape.

## Alternatives considered

**No queue: keep sending inside the request.** Simplest, and already rejected by the measurement:
every guest waits a second for a mail server, and a mail server outage becomes a booking outage.

**An unbounded queue.** One argument shorter than a bounded one, and it has no answer to "what
happens when the consumer is slower than the producer for long enough". The answer is always the
same: memory grows until the process dies. Rejected: a queue without a limit means the limit is
the machine, chosen by accident.

**An actor per room.** One mailbox per room, messages processed one at a time. It would also
serialise a room's bookings. Rejected: it moves the booking rule out of the database, which ADR-003
just decided against, and it is a much larger change than sending an email needs.

**A reactive pipeline.** Backpressure is built into the protocol rather than bolted on, and it
composes well when there are many stages. Rejected for now: there is only one stage, and that is a
lot of machinery for one email.

**Fork-join / parallel streams.** Wrong shape. Fork-join splits one piece of work into independent
parts and waits for all of them; the email is not part of the booking and nobody waits for it.

**Structured concurrency.** The right default for work a request genuinely owns, because the task
cannot outlive the scope that started it. That is exactly why it does not fit here: the whole point
is that the email outlives the request.

**Software transactional memory.** Solves a different problem - composing in-memory state changes
without locks. There is no shared state to compose here; the queue is the only shared thing and it
is already thread-safe.

## Consequences

- A booking now answers in milliseconds (about 20 ms over HTTP here, 0.04 ms in-process) and no
  longer depends on the mail server being up.
- **Under a burst, some guests get a room and no email.** Measured: 30 bookings, all 201, 19
  confirmations refused. That is a counted, visible number (`notificationsRejected`), not a silent
  delay, but it is a real cost paid by real guests.
- **The queue is in memory. A clean shutdown drains it; `kill -9`, a crash or a power cut loses it,
  and nothing records what was lost** - the reservations survive in PostgreSQL, the owed emails do not.
- The counters are the monitoring. A rejected count that is not zero in normal running means the
  bound, the worker count or the sender is wrong.
- The drain has no time limit; a shutdown while the queue keeps filling could hang. Acceptable for
  one worker and ten jobs (at most about 11 s with a one-second sender), not beyond.
- The booking and the confirmation now succeed and fail independently, which is what makes the
  first consequence possible and the second and third tolerable.

## When to revisit

- When a lost confirmation stops being acceptable. That is the transactional outbox (the job
  written in the same transaction as the booking), and P17 builds it.
- When `notificationsRejected` is regularly above zero: the bound, the worker count or the sender
  is wrong, and `notificationsQueued` says which.
- When a second kind of background job appears. Two queues with hand-rolled workers is the point at
  which a real job runner starts being cheaper than maintaining our own.
