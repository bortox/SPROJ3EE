import os

try:
    import uhashlib as _hashlib
except ImportError:
    import hashlib as _hashlib

try:
    import ubinascii as _binascii
except ImportError:
    import binascii as _binascii

try:
    from lh_secrets import USERS
except ImportError:
    USERS = {
        "operator": {"key": "lh-op-demo-key-2026", "role": "operator"},
        "admin": {"key": "lh-admin-demo-2026", "role": "admin"},
    }

ROLES = {"viewer": 0, "operator": 1, "admin": 2}
MAX_NONCES = 24
_NONCES = []  # FIFO bounded single-use hex nonces


def _const_eq(a: bytes, b: bytes) -> bool:
    if len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a, b):
        diff |= x ^ y
    return diff == 0


def hmac_sha256_hex(key: str, message: str) -> str:
    """RFC 2104 HMAC-SHA256 returning lowercase hex using MicroPython-safe modules."""
    key_b = key.encode("utf-8") if isinstance(key, str) else key
    msg_b = message.encode("utf-8") if isinstance(message, str) else message
    if len(key_b) > 64:
        key_b = _hashlib.sha256(key_b).digest()
    key_b = key_b + b"\x00" * (64 - len(key_b))
    o_pad = bytes(b ^ 0x5C for b in key_b)
    i_pad = bytes(b ^ 0x36 for b in key_b)
    inner = _hashlib.sha256(i_pad + msg_b).digest()
    digest = _hashlib.sha256(o_pad + inner).digest()
    return _binascii.hexlify(digest).decode("ascii").lower()


def issue_nonce() -> str:
    """Generate a single-use 12-byte hex nonce, evicting oldest if at capacity."""
    nonce = _binascii.hexlify(os.urandom(12)).decode("ascii").lower()
    if len(_NONCES) >= MAX_NONCES:
        _NONCES.pop(0)
    _NONCES.append(nonce)
    return nonce


def consume_nonce(nonce: str) -> bool:
    """Consume nonce once; returns True if valid and active, False otherwise."""
    if not nonce:
        return False
    for idx, active in enumerate(_NONCES):
        if _const_eq(active.encode("ascii"), nonce.encode("ascii")):
            _NONCES.pop(idx)
            return True
    return False


def has_role(caller_role: str, required_role: str) -> bool:
    """Compare caller_role against required_role (viewer < operator < admin)."""
    if required_role is None:
        return True
    return ROLES.get(caller_role, -1) >= ROLES.get(required_role, 99)


def verify_signed_request(
    username: str,
    nonce: str,
    method: str,
    path: str,
    raw_body: str,
    sig: str,
):
    """Verify single-use nonce + HMAC-SHA256 signature; return (username, role) or (None, None)."""
    if not username or not nonce or not sig:
        return None, None
    user = USERS.get(username)
    if user is None:
        consume_nonce(nonce)
        return None, None
    if not consume_nonce(nonce):
        return None, None
    payload = f"{nonce}|{method.upper()}|{path}|{raw_body}"
    expected = hmac_sha256_hex(user["key"], payload)
    if _const_eq(expected.encode("ascii"), sig.lower().encode("ascii")):
        return username, user["role"]
    return None, None
