"""P12c Step 3: the booking as a saga - hold, charge, confirm - orchestrated by the app.

The card company commits every charge at once and holds nothing open for the hotel, so a booking is
three commits on two systems. saga_runs says how far each booking got, written in the same hotel
transaction as each step's own change, compare-and-set first. A refused later step is made amends
for - the room let go, the money refunded - not rolled back.

It lives outside the four modules, like the rest of the API's plumbing; main.py wires it.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import Enum
from typing import Callable, Protocol, TypeVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from hotel_booking.payments import CardCompany, ChargeStatus, RefundStatus
from hotel_booking.reservations import DEPOSIT_PER_NIGHT, BookingService, DateRange, Guest, IdempotencyStore
from hotel_booking.rooms import Room

# The states a booking that goes well passes through, in order...
ROOM_RESERVED, CHARGED, DONE = "room_reserved", "charged", "done"
# ...and the ones a booking that was not made ends in. These describe only the money: the room was let
# go in the transaction that decided "not booked".
COMPENSATING, COMPENSATED, STUCK = "compensating", "compensated", "stuck"
UNFINISHED = (ROOM_RESERVED, CHARGED, COMPENSATING)

T = TypeVar("T")


class Outcome(Enum):
    """What the guest is told - written down with the decision, so a repeat is told the same."""
    BOOKED = "Booked"
    DEPOSIT_DECLINED = "DepositDeclined"
    # A charge and its refund are not P12b's Unavailable or NotBooked, which promised "nothing was
    # taken": they get titles of their own, and the old titles keep their meaning.
    ROOM_WITHDRAWN = "RoomWithdrawn"
    DEPOSIT_UNCONFIRMED = "DepositUnconfirmed"


@dataclass(frozen=True)
class SagaRun:
    """One row of saga_runs."""
    reservation_id: str
    state: str
    guest_email: str
    amount: Decimal
    charge_request: str
    refund_request: str | None = None
    outcome: Outcome | None = None
    note: str | None = None


@dataclass(frozen=True)
class SagaAnswer:
    """What one booking request is told. Exactly one of outcome, in_progress, key_reused and refused
    says it; refused carries hold's own answer (Unavailable, InvalidDates) for a booking that never
    started. (Shape not in the sheet's Python excerpts; written from how the sheet uses it.)"""
    reservation_id: str | None = None
    outcome: Outcome | None = None
    in_progress: bool = False
    key_reused: bool = False
    refused: str | None = None


class SagaLog(Protocol):
    """saga_runs, on the session of one step's own transaction."""

    def start(self, run: SagaRun) -> None: ...

    def move(self, run: SagaRun, from_state: str) -> bool:
        """Compare-and-set: writes run only if the stored state is still from_state."""
        ...

    def find(self, reservation_id: str) -> SagaRun | None: ...
    def unfinished(self) -> list[SagaRun]: ...


@dataclass(frozen=True)
class HotelWork:
    """Everything one saga step may change in the hotel database - all on one transaction."""
    service: BookingService
    keys: IdempotencyStore
    runs: SagaLog


# Runs one step as one hotel transaction: commits when the step returns, rolls back if it raises.
Hotel = Callable[[Callable[[HotelWork], T]], T]


class LostRace(Exception):
    """Another driver moved this run first. Its decision is in saga_runs; this driver stops."""


class BookingSaga:
    """The orchestrator. after_charge is where Step 4's crash switch stops the app; rooms_changed is
    called after every committed step that held or let go of a room (the search cache)."""

    def __init__(self, hotel: Hotel, card: CardCompany,
                 after_charge: Callable[[str], None] = lambda charge_request: None,
                 rooms_changed: Callable[[], None] = lambda: None) -> None:
        self._hotel = hotel
        self._card = card
        self._after_charge = after_charge
        self._rooms_changed = rooms_changed

    def book(self, guest: Guest, room: Room, stay: DateRange, key: str | None = None,
             request_hash: str = "") -> SagaAnswer:
        started = self._hotel(lambda work: self._hold(work, guest, room, stay, key, request_hash))
        if isinstance(started, SagaAnswer):
            return started
        self._rooms_changed()
        self._drive(started)
        return self._hotel(lambda work: answer(work.runs.find(started.reservation_id), started.reservation_id))

    def resume_unfinished(self) -> list[tuple[str, str, str]]:
        """At start, before the app takes requests: every unfinished run, driven on from its state.
        Returns (reservation, state it was found in, state it ended in) for each."""
        resumed = []
        for run in self._hotel(lambda work: work.runs.unfinished()):
            self._drive(run)
            after = self._hotel(lambda work: work.runs.find(run.reservation_id))
            resumed.append((run.reservation_id, run.state, after.state))
        return resumed

    # --------------------------------------------------------------- step 1, in the request's transaction
    def _hold(self, work: HotelWork, guest: Guest, room: Room, stay: DateRange, key: str | None,
              request_hash: str) -> SagaRun | SagaAnswer:
        if key is not None:
            claim = work.keys.claim(key, request_hash)
            if not claim.claimed:
                if claim.stored_hash != request_hash:
                    return SagaAnswer(key_reused=True)
                return answer(work.runs.find(claim.stored_reservation_id), claim.stored_reservation_id)

        held = work.service.hold(guest, room, stay)
        if held.reservation_id is None:
            if key is not None:
                work.keys.release(key)  # refused before anything was written: a later attempt may try again
            return SagaAnswer(refused=held.outcome)

        # The reservation (Pending), its run and its key: one transaction, because they share a database.
        run = SagaRun(held.reservation_id, ROOM_RESERVED, guest.email, DEPOSIT_PER_NIGHT * stay.nights(),
                      charge_request=f"c-{held.reservation_id}")
        work.runs.start(run)
        if key is not None:
            work.keys.complete(key, held.reservation_id)
        return run

    # --------------------------------------------------------------- steps 2 to 4
    def _drive(self, run: SagaRun) -> None:
        # Each step hands on the run as it now stands, so the next step writes what this one decided.
        try:
            if run.state == ROOM_RESERVED:
                run = self._charge(run)
            if run.state == CHARGED:
                run = self._confirm(run)
            if run.state == COMPENSATING:
                self._refund(run)
        except LostRace:
            pass  # another driver has this run; its decision is in saga_runs for the answer

    def _charge(self, run: SagaRun) -> SagaRun:
        # The request id was made once, in step 1, and is sent unchanged on every attempt: the card
        # company answers a charge it has already made from its own record, and takes nothing twice.
        charged = self._card.charge(run.charge_request, run.reservation_id, run.guest_email, run.amount)
        if charged == ChargeStatus.CHARGED:
            self._after_charge(run.charge_request)
            moved = replace(run, state=CHARGED)
            self._hotel(lambda work: move(work, moved, ROOM_RESERVED))
            return moved
        if charged == ChargeStatus.DECLINED:
            # Nothing was taken, so nothing is owed: straight to compensated.
            return self._not_booked(replace(run, state=COMPENSATED, outcome=Outcome.DEPOSIT_DECLINED), ROOM_RESERVED)
        # Unavailable: nobody knows whether the money moved. The amends assume it did - a refund of a
        # charge the card company never made voids it instead.
        return self._not_booked(replace(run, state=COMPENSATING, outcome=Outcome.DEPOSIT_UNCONFIRMED,
                                        refund_request=f"r-{run.reservation_id}"), ROOM_RESERVED)

    def _confirm(self, run: SagaRun) -> SagaRun:
        def confirm(work: HotelWork) -> SagaRun:
            if work.service.can_confirm(run.reservation_id):
                booked = replace(run, state=DONE, outcome=Outcome.BOOKED)
                move(work, booked, CHARGED)  # the first write of the step
                work.service.confirm(run.reservation_id)  # Confirmed, and the outbox row
                return booked
            # The front desk says no: the room went out of service while the deposit was being taken.
            refused = replace(run, state=COMPENSATING, outcome=Outcome.ROOM_WITHDRAWN,
                              refund_request=f"r-{run.reservation_id}")
            decide_not_booked(work, refused, CHARGED)
            return refused

        decided = self._hotel(confirm)
        self._rooms_changed()
        return decided

    def _refund(self, run: SagaRun) -> None:
        refund_request = run.refund_request or f"r-{run.reservation_id}"
        refunded = self._card.refund(refund_request, run.charge_request, run.reservation_id, run.guest_email,
                                     run.amount)
        if refunded == RefundStatus.REFUNDED:
            self._hotel(lambda work: move(work, replace(run, state=COMPENSATED), COMPENSATING))
        elif refunded == RefundStatus.REFUSED:
            # Retrying will not help: the card is closed. Written down, so a person finds it.
            note = f"refund {refund_request} refused: the card is closed"
            self._hotel(lambda work: move(work, replace(run, state=STUCK, note=note), COMPENSATING))
        # Unavailable: the run stays compensating, and the next start tries the refund again.

    def _not_booked(self, decided: SagaRun, from_state: str) -> SagaRun:
        self._hotel(lambda work: decide_not_booked(work, decided, from_state))
        self._rooms_changed()
        return decided


def move(work: HotelWork, run: SagaRun, from_state: str) -> None:
    """The compare-and-set, always a step's first write: if another driver got there first, the whole
    transaction rolls back and this driver stops."""
    if not work.runs.move(run, from_state):
        raise LostRace(f"{run.reservation_id} is no longer {from_state}")


def decide_not_booked(work: HotelWork, decided: SagaRun, from_state: str) -> None:
    """The decision "not booked", in one transaction: the run's new state, the room let go, the key freed.
    The room does not wait for the refund - that is the card company's business, and may take a while."""
    move(work, decided, from_state)
    work.service.release(decided.reservation_id)
    work.keys.release_for(decided.reservation_id)


def answer(run: SagaRun | None, reservation_id: str | None) -> SagaAnswer:
    """What a request - or a repeat with the same key - is told about one run."""
    if run is None:
        return SagaAnswer(reservation_id, Outcome.BOOKED)  # a key from before the saga: P11's answer
    if run.outcome is None:
        return SagaAnswer(reservation_id, in_progress=True)
    return SagaAnswer(reservation_id, run.outcome)


class PostgresSagaLog:
    """saga_runs in the hotel database, on the session of the step's own transaction."""

    COLUMNS = "reservation_id, state, guest_email, amount, charge_request, refund_request, outcome, note"

    def __init__(self, session: Session) -> None:
        self._session = session

    def start(self, run: SagaRun) -> None:
        self._session.execute(text(
            "INSERT INTO saga_runs (reservation_id, state, guest_email, amount, charge_request)"
            " VALUES (:id, :state, :guest, :amount, :charge)"),
            {"id": run.reservation_id, "state": run.state, "guest": run.guest_email, "amount": run.amount,
             "charge": run.charge_request})

    def move(self, run: SagaRun, from_state: str) -> bool:
        changed = self._session.execute(text(
            "UPDATE saga_runs SET state = :state, refund_request = :refund, outcome = :outcome, note = :note,"
            " updated_at = now() WHERE reservation_id = :id AND state = :from_state"),
            {"state": run.state, "refund": run.refund_request, "note": run.note, "id": run.reservation_id,
             "outcome": None if run.outcome is None else run.outcome.value, "from_state": from_state}).rowcount
        return changed == 1

    def find(self, reservation_id: str) -> SagaRun | None:
        row = self._session.execute(text(f"SELECT {self.COLUMNS} FROM saga_runs WHERE reservation_id = :id"),
                                    {"id": reservation_id}).first()
        return None if row is None else to_run(row)

    def unfinished(self) -> list[SagaRun]:
        rows = self._session.execute(text(
            f"SELECT {self.COLUMNS} FROM saga_runs WHERE state IN ('room_reserved', 'charged', 'compensating')"
            " ORDER BY reservation_id")).all()
        return [to_run(row) for row in rows]


def to_run(row) -> SagaRun:
    return SagaRun(row.reservation_id, row.state, row.guest_email, Decimal(row.amount), row.charge_request,
                   row.refund_request, None if row.outcome is None else Outcome(row.outcome), row.note)


class InMemorySagaLog:
    """saga_runs in a dictionary, for the demo, the race and the tests. One lock makes the
    compare-and-set exact, as the UPDATE's WHERE state = ... does in PostgreSQL."""

    def __init__(self) -> None:
        self._runs: dict[str, SagaRun] = {}
        self._lock = threading.Lock()

    def start(self, run: SagaRun) -> None:
        with self._lock:
            self._runs[run.reservation_id] = run

    def move(self, run: SagaRun, from_state: str) -> bool:
        with self._lock:
            stored = self._runs.get(run.reservation_id)
            if stored is None or stored.state != from_state:
                return False
            self._runs[run.reservation_id] = run
            return True

    def find(self, reservation_id: str) -> SagaRun | None:
        with self._lock:
            return self._runs.get(reservation_id)

    def unfinished(self) -> list[SagaRun]:
        with self._lock:
            return sorted((run for run in self._runs.values() if run.state in UNFINISHED),
                          key=lambda run: run.reservation_id)
