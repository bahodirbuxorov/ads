# How far behind the replica runs

Measured on this machine on 2026-12-12 (Windows 11, Docker Desktop), PostgreSQL 18 in Docker,
one replica on the same machine (`db` on 5432, `replica` on 5433). These are my numbers, not the
course laptop's.

| Moment | replay_lag | bytes_behind |
| --- | --- | --- |
| Nothing happening | 1 ms | 0 |
| Straight after inserting 200 000 rows | 252 ms (mid-replay) | 26 957 280 |
| One second later | 118 ms | 0 |

Three bursts of 200 000 rows, `replay_lag` one second later (the time the replica took to have
the last row): 118, 130 and 151 ms.

| Run | Quiet replay_lag | Straight after: replay_lag | Straight after: bytes_behind | One second later: replay_lag | bytes_behind |
| --- | --- | --- | --- | --- | --- |
| 1 | 1.2 ms | 252 ms | 26 957 280 | 118 ms | 0 |
| 2 | 14.5 ms (left over from run 1) | 141 ms | 14 122 872 | 130 ms | 0 |
| 3 | 1.2 ms | 14.6 ms (old) | 29 772 912 | 151 ms | 0 |

Straight after the burst, replay_lag showed a figure that belonged to an earlier change: in run 3
it still showed 14.6 ms while 29.8 MB were not applied yet; in runs 1 and 2 it showed whatever the
replica had confirmed part-way through the burst. It is the lag of the last change the replica
confirmed, not of the change it is still applying. bytes_behind is the honest number at that moment.

Right after a large write I would trust `bytes_behind`: it is the distance between two positions
in the same log right now, while `replay_lag` only describes a change the replica has already
confirmed.

So a read sent to the replica within about 150 ms of a large write can miss it, and a read within
a millisecond or two of a single booking can too.

## When the replica stops (Step 5)

- Experiment 1 (asynchronous, as built): `docker compose stop replica` - the booking page for R101 answered 200 with `Hotel-Read-From: primary` (the app logged "The replica did not answer (...); reading from the primary."), and Nora's R7 booking answered 201 in 0.013 s. Bookings never needed the replica.
- Experiment 2 (`synchronous_standby_names = '*'`, `synchronous_commit = remote_apply`, `sync_state = sync`): with the replica running, Nora's R8 booking answered 201 in 0.014 s and R104 was on the replica straight away with no cookie. With the replica stopped, Ali's booking got no answer at all (curl `000 in 10.002836 s`); meanwhile the primary showed `SyncRep | active | COMMIT` and `count(*)` of Ali's bookings was 0. After `docker compose start replica` the count became 1 (R105) - a booking Ali was never told about. Then RESET, and `sync_state = async` again.

One single-row INSERT (autocommit) on the primary, psql `\timing`, six commits each, both servers on this machine:

| synchronous_commit | Time per commit |
| --- | --- |
| local (do not wait for the replica) | 1.3 - 1.9 ms |
| on (wait until the replica has it on disk) | 2.3 - 3.7 ms |
| remote_apply (wait until the replica has applied it) | 2.3 - 3.1 ms |
