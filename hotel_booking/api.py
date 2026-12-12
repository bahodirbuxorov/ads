# hotel_booking/api.py
"""The HTTP API: three endpoints that turn HTTP requests into BookingService calls and back,
and GET /stats with what the searches cost and, from P10, what the notification queue is doing.

It lives outside the four modules and uses only their public contracts. main.py decides
which store the endpoints use, through unit_of_work.

P11: POST /reservations reads an optional Idempotency-Key header, and every handler hands its
answer back to the unit of work, which commits on a 2xx and rolls back otherwise.

P12: reads that may be a moment old - GET /reservations/{id} and a search that misses the cache - go
through reads(), to the database the read-your-writes router chooses. Writes keep the unit of work.

P12b: a booking takes a deposit, so it can also answer 402 DepositDeclined, and 503 NotBooked when the
payments database does not answer (or, from the unit of work, when the two databases cannot both promise).

P12c: POST /reservations runs the booking saga (api_saga.py) - hold, charge at the card company,
confirm - instead of one unit of work, and its answer comes from saga_runs: 201, 402 DepositDeclined,
409 Unavailable / RoomWithdrawn / BookingInProgress, 422 IdempotencyKeyReused or 503 DepositUnconfirmed.
PUT /reservations/{id}/special-request (Step 5) carries the version it was based on, and answers 200,
409 VersionStale or 409 EditClash.
"""
from __future__ import annotations

import hashlib
import re
import threading
from datetime import date
from pathlib import Path
from typing import Any, Callable

from fastapi import Body, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.api_reads import ReadWork, ReadYourWrites, answered
from hotel_booking.api_saga import BookingSaga, Outcome, SagaAnswer
from hotel_booking.notifications import NotificationCounts
from hotel_booking.reservations import (BookingService, DateRange, Guest, IdempotencyStore, Reservation, ReservationStore,
                                        SpecialRequestEdit, SpecialRequestState)
from hotel_booking.rooms import Room

# One request's work (P11): "unit_of_work(work)" calls work with a BookingService and the idempotency
# keys, both on one transaction, and returns work's answer. The unit of work saves what changed and
# commits when work returns, and rolls back if it raises. (P11 to P12b rolled back on any non-2xx; from
# P12c a booking no longer goes through here, every refusal left writes nothing, and a 409 EditClash
# must keep the clash it recorded.)
Work = Callable[[BookingService, IdempotencyStore], Response]
UnitOfWork = Callable[[Work], Response]

FIELDS = ("guestName", "guestEmail", "room", "checkIn", "checkOut")
BODY_DETAIL = "The body must be JSON with guestName, guestEmail, room, checkIn and checkOut."
DATE_DETAIL = "checkIn and checkOut must be dates such as 2026-11-12."
# P12c Step 5: the special request's limits, as db/init.sql's CHECK has them, and the largest counter
# a version may carry (the largest int every course language holds).
SPECIAL_REQUEST_LIMIT = 200
MAX_COUNTER = 2_147_483_647
EDIT_DETAIL = ("The body must be JSON with specialRequest (1 to 200 characters, or null for nothing) and basedOn "
               "(the version it was based on, such as {\"A\": 1}).")


class Stats:
    """The four counters of GET /stats. FastAPI runs requests on several threads at once,
    so a lock makes every += 1 exact."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = {"searches": 0, "databaseQueries": 0, "cacheHits": 0, "cacheMisses": 0}

    def add(self, name: str) -> None:
        with self._lock:
            self._counts[name] += 1

    def as_dict(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)


class CountingReservationStore:
    """Passes every call on to the real store and counts it: each call is one question to the database."""

    def __init__(self, store: ReservationStore, stats: Stats) -> None:
        self._store = store
        self._stats = stats

    def count(self) -> int:
        self._stats.add("databaseQueries")
        return self._store.count()

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        self._stats.add("databaseQueries")
        return self._store.has_overlap(room, stay)

    def next_reservation_id(self) -> str:
        self._stats.add("databaseQueries")
        return self._store.next_reservation_id()

    def save(self, reservation: Reservation) -> None:
        self._stats.add("databaseQueries")
        self._store.save(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        self._stats.add("databaseQueries")
        return self._store.find(reservation_id)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        self._stats.add("databaseQueries")
        return self._store.count_confirmed(room, stay)

    def lock_special_request(self, reservation_id: str) -> SpecialRequestState | None:
        self._stats.add("databaseQueries")
        return self._store.lock_special_request(reservation_id)

    def write_special_request(self, reservation_id: str, request_text: str | None, version: dict[str, int]) -> None:
        self._stats.add("databaseQueries")
        self._store.write_special_request(reservation_id, request_text, version)

    def keep_clash(self, reservation_id: str, kept: SpecialRequestState, other_text: str | None,
                   other_version: dict[str, int]) -> None:
        self._stats.add("databaseQueries")
        self._store.keep_clash(reservation_id, kept, other_text, other_version)


def problem(status: int, title: str, detail: str) -> JSONResponse:
    """Problem details (RFC 9457): every error has the same three keys."""
    return JSONResponse({"title": title, "status": status, "detail": detail}, status,
                        media_type="application/problem+json")


def parse_date(text: Any) -> date | None:
    """A date written exactly like 2026-11-12, otherwise None."""
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def hash_request(guest_name: str, guest_email: str, room: str, check_in: str, check_out: str) -> str:
    """P11: md5 of guestName|guestEmail|room|checkIn|checkOut, so a repeated key can be told apart
    from a key reused for a different request. Nothing that changes between attempts goes in."""
    return hashlib.md5("|".join((guest_name, guest_email, room, check_in, check_out)).encode("utf-8")).hexdigest()


def to_http(answer: SagaAnswer) -> JSONResponse:
    """Turns the saga's answer into an HTTP status code and a JSON body (L04)."""
    if answer.outcome == Outcome.BOOKED:
        # The confirmation is a row in the same commit as the booking (the outbox): it cannot fail apart.
        return JSONResponse({"id": answer.reservation_id, "status": "Confirmed", "notificationFailed": False}, 201)
    if answer.outcome == Outcome.DEPOSIT_DECLINED:
        return problem(402, "DepositDeclined", "The card company declined the deposit for this stay. Nothing was taken.")
    if answer.outcome == Outcome.ROOM_WITHDRAWN:
        return problem(409, "RoomWithdrawn", "The room went out of service before the booking could be confirmed. "
                                             "Any deposit taken is being refunded.")
    if answer.outcome == Outcome.DEPOSIT_UNCONFIRMED:
        return problem(503, "DepositUnconfirmed", "The card company did not answer, so nothing was booked. "
                                                  "Any deposit it took will be refunded.")
    if answer.in_progress:
        response = problem(409, "BookingInProgress", "This booking is still being made. Send the same request "
                                                     "again in a moment.")
        response.headers["Retry-After"] = "1"
        return response
    if answer.key_reused:
        return problem(422, "IdempotencyKeyReused", "This key was used for a different request.")
    if answer.refused == "Unavailable":
        return problem(409, "Unavailable", "The room is booked, or out of service, for at least one night of this stay.")
    return problem(400, "InvalidDates", "checkOut must be after checkIn.")


def edit_to_http(edit: SpecialRequestEdit, reservation_id: str) -> JSONResponse:
    """P12c Step 5: what happened to one special-request edit."""
    if edit.outcome == "Applied":
        return JSONResponse({"id": reservation_id, "specialRequest": edit.text, "version": edit.version})
    if edit.outcome == "Stale":
        return problem(409, "VersionStale", "Your copy is older than the reservation's: read it again, then make "
                                            "your change.")
    if edit.outcome == "Clash":
        return problem(409, "EditClash", "This change and the reservation's were made without seeing each other. "
                                         "Both are kept; the front desk will decide.")
    if edit.outcome == "Ahead":
        return problem(400, "InvalidRequest", "basedOn counts changes on machine A that machine A never made.")
    return problem(404, "NotFound", f"There is no confirmed reservation {reservation_id}.")


def parse_edit(body: Any) -> tuple[str | None, dict[str, int]] | None:
    """The special request and the version it was based on, or None if the body is not that."""
    if not isinstance(body, dict) or "specialRequest" not in body or "basedOn" not in body:
        return None
    request_text, based_on = body["specialRequest"], body["basedOn"]
    # null is the only way to say "nothing": an empty text is refused, not stored as a second "nothing".
    if request_text is not None and (not isinstance(request_text, str)
                                     or not 1 <= len(request_text) <= SPECIAL_REQUEST_LIMIT):
        return None
    if not isinstance(based_on, dict) or not all(
            isinstance(name, str) and type(count) is int and 0 <= count <= MAX_COUNTER
            for name, count in based_on.items()):
        return None
    return request_text, based_on


def create_app(rooms: list[Room], unit_of_work: UnitOfWork, reads: ReadWork, own_writes: ReadYourWrites,
               stats: Stats, cache: AvailabilityCache, saga: BookingSaga,
               notification_counts: Callable[[], NotificationCounts] | None = None) -> FastAPI:
    """notification_counts is given when the app is wired with a queued sender (P10); GET /stats
    then publishes its four counters next to the four cache counters. P12: reads runs one read on the
    primary or the replica, and own_writes chooses which. P12c: saga makes every booking; it clears the
    search cache itself after each step that held or let go of a room."""
    # docs/openapi.yaml is the contract, so FastAPI must not publish one of its own.
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    def not_json(request, error) -> JSONResponse:
        # A body that is not JSON at all never reaches an endpoint, so the detail is chosen here, by path.
        return problem(400, "InvalidRequest",
                       EDIT_DETAIL if request.url.path.endswith("/special-request") else BODY_DETAIL)

    @app.get("/openapi.yaml")
    def contract() -> Response:
        return Response(Path("docs/openapi.yaml").read_text(encoding="utf-8"), media_type="application/yaml")

    @app.get("/stats")
    def read_stats() -> JSONResponse:
        body: dict[str, int] = stats.as_dict()
        if notification_counts is not None:
            # Read through the Notifications contract, never its internal code (the L03 border).
            counts = notification_counts()
            body.update(notificationsAccepted=counts.accepted, notificationsRejected=counts.rejected,
                        notificationsCompleted=counts.completed, notificationsQueued=counts.queued)
        return JSONResponse(body)

    @app.get("/rooms/availability")
    def find_free_rooms(request: Request, checkIn: str = "", checkOut: str = "", limit: str = "20",
                        after: str = "") -> Response:
        check_in, check_out = parse_date(checkIn), parse_date(checkOut)
        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)
        stay = DateRange(check_in, check_out)
        if not stay.is_valid():
            return problem(400, "InvalidDates", "checkOut must be after checkIn.")
        if not re.fullmatch(r"[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
            return problem(400, "InvalidRequest", "limit must be a whole number from 1 to 100.")

        def answer(free: list[Room]) -> JSONResponse:
            # Cursor pagination (L04): the rooms after the last one the client has seen, in text order.
            rest = sorted((room for room in free if room.number > after), key=lambda room: room.number)
            page = rest[:int(limit)]
            return JSONResponse({
                "checkIn": checkIn, "checkOut": checkOut,
                "rooms": [{"number": room.number, "type": room.type} for room in page],
                "next": page[-1].number if len(rest) > len(page) else None,
            })

        stats.add("searches")
        # Cache-aside (L04): Redis first; only on a miss ask PostgreSQL, then keep a copy.
        key = cache.key(checkIn, checkOut)
        cached = cache.get(key)
        if cached is not None:
            stats.add("cacheHits")
            numbers = cached.split(",")
            return answer([room for room in rooms if room.number in numbers])

        stats.add("cacheMisses")

        def search(service: BookingService) -> Response:
            free = service.find_free_rooms(stay)
            cache.set(key, ",".join(sorted(room.number for room in free)))
            return answer(free)

        # P12: a miss reads the replica - or the primary, for a guest who has just written.
        return answered(reads(own_writes.choose(request), search))

    # P12: one reservation - the guest's booking page. It reads the replica, except for a guest who
    # has just written: she reads the primary, which certainly has her booking.
    @app.get("/reservations/{reservation_id}")
    def read_reservation(request: Request, reservation_id: str) -> Response:
        def find(service: BookingService) -> JSONResponse:
            found = service.find_reservation(reservation_id)
            if found is None:
                return problem(404, "NotFound", f"There is no reservation {reservation_id}.")
            # P12c Step 5: the special request and its version, so an edit can say what it was based on.
            return JSONResponse({"id": found.id, "room": found.room.number,
                                 "checkIn": found.stay.check_in.isoformat(),
                                 "checkOut": found.stay.check_out.isoformat(), "status": found.status.value,
                                 "specialRequest": found.special_request, "version": found.version})

        return answered(reads(own_writes.choose(request), find))

    @app.post("/reservations")
    def reserve(body: Any = Body(None),
                idempotency_key: str | None = Header(None, alias="Idempotency-Key")) -> Response:
        if not isinstance(body, dict) or not all(isinstance(body.get(field), str) and body[field] for field in FIELDS):
            return problem(400, "InvalidRequest", BODY_DETAIL)
        check_in, check_out = parse_date(body["checkIn"]), parse_date(body["checkOut"])
        if check_in is None or check_out is None:
            return problem(400, "InvalidDates", DATE_DETAIL)
        room = next((room for room in rooms if room.number == body["room"]), None)
        if room is None:
            return problem(400, "UnknownRoom", f"There is no room {body['room']}.")

        guest, stay = Guest(body["guestName"], body["guestEmail"]), DateRange(check_in, check_out)

        # P11: no Idempotency-Key header means exactly the P10 behaviour. Only a request that
        # carries one claims it - in the saga's first step, in the same transaction as the hold.
        request_hash = hash_request(*(body[field] for field in FIELDS))
        answer = to_http(saga.book(guest, room, stay, idempotency_key, request_hash))
        if answer.status_code == 201:
            own_writes.remember(answer)  # P12: her next reads go to the primary for a while
        return answer

    # P12c Step 5: the guest's special request, with the version it was based on.
    @app.put("/reservations/{reservation_id}/special-request")
    def update_special_request(reservation_id: str, body: Any = Body(None)) -> Response:
        edit = parse_edit(body)
        if edit is None:
            return problem(400, "InvalidRequest", EDIT_DETAIL)
        request_text, based_on = edit

        def change(service: BookingService, _keys: IdempotencyStore) -> Response:
            return edit_to_http(service.edit_special_request(reservation_id, request_text, based_on), reservation_id)

        answer = unit_of_work(change)
        if answer.status_code == 200:
            own_writes.remember(answer)  # P12: her next read must show her new version, not the replica's old one
        return answer

    @app.delete("/reservations/{reservation_id}")
    def cancel(reservation_id: str) -> Response:
        def cancel_one(service: BookingService, keys: IdempotencyStore) -> Response:
            if not service.cancel(reservation_id):
                return problem(404, "NotFound", f"There is no confirmed reservation {reservation_id}.")
            return Response(status_code=204)

        answer = unit_of_work(cancel_one)
        if answer.status_code == 204:
            cache.invalidate()  # after the unit of work: the cancel is saved in PostgreSQL
            own_writes.remember(answer)  # P12: a cancel is a write too
        return answer

    return app
