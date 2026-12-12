"""Rooms: which rooms the hotel sells. Public contract: Room, RoomCatalog and, from P12c, FrontDesk."""
from hotel_booking.rooms.catalog import FrontDesk, Room, RoomCatalog

__all__ = ["FrontDesk", "Room", "RoomCatalog"]
