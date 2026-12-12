# The confirmation email, taken out of the request

P10. Every number below was measured on this machine on 2026-12-12 (Windows 11, Python 3.14.3 in
`.venv`, Uvicorn 0.54.0, PostgreSQL 18 and Redis 8.12 (`redis:8-alpine`) in Docker), with the app
started with `HOTEL_EMAIL_SECONDS=1` and `python tools/burst.py` in a second terminal. The burst
books R7 and R8 for one night each, 1 to 15 December, so no booking is refused by the booking rule.
Between runs the app was stopped and the 30 burst rows were deleted
(`DELETE FROM reservations WHERE guest_name LIKE 'Guest%' AND check_in BETWEEN '2026-12-01' AND '2026-12-15'`),
so every run starts with an empty December and counters at zero.

## What the email was costing the guest

The email sender called inside the request (`BookingService` given the `EmailNotificationSender`
directly, no queue):

```text
Sending 30 bookings, one after another...

Accepted: 30
Rejected: 0
Slowest booking: 1.05 s
Total: 30.5 s

GET /stats
{"searches":0,"databaseQueries":90,"cacheHits":0,"cacheMisses":0}
```

One booking, driven in-process (in-memory store, same one-second sender):

```text
BookingService.reserve(Maya, R7, 1-2 December)
  Accepted in 1.01 s
```

Thirty seconds to do about thirty bookings' worth of database work (90 queries). Every guest waited
a full second for a room that was already theirs once the reservation committed.

## With a queue in front of the sender

The same one-second sender, wrapped in `QueuedNotificationSender` (capacity 10, one worker):

```text
BookingService.reserve(Maya, R7, 1-2 December)     (in-process)
  Accepted in 0.04 ms
  completed=0  queued=1

POST /reservations (Maya, R7, 1-2 December) over HTTP
201 {"id":"R146","status":"Confirmed","notificationFailed":false} in 20 ms
GET /stats {"searches":0,"databaseQueries":3,"cacheHits":0,"cacheMisses":0,"notificationsAccepted":1,"notificationsRejected":0,"notificationsCompleted":0,"notificationsQueued":0}
```

`queued` is 0 and `completed` 0 in the HTTP reading because the worker had already taken the job
and was part-way through its one-second send: it was in flight. The request no longer waits for it.
The same booking with `curl.exe` (`-w "%{http_code} in %{time_total} s"`), on a fresh app:

```text
{"id":"R238","status":"Confirmed","notificationFailed":false}
201 in 0.015450 s
```

## Why an unbounded queue is not the answer

`HOTEL_QUEUE_CAPACITY=10000`:

```text
Sending 30 bookings, one after another...

Accepted: 30
Rejected: 0
Slowest booking: 47 ms
Total: 0.3 s

GET /stats
{"searches":0,"databaseQueries":90,"cacheHits":0,"cacheMisses":0,"notificationsAccepted":30,"notificationsRejected":0,"notificationsCompleted":0,"notificationsQueued":29}
```

accepted 30, rejected 0, queued 29. Every guest was answered at once, and 29 emails sat in memory
waiting for a worker that sends one a second (stopping this app took 30.2 s, because the drain sent
all 30).

With a burst of thirty thousand, nothing would have refused anything: thirty thousand jobs would sit
in memory for over eight hours of sending, and a big enough burst would run the process out of
memory and take the bookings down with the emails.

## With a bound, and counted rejections

Default capacity 10, one worker:

```text
Sending 30 bookings, one after another...

Accepted: 30
Rejected: 0
Slowest booking: 49 ms
Total: 0.3 s

GET /stats
{"searches":0,"databaseQueries":90,"cacheHits":0,"cacheMisses":0,"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":0,"notificationsQueued":10}
GET /stats, eleven seconds later
{"searches":0,"databaseQueries":90,"cacheHits":0,"cacheMisses":0,"notificationsAccepted":11,"notificationsRejected":19,"notificationsCompleted":11,"notificationsQueued":0}
```

- All 30 bookings got 201: a refused email is not a refused room.
- accepted 11 + rejected 19 = 30; queued 10, never above the bound.
- Eleven seconds later accepted 11 = completed 11 + queued 0: everything the queue took, it finished.
- The split was 11/19 over HTTP (the worker took one job during the 0.3 s burst and freed a slot).
  Driven in-process the burst is over before the worker moves: measured here,
  `NotificationCounts(accepted=10, rejected=20, completed=0, queued=10)`. The unit test
  asserts the invariants, not either number.

`notificationsRejected` above zero in normal running means the bound, the worker count or the
sender is wrong (queued says which); it should only climb under a genuine burst.

## What stopping the app does

Burst with capacity 10, then the app stopped straight away (Ctrl+C path: Uvicorn shuts down, then
the `finally` in `main.py` drains the queue). Terminal 1 printed:

```text
INFO:     Shutting down
INFO:     Waiting for application shutdown.
INFO:     Application shutdown complete.
INFO:     Finished server process [3812]
Draining the notification queue...
Notification worker stopped. NotificationCounts(accepted=11, rejected=19, completed=11, queued=0)
```

The stop took 11.0 s: the drain sent the ten queued emails and the one in flight. (On this
machine the stop was sent from a script as CTRL_BREAK to a new process group and turned into the
SIGINT/KeyboardInterrupt that a Ctrl+C in the terminal produces; a bare CTRL_BREAK, like a kill,
ends the process without running the `finally`.)

The same thing in-process, ten confirmations accepted, a 0.2 s sender, stopped after three were sent:

```text
Stopping with 10 accepted and 3 sent so far (drain=True, sender 0.2 s)...
close() took 1.46 s
accepted=10  completed=10  queued=0
accepted == completed + queued: True

Stopping with 10 accepted and 3 sent so far (drain=False, sender 0.2 s)...
close() took 0.20 s
accepted=10  completed=4  queued=6
accepted == completed + queued: True
```

Without the drain the invariant still holds: nothing has been lost yet, the six are still counted as
queued. They are lost a moment later when the process exits, and at that moment no counter changes
and no line is logged.

## What this design still loses

The queue lives in the process's memory; the reservation lives in PostgreSQL. A polite stop (Ctrl+C,
a normal deploy) drains the queue and owes nobody an email. `kill -9`, a crashed container or a
power cut loses every queued confirmation, while every reservation survives, and nothing records
how many guests were owed an email. The drain also has no time limit: a queue that keeps being
filled during shutdown would never empty. Under a burst, the bound refuses confirmations on purpose:
those guests have a room and no email, counted in `notificationsRejected` and nowhere else.

The honest fix is a transactional outbox: write the confirmation job into the database in the same
transaction as the booking, so the two are saved or lost together, and send from there. P17 builds
it. Until then the bound and the four counters make the loss visible instead of invisible, and that
is all they buy.
