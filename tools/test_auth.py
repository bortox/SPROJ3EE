#!/usr/bin/env python3
"""CLI test demonstrating nonce-based HMAC-SHA256 auth and role checks."""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lighthouse" / "lib"))
from auth import hmac_sha256_hex  # noqa: E402
from lh_secrets import USERS  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://192.168.4.1"


def get_nonce() -> str:
    with urllib.request.urlopen(f"{BASE}/api/nonce", timeout=5) as r:
        return json.loads(r.read().decode())["nonce"]


def signed_post(username: str, path: str, payload: dict, nonce: str = None):
    nonce = nonce or get_nonce()
    raw = json.dumps(payload)
    sig = hmac_sha256_hex(USERS[username]["key"], f"{nonce}|POST|{path}|{raw}")
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=raw.encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Auth-User": username,
            "X-Auth-Nonce": nonce,
            "X-Auth-Sig": sig,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode()), nonce
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode()), nonce


if __name__ == "__main__":
    s1, b1, n1 = signed_post("operator", "/api/set", {"path": "comm_platform/servo/angle", "value": 45})
    print("1) Operator set servo/angle (expect 200):", s1, b1)

    s2, b2, _ = signed_post("operator", "/api/set", {"path": "lighthouse_tower/emitter/sim", "value": False})
    print("2) Operator set emitter/sim (expect 403 + AUTH_DENIED):", s2, b2)

    s3, b3, _ = signed_post("operator", "/api/set", {"path": "comm_platform/servo/angle", "value": 45}, nonce=n1)
    print("3) Replay same nonce (expect 401):", s3, b3)

    s4, b4, _ = signed_post("admin", "/api/set", {"path": "lighthouse_tower/emitter/sim", "value": False})
    print("4) Admin set emitter/sim (expect 200):", s4, b4)
