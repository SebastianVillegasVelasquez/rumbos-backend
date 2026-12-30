"""Time-ordered identifiers (UUID version 7, RFC 9562)."""

import secrets
import threading
import time
import uuid

_COUNTER_BITS = 42
_lock = threading.Lock()
_last_ms = 0
_counter = 0


def uuid7() -> uuid.UUID:
    """A new id that sorts after every id this process made before.

    48 bits of milliseconds, a 42-bit counter that starts at random in each
    millisecond and grows within it, and 32 random bits. `uuid.uuid7` of
    Python 3.14 has the same layout; this can go once the project requires it.
    """
    global _last_ms, _counter
    with _lock:
        now = time.time_ns() // 1_000_000
        if now > _last_ms:
            _last_ms = now
            # The top bit starts at zero, which leaves room to count up.
            _counter = secrets.randbits(_COUNTER_BITS - 1)
        else:  # the same millisecond, or a clock that went back
            _counter += 1
            if _counter >> _COUNTER_BITS:
                _last_ms += 1
                _counter = secrets.randbits(_COUNTER_BITS - 1)
        ms, counter = _last_ms, _counter
    value = (ms & 0xFFFF_FFFF_FFFF) << 80
    value |= 0x7 << 76
    value |= (counter >> 30) << 64
    value |= 0b10 << 62
    value |= (counter & 0x3FFF_FFFF) << 32
    value |= secrets.randbits(32)
    return uuid.UUID(int=value)
