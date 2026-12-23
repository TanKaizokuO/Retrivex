"""Turn a stream of heartbeats into bank states and alerts.

The gateway calls `record` for every heartbeat and a scheduler calls `sweep` every few
seconds. State is derived from how long a bank has been quiet, so a restart of this
process only loses the history used to spot unstable links.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum

HEARTBEAT_INTERVAL_S = 30
DEGRADED_AFTER_S = 3 * HEARTBEAT_INTERVAL_S
OFFLINE_AFTER_S = 600

FLAP_WINDOW_S = 3600
FLAP_TRANSITIONS = 4

# Several banks dropping together usually means our side or a mobile network, not a site.
PAGE_GROUP_SIZE = 5
PAGE_GROUP_WINDOW_S = 300

BATTERY_WARN_PERCENT = 40
BATTERY_CRITICAL_PERCENT = 15
CABINET_HOT_C = 48.0
WEAK_SIGNAL_DBM = -105


class BankState(str, Enum):
    ONLINE = "online"
    DEGRADED = "degraded"
    OFFLINE = "offline"


@dataclass
class Heartbeat:
    bank_id: str
    at: float
    on_mains: bool
    battery_percent: int
    cabinet_temp_c: float
    signal_dbm: int
    queued_events: int


@dataclass
class Alert:
    kind: str
    bank_ids: tuple[str, ...]
    detail: str
    page: bool = False


@dataclass
class BankStatus:
    bank_id: str
    last_seen: float
    state: BankState = BankState.ONLINE
    transitions: deque[float] = field(default_factory=deque)
    flagged_flapping: bool = False
    open_warnings: set[str] = field(default_factory=set)


def state_for_silence(silence_s: float) -> BankState:
    if silence_s >= OFFLINE_AFTER_S:
        return BankState.OFFLINE
    if silence_s >= DEGRADED_AFTER_S:
        return BankState.DEGRADED
    return BankState.ONLINE


def health_warnings(beat: Heartbeat) -> set[str]:
    """Problems that a bank can report while it is still perfectly reachable."""
    warnings: set[str] = set()
    if not beat.on_mains:
        warnings.add("on_battery")
        if beat.battery_percent < BATTERY_CRITICAL_PERCENT:
            warnings.add("battery_critical")
        elif beat.battery_percent < BATTERY_WARN_PERCENT:
            warnings.add("battery_low")
    if beat.cabinet_temp_c > CABINET_HOT_C:
        warnings.add("cabinet_hot")
    if beat.signal_dbm < WEAK_SIGNAL_DBM:
        warnings.add("weak_signal")
    return warnings


class Monitor:
    def __init__(self) -> None:
        self.banks: dict[str, BankStatus] = {}
        self._recent_offline: deque[tuple[float, str]] = deque()

    def _move(self, status: BankStatus, new: BankState, now: float) -> list[Alert]:
        if new is status.state:
            return []
        status.state = new
        status.transitions.append(now)
        while status.transitions and now - status.transitions[0] > FLAP_WINDOW_S:
            status.transitions.popleft()

        alerts: list[Alert] = []
        if len(status.transitions) >= FLAP_TRANSITIONS and not status.flagged_flapping:
            status.flagged_flapping = True
            alerts.append(Alert("flapping", (status.bank_id,), "unstable connection"))
        elif len(status.transitions) < FLAP_TRANSITIONS:
            status.flagged_flapping = False

        # A flapping bank has one open ticket already; do not add one per drop.
        if new is BankState.OFFLINE and not status.flagged_flapping:
            alerts.append(Alert("offline", (status.bank_id,), "no heartbeat"))
        return alerts

    def record(self, beat: Heartbeat) -> list[Alert]:
        status = self.banks.get(beat.bank_id)
        if status is None:
            status = BankStatus(beat.bank_id, beat.at)
            self.banks[beat.bank_id] = status
        status.last_seen = beat.at
        alerts = self._move(status, BankState.ONLINE, beat.at)

        warnings = health_warnings(beat)
        for new_warning in sorted(warnings - status.open_warnings):
            alerts.append(Alert(new_warning, (beat.bank_id,), "reported by heartbeat"))
        status.open_warnings = warnings
        return alerts

    def sweep(self, now: float) -> list[Alert]:
        alerts: list[Alert] = []
        for status in self.banks.values():
            new = state_for_silence(now - status.last_seen)
            went_offline = new is BankState.OFFLINE and status.state is not BankState.OFFLINE
            alerts.extend(self._move(status, new, now))
            if went_offline:
                self._recent_offline.append((now, status.bank_id))

        while self._recent_offline and now - self._recent_offline[0][0] > PAGE_GROUP_WINDOW_S:
            self._recent_offline.popleft()
        if len(self._recent_offline) >= PAGE_GROUP_SIZE:
            ids = tuple(bank for _, bank in self._recent_offline)
            alerts.append(Alert("mass_offline", ids, "page the on-call engineer", page=True))
            self._recent_offline.clear()
        return alerts

    def summary(self) -> dict[str, int]:
        """Counts per state for the fleet dashboard header."""
        counts = {state.value: 0 for state in BankState}
        for status in self.banks.values():
            counts[status.state.value] += 1
        counts["flapping"] = sum(1 for s in self.banks.values() if s.flagged_flapping)
        return counts

    def forget(self, bank_id: str) -> None:
        """Drop a decommissioned bank so that its silence stops raising alerts."""
        self.banks.pop(bank_id, None)
        self._recent_offline = deque(
            (at, bank) for at, bank in self._recent_offline if bank != bank_id
        )
