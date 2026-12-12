"""P12c - Hotel booking: the P12b app with a transactional outbox, the booking as a saga with a card
company, and a special request that tells a stale copy from a real clash.

  python main.py             the HTTP API on http://localhost:5080 (HOTEL_PORT changes the port)
  python main.py --demo      the P06 demo, on lists in memory, booking through the saga
  python main.py --race      the P06 race, on lists in memory

HOTEL_SLOW_STEP makes every booking wait that many seconds between checking and saving, which is
what makes the race in tools/race_http.py happen on every run instead of now and then.
HOTEL_EMAIL_SECONDS makes the email service's sender as slow as a real mail server (P10).
P11: a POST /reservations with an Idempotency-Key header claims the key in the booking's first step.
P12: reads that may be a moment old go to the replica (HOTEL_REPLICA_PORT, default 5433), except for a
client that wrote in the last HOTEL_READ_YOUR_WRITES_SECONDS (default 5): its reads go to the primary.
P12c: the confirmation is a note in the outbox, carried by the relay to the broker (HOTEL_BROKER_PORT,
default 6380) and on to the email service; HOTEL_CRASH_BEFORE_MARK=1 stops the app after the relay
publishes a note and before it marks it sent. A booking is a saga: hold (Pending), charge 120 EUR a
night at the card company (the payments database, HOTEL_PAYMENTS_PORT, default 5434), confirm;
HOTEL_CRASH_AFTER_CHARGE=1 stops the app right after the card company says Charged. At start, before
it takes a request, the app drives every unfinished saga on from what saga_runs says.
HOTEL_QUEUE_CAPACITY and HOTEL_WORKERS are no longer read: the queue in memory is gone (ADR-008).
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable, TypeVar

import uvicorn
from fastapi.responses import Response
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from hotel_booking.api import CountingReservationStore, Stats, create_app
from hotel_booking.api_cache import AvailabilityCache, RedisKeyValueStore
from hotel_booking.api_reads import ReadAnswer, ReadFrom, ReadYourWrites
from hotel_booking.api_saga import BookingSaga, HotelWork, InMemorySagaLog, PostgresSagaLog, SagaAnswer
from hotel_booking.notifications import NotificationCounts
from hotel_booking.notifications.broker import RedisStreamBroker
from hotel_booking.notifications.email_service import EmailService
from hotel_booking.notifications.internal import EmailNotificationSender
from hotel_booking.notifications.outbox import OutboxNotificationSender, OutboxRelay
from hotel_booking.payments.internal import STARTING_BALANCES, InMemoryCardCompany, PostgresCardCompany
from hotel_booking.reservations import BookingService, DateRange, Guest, IdempotencyStore
from hotel_booking.reservations.internal import (InMemoryIdempotencyStore, InMemoryReservationStore,
                                                 PostgresIdempotencyStore, PostgresReservationStore)
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import (InMemoryFrontDesk, InMemoryRoomCatalog, PostgresFrontDesk,
                                          PostgresRoomCatalog)

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
MAYA = Guest("Maya", "maya@example.com")
OMAR = Guest("Omar", "omar@example.com")
NORA = Guest("Nora", "nora@example.com")

# The wiring: the only app code that imports the internal modules.
CATALOG = InMemoryRoomCatalog([R7, R8])

T = TypeVar("T")


def nov(check_in: int, check_out: int) -> DateRange:
    return DateRange(date(2026, 11, check_in), date(2026, 11, check_out))


def names(rooms: list[Room]) -> str:
    return ", ".join(room.number for room in rooms)


def said(answer: SagaAnswer) -> str:
    """One booking's answer, the way the P06 demo printed it."""
    if answer.outcome is not None:
        return f"{answer.outcome.value} {answer.reservation_id}"
    return answer.refused or "InProgress"


def in_memory_saga(service: BookingService) -> BookingSaga:
    """The saga on lists and dictionaries: one step is one call, with nothing to commit."""
    keys, runs = InMemoryIdempotencyStore(), InMemorySagaLog()
    return BookingSaga(lambda work: work(HotelWork(service, keys, runs)), InMemoryCardCompany(STARTING_BALANCES))


def run_demo() -> None:
    store = InMemoryReservationStore()
    email = EmailNotificationSender()
    service = BookingService(CATALOG.all(), store, InMemoryFrontDesk(), email)
    saga = in_memory_saga(service)

    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya books R7 12-14 Nov: {said(saga.book(MAYA, R7, nov(12, 14)))}")
    print(f"Omar books R7 13-15 Nov: {said(saga.book(OMAR, R7, nov(13, 15)))}")
    print(f"Nora books R7 14-16 Nov: {said(saga.book(NORA, R7, nov(14, 16)))}")
    print(f"Omar books R8 15-15 Nov: {said(saga.book(OMAR, R8, nov(15, 15)))}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya cancels R101: {service.cancel('R101')}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Confirmation emails sent: {email.sent}")


def run_race() -> None:
    store = InMemoryReservationStore()
    # Each request now spends half a second between checking and saving.
    service = BookingService(CATALOG.all(), store, InMemoryFrontDesk(), EmailNotificationSender(),
                             slow_step_seconds=0.5)
    saga = in_memory_saga(service)
    stay = nov(12, 14)
    results: dict[str, SagaAnswer] = {}

    print("Maya and Omar both book R7 for 12-14 Nov at the same moment...")
    maya_request = threading.Thread(target=lambda: results.update(Maya=saga.book(MAYA, R7, stay)))
    omar_request = threading.Thread(target=lambda: results.update(Omar=saga.book(OMAR, R7, stay)))
    maya_request.start()
    time.sleep(0.1)  # Omar clicks a moment after Maya
    omar_request.start()
    maya_request.join()
    omar_request.join()

    print(f"Maya: {said(results['Maya'])}")
    print(f"Omar: {said(results['Omar'])}")
    confirmed = store.count_confirmed(R7, stay)
    print(f"Confirmed reservations for R7 on 12-14 Nov: {confirmed}")
    print("Double booking! Both requests checked before either one saved."
          if confirmed > 1 else "Only one guest has R7.")


def new_broker() -> RedisStreamBroker:
    # No retries inside the Redis client, and two-second timeouts: a broker that is down shows up
    # in the relay's and the email service's own loops, which say so once and try every second.
    port = int(os.getenv("HOTEL_BROKER_PORT", "6380"))
    return RedisStreamBroker(lambda: Redis(host="localhost", port=port, decode_responses=True,
                                           retry=Retry(NoBackoff(), 0), socket_connect_timeout=2,
                                           socket_timeout=2))


def before_mark(note_id: int) -> None:
    # Step 2: the relay dies after the broker has the note and before the outbox says so.
    # os._exit stops the process at once, the way a crash does: nothing unwinds.
    if os.getenv("HOTEL_CRASH_BEFORE_MARK") == "1":
        print(f"HOTEL_CRASH_BEFORE_MARK: note {note_id} is published and not marked sent - stopping now.",
              flush=True)
        os._exit(1)


def after_charge(charge_request: str) -> None:
    # Step 4: the card company has taken the money, and the saga has not written it down yet.
    if os.getenv("HOTEL_CRASH_AFTER_CHARGE") == "1":
        print(f"HOTEL_CRASH_AFTER_CHARGE: {charge_request} is charged and the run still says room_reserved"
              " - stopping now.", flush=True)
        os._exit(1)


def run_api() -> None:
    # The wiring for the web app: PostgreSQL and Redis from docker-compose.yml
    # (HOTEL_DB_PORT and HOTEL_REDIS_PORT only if 5432 or 6379 is taken).
    engine = create_engine(f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_DB_PORT', '5432')}/hotel")
    rooms = PostgresRoomCatalog(engine).all()
    # P12: the same tables on the replica, through a second engine: one engine is one database.
    replica = create_engine(f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_REPLICA_PORT', '5433')}/hotel")
    # P12: how long a guest's own reads stay on the primary after she writes. It must be far longer
    # than the lag you measured in Step 2; HOTEL_READ_YOUR_WRITES_SECONDS changes it.
    own_writes = ReadYourWrites(lambda: datetime.now(timezone.utc),
                                timedelta(seconds=int(os.getenv("HOTEL_READ_YOUR_WRITES_SECONDS", "5"))))
    # P12c: the sender belongs to the email service now, not to the request: the request writes a
    # note. HOTEL_EMAIL_SECONDS makes it as slow as a real mail server (P10).
    email = EmailNotificationSender(send_seconds=float(os.getenv("HOTEL_EMAIL_SECONDS", "0")))
    stats = Stats()
    redis = Redis(host="localhost", port=int(os.getenv("HOTEL_REDIS_PORT", "6379")), decode_responses=True)
    redis.ping()  # stop here if Redis is not running
    cache = AvailabilityCache(RedisKeyValueStore(redis))
    # Step 1 of P09 widens the gap between the check and the save, so the race happens every run.
    slow_step = float(os.getenv("HOTEL_SLOW_STEP", "0"))

    # P12c Step 3: the card company's database. A stopped one must answer at once, so a booking is
    # refused in two seconds rather than hanging; pool_pre_ping connects afresh after a restart.
    card = PostgresCardCompany(create_engine(
        f"postgresql+psycopg://hotel:hotel@localhost:{os.getenv('HOTEL_PAYMENTS_PORT', '5434')}/payments",
        pool_pre_ping=True, connect_args={"connect_timeout": 2}))

    def service_on(session: Session, store: PostgresReservationStore) -> BookingService:
        return BookingService(rooms, CountingReservationStore(store, stats), PostgresFrontDesk(session),
                              OutboxNotificationSender(session), slow_step_seconds=slow_step)

    def hotel(work: Callable[[HotelWork], T]) -> T:
        # P12c: one step of the saga is one hotel transaction - the reservations, the keys and saga_runs
        # on one session. It commits when work returns; an exception rolls everything back.
        with Session(engine) as session, session.begin():
            store = PostgresReservationStore(session, rooms)
            done = work(HotelWork(service_on(session, store), PostgresIdempotencyStore(session),
                                  PostgresSagaLog(session)))
            store.save_changes()
            return done

    def rooms_changed() -> None:
        # P12c: the search cache must not decide a booking. A cache that cannot be reached is said once
        # per step and skipped: the answer it could not clear expires by itself within 30 seconds.
        try:
            cache.invalidate()
        except RedisError:
            print("Search cache: not cleared - a search can be up to 30 seconds old.", flush=True)

    saga = BookingSaga(hotel, card, after_charge, rooms_changed=rooms_changed)

    def unit_of_work(work: Callable[[BookingService, IdempotencyStore], Response]) -> Response:
        # One request that is not a booking - a cancel, a special-request edit: a fresh store over its
        # own session, counted for GET /stats, and what changed saved at the end. P11 made it one
        # transaction. P12c: it commits when work returns and rolls back if it raises, like a saga
        # step. A refusal (404, 409 VersionStale) has written nothing, and a 409 EditClash must keep
        # the clash it wrote - so the answer's status no longer decides. The card company is never
        # needed here: a cancel keeps the deposit.
        with Session(engine) as session, session.begin():
            store = PostgresReservationStore(session, rooms)
            answer = work(service_on(session, store), PostgresIdempotencyStore(session))
            store.save_changes()
            return answer

    # P12: one read, on the database the API asked for. No transaction is committed and nothing is
    # saved: a read changes nothing. If the replica fails to answer - stopped, restarting,
    # refusing connections - the read is asked again on the primary, which always has the answer, and
    # Hotel-Read-From says so.
    def reads(wanted: ReadFrom, work: Callable[[BookingService], Response]) -> ReadAnswer:
        if wanted == ReadFrom.REPLICA:
            try:
                return ReadAnswer(read_on(replica, work), ReadFrom.REPLICA)
            except OperationalError as error:
                # SQLAlchemy's OperationalError is what psycopg raises for a database that cannot be
                # reached or stops mid-query. Anything else is a bug and is not caught. psycopg's
                # message spans several lines, so it is folded into one.
                print(f"The replica did not answer ({' '.join(str(error.orig).split())}); reading from the primary.")
        return ReadAnswer(read_on(engine, work), ReadFrom.PRIMARY)

    def read_on(database: Engine, work: Callable[[BookingService], Response]) -> Response:
        # Closing the session ends the read's implicit transaction without saving anything.
        with Session(database) as session:
            return work(service_on(session, PostgresReservationStore(session, rooms)))

    # P12c Step 4: before the app takes a single request, every booking a crash left halfway is carried
    # on from what saga_runs says - the same code a request runs, so a resumed charge is the same charge.
    for reservation_id, found, ended in saga.resume_unfinished():
        print(f"Recovery: {reservation_id} was {found}, now {ended}.", flush=True)

    # P12c Step 2: the relay and the email service, each on its own connections - one to the hotel
    # database, one to the broker - so neither ever waits for a connection a request is holding.
    relay = OutboxRelay(create_engine(engine.url, pool_size=1, max_overflow=0, pool_pre_ping=True),
                        new_broker(), before_mark)
    emails = EmailService(create_engine(engine.url, pool_size=1, max_overflow=0, pool_pre_ping=True),
                          new_broker(), email)
    relay.start()
    emails.start()

    # Step 4 of P09 starts a second instance with HOTEL_PORT=5081, against the same database.
    try:
        # P12c: the queue in memory is gone, so its four counters on GET /stats stay 0.
        uvicorn.run(create_app(rooms, unit_of_work, reads, own_writes, stats, cache, saga,
                               lambda: NotificationCounts(0, 0, 0, 0)),
                    host="localhost", port=int(os.getenv("HOTEL_PORT", "5080")))
    finally:
        # Nothing to drain: every email still owed is a row in the outbox, or a note in the broker.
        relay.stop()
        emails.stop()


if __name__ == "__main__":
    if "--race" in sys.argv:
        run_race()
    elif "--demo" in sys.argv:
        run_demo()
    else:
        run_api()
