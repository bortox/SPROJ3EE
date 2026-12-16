import asyncio
import os

try:
    import ujson as json
except ImportError:
    import json

from auth import has_role, issue_nonce, verify_signed_request
from data import now_epoch_s
from wifi import set_rtc_epoch

_INDEX_PATHS = ("www/index.html", "lighthouse/www/index.html")
_MAX_BODY_BYTES = 4096
_READ_TIMEOUT_S = 2.0


def _resolve_node_value(root, path: str):
    parts = [p for p in path.split("/") if p]
    if parts and parts[0] == root.name:
        parts = parts[1:]
    if not parts:
        raise KeyError(path)
    node = root
    for folder in parts[:-1]:
        node = node.children[folder]
    key = parts[-1]
    return node, key, node.values[key]


def _normalize_path(full_path: str, root_name: str) -> str:
    p = full_path.strip("/")
    return p if p.startswith(root_name + "/") else f"{root_name}/{p}"


def _url_decode(s: str) -> str:
    s = s.replace("+", " ")
    out = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] == "%" and i + 2 < n:
            try:
                out.append(chr(int(s[i + 1:i + 3], 16)))
                i += 3
                continue
            except ValueError:
                pass
        out.append(s[i])
        i += 1
    return "".join(out)


def _parse_query(qs: str) -> dict:
    out = {}
    for pair in qs.split("&"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            out[_url_decode(k)] = _url_decode(v)
    return out


async def _send_response(writer, status: int, ctype: str, body: bytes, extra_headers: str = "") -> None:
    reason = {
        200: "OK", 400: "Bad Request", 401: "Unauthorized",
        403: "Forbidden", 404: "Not Found", 413: "Payload Too Large",
    }.get(status, "Error")
    hdr = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: {ctype}\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n"
        f"{extra_headers}\r\n"
    ).encode("ascii")
    writer.write(hdr)
    if body:
        writer.write(body)
    await writer.drain()


async def _send_json(writer, status: int, obj, extra_headers: str = "") -> None:
    await _send_response(writer, status, "application/json", json.dumps(obj).encode("utf-8"), extra_headers)


async def _stream_index(writer) -> None:
    for p in _INDEX_PATHS:
        try:
            with open(p, "rb") as f:
                data = f.read()
            await _send_response(writer, 200, "text/html; charset=utf-8", data)
            return
        except OSError:
            continue
    await _send_response(writer, 404, "text/plain", b"index.html not found")


def _history_files() -> list:
    files = []
    try:
        for fname in sorted(os.listdir("/")):
            if fname.startswith("history_") and fname.endswith(".jsonl"):
                files.append("/" + fname)
    except OSError:
        pass
    files.append("/history.jsonl")
    return files


async def _stream_history_download(writer, root) -> None:
    root.flush_all()
    root._history_busy += 1
    try:
        hdr = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: application/x-ndjson\r\n"
            "Content-Disposition: attachment; filename=\"history.jsonl\"\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(hdr)
        await writer.drain()
        for fpath in _history_files():
            try:
                with open(fpath, "rb") as f:
                    while True:
                        chunk = f.read(512)
                        if not chunk:
                            break
                        writer.write(chunk)
                        await writer.drain()
            except OSError:
                continue
    finally:
        root._history_busy -= 1


async def _query_history(root, raw_path: str, mins: int, max_items: int = 500) -> list:
    target = _normalize_path(raw_path, root.name)
    cutoff = (now_epoch_s() - mins * 60) if mins > 0 else 0
    items = []
    root._history_busy += 1
    try:
        for fpath in _history_files():
            if fpath != "/history.jsonl":
                try:
                    max_ts = int(fpath.rsplit("_", 1)[1].split(".", 1)[0])
                    if cutoff and max_ts < cutoff:
                        continue
                except Exception:
                    pass
            try:
                with open(fpath, "r") as f:
                    line_no = 0
                    for line in f:
                        line_no += 1
                        if line_no % 50 == 0:
                            await asyncio.sleep_ms(0)
                        if target not in line:
                            continue
                        try:
                            rec = json.loads(line)
                            if rec.get("path") == target and rec.get("ts", 0) >= cutoff:
                                items.append([rec["ts"], rec["value"]])
                                if len(items) > max_items:
                                    items.pop(0)
                        except Exception:
                            continue
            except OSError:
                continue
        try:
            _, _, tv = _resolve_node_value(root, raw_path)
            tail = tv.history[-tv._unflushed:] if tv._unflushed else []
            for ts, val in tail:
                if ts >= cutoff:
                    items.append([ts, val])
                    if len(items) > max_items:
                        items.pop(0)
        except KeyError:
            pass
    finally:
        root._history_busy -= 1
    return items


async def handle_client(reader, writer, sys) -> None:
    headers_sent = False
    try:
        req_line = await asyncio.wait_for(reader.readline(), _READ_TIMEOUT_S)
        if not req_line:
            return
        parts = req_line.decode("ascii", "ignore").strip().split(" ")
        if len(parts) < 2:
            return
        method, raw_url = parts[0].upper(), parts[1]
        path, _, qs = raw_url.partition("?")

        headers = {}
        while True:
            line = await asyncio.wait_for(reader.readline(), _READ_TIMEOUT_S)
            if not line or line in (b"\r\n", b"\n"):
                break
            if b":" in line:
                k, v = line.decode("ascii", "ignore").split(":", 1)
                headers[k.strip().lower()] = v.strip()

        clen = int(headers.get("content-length", "0") or "0")
        if clen < 0 or clen > _MAX_BODY_BYTES:
            await _send_json(writer, 413, {"ok": False, "error": "Payload too large"})
            return
        raw_body_bytes = await asyncio.wait_for(reader.readexactly(clen), _READ_TIMEOUT_S) if clen > 0 else b""
        raw_body = raw_body_bytes.decode("utf-8")

        if method == "GET" and path == "/":
            headers_sent = True
            await _stream_index(writer)
        elif method == "GET" and path == "/api/nonce":
            await _send_json(writer, 200, {"nonce": issue_nonce()}, "Cache-Control: no-store\r\n")
        elif method == "GET" and path == "/api/state":
            await _send_json(writer, 200, {
                "nodes": sys.root.latest_values(),
                "active_faults": sys.active_faults,
                "ts": now_epoch_s(),
            })
        elif method == "GET" and path == "/api/history":
            q = _parse_query(qs)
            target = q.get("path", "")
            mins = int(q.get("mins", "0") or "0")
            items = await _query_history(sys.root, target, mins)
            await _send_json(writer, 200, {"path": target, "count": len(items), "items": items})
        elif method == "GET" and path == "/api/history/download":
            headers_sent = True
            await _stream_history_download(writer, sys.root)
        elif method == "POST" and path == "/api/time":
            u, r = verify_signed_request(
                headers.get("x-auth-user", ""),
                headers.get("x-auth-nonce", ""),
                method, path, raw_body,
                headers.get("x-auth-sig", ""),
            )
            if u is None:
                sys._log("WARN", "AUTH_DENIED", "Unauthorized /api/time", headers.get("x-auth-user", ""))
                await _send_json(writer, 401, {"ok": False, "error": "Unauthorized"})
                return
            if not has_role(r, "admin"):
                sys._log("WARN", "AUTH_DENIED", f"{u}({r}) denied /api/time", u)
                await _send_json(writer, 403, {"ok": False, "error": "Forbidden"})
                return
            data = json.loads(raw_body or "{}")
            set_rtc_epoch(int(data["epoch_s"]))
            sys._log("INFO", "RTC_ADMIN_SYNC", f"{u} synced RTC", int(data["epoch_s"]))
            await _send_json(writer, 200, {"ok": True, "ts": now_epoch_s()})
        elif method == "POST" and path == "/api/auth/check":
            u, r = verify_signed_request(
                headers.get("x-auth-user", ""),
                headers.get("x-auth-nonce", ""),
                method, path, raw_body,
                headers.get("x-auth-sig", ""),
            )
            if u is None:
                sys._log("WARN", "AUTH_DENIED", "Invalid auth check", headers.get("x-auth-user", ""))
                await _send_json(writer, 401, {"ok": False, "error": "Unauthorized"})
            else:
                await _send_json(writer, 200, {"ok": True, "username": u, "role": r})
        elif method == "POST" and path == "/api/set":
            u, r = verify_signed_request(
                headers.get("x-auth-user", ""),
                headers.get("x-auth-nonce", ""),
                method, path, raw_body,
                headers.get("x-auth-sig", ""),
            )
            if u is None:
                sys._log("WARN", "AUTH_DENIED", "Invalid signature/nonce on /api/set", headers.get("x-auth-user", ""))
                await _send_json(writer, 401, {"ok": False, "error": "Unauthorized"})
                return
            data = json.loads(raw_body or "{}")
            tpath = data.get("path", "")
            try:
                node, key, tv = _resolve_node_value(sys.root, tpath)
            except KeyError:
                await _send_json(writer, 404, {"ok": False, "error": "Unknown path"})
                return
            if not has_role(r, getattr(tv, "role", "operator")):
                sys._log("WARN", "AUTH_DENIED", f"{u}({r}) denied {tpath}", tpath)
                await _send_json(writer, 403, {"ok": False, "error": "Forbidden"})
                return
            if not tv.settable:
                await _send_json(writer, 403, {"ok": False, "error": "Value is read-only"})
                return
            setattr(node, key, data.get("value"))
            sys._log("INFO", "VALUE_SET", f"{u}({r}) set {tpath}", data.get("value"))
            await _send_json(writer, 200, {"ok": True, "path": tpath, "value": tv.current})
        else:
            await _send_response(writer, 404, "text/plain", b"Not Found")
    except Exception as exc:
        if not headers_sent:
            try:
                await _send_json(writer, 400, {"ok": False, "error": str(exc)})
            except Exception:
                pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def start_web_server(sys, port: int = 80):
    return await asyncio.start_server(lambda r, w: handle_client(r, w, sys), "0.0.0.0", port)
