"""Pickup codes: creation, storage and verification.

A recipient types one of these on the bank screen to open their compartment. The plain
code exists only long enough to be put into the SMS or e-mail; everything that is stored,
here or on a bank, is a salted hash.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

CODE_LENGTH = 6
HASH_ITERATIONS = 120_000
SALT_BYTES = 16

MAX_FAILED_ATTEMPTS = 5
LOCKOUT = timedelta(minutes=15)

# A code stays usable for as long as the parcel may sit in the bank.
CODE_LIFETIME = timedelta(hours=168)

# How many times we draw again before giving up on finding an unused code.
MAX_DRAWS = 25


class CodeSpaceExhausted(RuntimeError):
    """No acceptable code could be drawn for this bank."""


@dataclass
class CodeRecord:
    parcel_ref: str
    bank_id: str
    compartment: int
    salt: bytes
    digest: bytes
    issued_at: datetime
    expires_at: datetime
    failed_attempts: int = 0
    locked_until: datetime | None = None
    used_at: datetime | None = None
    revoked: bool = False

    def is_active(self, now: datetime) -> bool:
        return not self.revoked and self.used_at is None and now < self.expires_at


@dataclass
class VerifyResult:
    ok: bool
    reason: str = ""
    compartment: int | None = None
    retry_after: timedelta | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _digest(code: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", code.encode("ascii"), salt, HASH_ITERATIONS)


def is_weak(code: str) -> bool:
    """Reject codes that people guess first: one repeated digit, or a straight run."""
    if len(set(code)) == 1:
        return True
    steps = {int(b) - int(a) for a, b in zip(code, code[1:])}
    return steps in ({1}, {-1})


def _matches(record: CodeRecord, code: str) -> bool:
    return hmac.compare_digest(record.digest, _digest(code, record.salt))


def _draw() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(CODE_LENGTH))


@dataclass
class CodeStore:
    """In-memory view of the codes for all banks, keyed by parcel reference."""

    records: dict[str, CodeRecord] = field(default_factory=dict)

    def active_at(self, bank_id: str, now: datetime) -> list[CodeRecord]:
        return [r for r in self.records.values() if r.bank_id == bank_id and r.is_active(now)]

    def issue(
        self,
        parcel_ref: str,
        bank_id: str,
        compartment: int,
        now: datetime | None = None,
    ) -> str:
        """Create a code that is unique among the live codes of this bank.

        Issuing again for the same parcel replaces the earlier record, which is how a
        support agent sends a replacement: the old code stops working at once. The
        replacement keeps the original expiry, so asking for a new code never buys
        extra days in the bank.
        """
        now = now or _utcnow()
        previous = self.records.get(parcel_ref)
        others = [r for r in self.active_at(bank_id, now) if r.parcel_ref != parcel_ref]

        for _ in range(MAX_DRAWS):
            code = _draw()
            if is_weak(code) or any(_matches(r, code) for r in others):
                continue
            salt = secrets.token_bytes(SALT_BYTES)
            expires_at = previous.expires_at if previous else now + CODE_LIFETIME
            self.records[parcel_ref] = CodeRecord(
                parcel_ref=parcel_ref,
                bank_id=bank_id,
                compartment=compartment,
                salt=salt,
                digest=_digest(code, salt),
                issued_at=now,
                expires_at=expires_at,
            )
            return code
        raise CodeSpaceExhausted(f"no free code after {MAX_DRAWS} draws")

    def verify(self, bank_id: str, code: str, now: datetime | None = None) -> VerifyResult:
        """Check a code typed on a bank.

        The screen does not ask for a parcel reference, so a wrong code cannot be
        blamed on one parcel. Wrong entries are therefore counted against every live
        record of the bank that is waiting for collection, and the keypad as a whole
        locks once the limit is reached.
        """
        now = now or _utcnow()
        live = self.active_at(bank_id, now)

        locked = [r.locked_until for r in live if r.locked_until and r.locked_until > now]
        if locked:
            return VerifyResult(False, "locked", retry_after=max(locked) - now)

        if len(code) != CODE_LENGTH or not code.isdigit():
            return VerifyResult(False, "malformed")

        for record in live:
            if _matches(record, code):
                record.used_at = now
                for other in live:
                    other.failed_attempts = 0
                return VerifyResult(True, compartment=record.compartment)

        for record in live:
            record.failed_attempts += 1
            if record.failed_attempts >= MAX_FAILED_ATTEMPTS:
                record.locked_until = now + LOCKOUT
                record.failed_attempts = 0
        return VerifyResult(False, "no_match")

    def revoke(self, parcel_ref: str) -> bool:
        record = self.records.get(parcel_ref)
        if record is None or record.used_at is not None:
            return False
        record.revoked = True
        return True

    def offline_bundle(self, bank_id: str, now: datetime | None = None) -> list[dict[str, str]]:
        """What a bank downloads so that it can check codes without a connection."""
        now = now or _utcnow()
        return [
            {
                "parcel_ref": r.parcel_ref,
                "compartment": str(r.compartment),
                "salt": r.salt.hex(),
                "digest": r.digest.hex(),
                "expires_at": r.expires_at.isoformat(),
            }
            for r in self.active_at(bank_id, now)
        ]
