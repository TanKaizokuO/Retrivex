"""Choose a compartment for a reservation.

The rule of thumb is the smallest door that fits, placed so that wear is spread across
the bank. The allocator never talks to the hardware; it only reads the current view of
the doors and returns a choice.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum


class Size(str, Enum):
    S = "S"
    M = "M"
    L = "L"
    XL = "XL"


ORDER: list[Size] = [Size.S, Size.M, Size.L, Size.XL]

# Usable internal space in centimetres as (height, width, depth).
DIMENSIONS_CM: dict[Size, tuple[int, int, int]] = {
    Size.S: (9, 38, 60),
    Size.M: (19, 38, 60),
    Size.L: (39, 38, 60),
    Size.XL: (60, 45, 60),
}

MAX_LOAD_KG: dict[Size, float] = {Size.S: 5, Size.M: 12, Size.L: 20, Size.XL: 30}

# A parcel may be moved up this many sizes when its own size is full.
MAX_UPSIZE_STEPS = 1

# Keep this many XL doors back for parcels that have no other choice.
XL_HELD_BACK = 1

# Highest handle a seated user is expected to reach.
ACCESSIBLE_HANDLE_CM = 120

# A door that has just had a fault cleared is rested before it is used again.
FAULT_COOLDOWN = timedelta(minutes=10)


@dataclass(frozen=True)
class Door:
    number: int
    size: Size
    column_distance: int  # 0 is the controller column, 1 is its neighbour, and so on
    handle_height_cm: int
    occupied: bool = False
    reserved: bool = False
    faulted: bool = False
    fault_cleared_at: datetime | None = None
    last_used_at: datetime | None = None


class NoCapacity(Exception):
    code = "PW-ERR-NOCAP"


class DoesNotFit(Exception):
    code = "PW-ERR-SIZE"


def smallest_size_for(height: float, width: float, depth: float, weight_kg: float) -> Size:
    """Smallest size that takes the parcel. The parcel may be turned on the floor of
    the compartment (width and depth swapped) but is never stood on its side."""
    for size in ORDER:
        max_h, max_w, max_d = DIMENSIONS_CM[size]
        fits_flat = width <= max_w and depth <= max_d
        fits_turned = depth <= max_w and width <= max_d
        if height <= max_h and (fits_flat or fits_turned) and weight_kg <= MAX_LOAD_KG[size]:
            return size
    raise DoesNotFit(f"parcel {height}x{width}x{depth} cm, {weight_kg} kg")


def is_usable(door: Door, now: datetime) -> bool:
    if door.occupied or door.reserved or door.faulted:
        return False
    if door.fault_cleared_at and now - door.fault_cleared_at < FAULT_COOLDOWN:
        return False
    return True


def _candidate_sizes(requested: Size) -> list[Size]:
    start = ORDER.index(requested)
    return ORDER[start : start + MAX_UPSIZE_STEPS + 1]


def _rank(door: Door) -> tuple[int, float, int]:
    # Nearest the screen first, then the door that has rested longest. A door that has
    # never been used sorts before any used door.
    last_used = door.last_used_at.timestamp() if door.last_used_at else 0.0
    return (door.column_distance, last_used, door.number)


def allocate(
    doors: list[Door],
    requested: Size,
    now: datetime,
    *,
    needs_accessible: bool = False,
) -> Door:
    """Return the door to reserve, or raise NoCapacity.

    When the recipient has asked for an accessible door the height limit is strict: we
    would rather refuse the reservation than put the parcel out of reach.
    """
    usable = [d for d in doors if is_usable(d, now)]
    if needs_accessible:
        usable = [d for d in usable if d.handle_height_cm <= ACCESSIBLE_HANDLE_CM]

    for size in _candidate_sizes(requested):
        matching = [d for d in usable if d.size is size]
        # An upgrade into XL must not take the last doors we are holding back.
        if size is Size.XL and requested is not Size.XL and len(matching) <= XL_HELD_BACK:
            continue
        if matching:
            return min(matching, key=_rank)

    raise NoCapacity(f"nothing free for size {requested.value}")


def capacity_label(doors: list[Door], size: Size, now: datetime) -> str:
    """The coarse figure shown to partners instead of an exact count."""
    total = sum(1 for d in doors if d.size is size)
    free = sum(1 for d in doors if d.size is size and is_usable(d, now))
    if free == 0:
        return "none"
    if free <= 2 or free / total < 0.2:
        return "limited"
    return "plenty"


def occupancy_ratio(doors: list[Door]) -> float:
    """Share of working doors that are taken or promised; used by the capacity report."""
    working = [d for d in doors if not d.faulted]
    if not working:
        return 1.0
    busy = sum(1 for d in working if d.occupied or d.reserved)
    return busy / len(working)


def move_reservation(
    doors: list[Door],
    current: Door,
    now: datetime,
    *,
    needs_accessible: bool = False,
) -> Door:
    """Pick a replacement when a reserved door develops a fault before the deposit.

    The replacement is chosen as if the request were new for the same size, so the
    courier's barcode stays valid and only the door number on the screen changes.
    """
    others = [d for d in doors if d.number != current.number]
    return allocate(others, current.size, now, needs_accessible=needs_accessible)
