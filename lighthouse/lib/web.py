import asyncio
import gc
import os

try:
    import ujson as json
except ImportError:
    import json

from auth import has_role, issue_nonce, verify_signed_request
from data import MIN_SYNCED_EPOCH, _async_yield, history_archive_files, now_epoch_s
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
    if status == 204:
        body = b""
    reason = {
        200: "OK", 204: "No Content", 302: "Found", 400: "Bad Request", 401: "Unauthorized",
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


async def _stream_index(writer, head=False) -> None:
    for p in _INDEX_PATHS:
        try:
            size = os.stat(p)[6]
        except OSError:
            continue
        hdr = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {size}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(hdr)
        await writer.drain()
        if head:
            return
        with open(p, "rb") as f:
            while True:
                chunk = f.read(4096)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        return
    await _send_response(writer, 404, "text/plain", b"index.html not found")


def _history_files() -> list:
    return history_archive_files()


async def _stream_history_download(writer, root) -> None:
    async with root._history_lock:
        await root._flush_all_locked(force=True)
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
                        chunk = f.read(4096)
                        if not chunk:
                            break
                        writer.write(chunk)
                        await writer.drain()
            except OSError:
                continue


def _history_start(history, cutoff):
    """Binary-search the first sample at or after cutoff."""
    lo = 0
    hi = len(history)
    while lo < hi:
        mid = (lo + hi) // 2
        if history[mid][0] < cutoff:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _history_end(history, end):
    """Binary-search the first sample strictly after end."""
    lo = 0
    hi = len(history)
    while lo < hi:
        mid = (lo + hi) // 2
        if history[mid][0] <= end:
            lo = mid + 1
        else:
            hi = mid
    return lo


def _downsample_indices(total, limit):
    """Return evenly spaced indices over the full span, including both ends."""
    if total <= limit:
        return range(total)
    if limit <= 1:
        return (total - 1,)
    return [idx * (total - 1) // (limit - 1) for idx in range(limit)]


async def _flash_history(target, start_ts, end_ts, limit=500):
    """Read matching flash records; return them in chronological order."""
    items = []
    cap = max(2, limit * 2)
    stride = 1
    matched = 0
    last_item = None
    total_lines = 0
    for fpath in _history_files():
        fname = fpath.rsplit("/", 1)[-1]
        if fname != "history.jsonl":
            try:
                max_ts = int(fname.rsplit("_", 1)[1].split(".", 1)[0])
                if start_ts and max_ts < start_ts:
                    continue
            except Exception:
                pass
        try:
            with open(fpath, "r") as f:
                line_no = 0
                for line in f:
                    line_no += 1
                    total_lines += 1
                    if line_no % 200 == 0:
                        await _async_yield()
                    if total_lines % 1000 == 0 and hasattr(gc, "collect"):
                        gc.collect()
                    if target not in line:
                        continue
                    try:
                        rec = json.loads(line)
                        if (rec.get("path") == target and
                                start_ts <= rec.get("ts", 0) <= end_ts):
                            last_item = [rec["ts"], rec["value"]]
                            if matched % stride == 0:
                                items.append(last_item)
                            matched += 1
                            if len(items) >= cap:
                                items = items[::2]
                                stride *= 2
                    except Exception:
                        continue
        except OSError:
            continue
    if last_item is not None and (not items or items[-1] != last_item):
        items.append(last_item)
        if len(items) > cap:
            items = items[::2]
    items.sort(key=lambda item: item[0])
    return items


async def _query_history(root, raw_path: str, mins: int, max_items: int = 500,
                         from_ts=None, to_ts=None, ram_only=False) -> list:
    """Serve the requested window from RAM, using flash only for older samples."""
    target = _normalize_path(raw_path, root.name)
    now = now_epoch_s()
    all_history = from_ts is None and to_ts is None and mins == 0
    if from_ts is not None or to_ts is not None:
        cutoff = int(from_ts) if from_ts is not None else 0
        end_ts = int(to_ts) if to_ts is not None else now
        if cutoff > end_ts:
            return []
    else:
        cutoff = now - mins * 60 if mins > 0 else 0
        end_ts = now
    try:
        _, _, tv = _resolve_node_value(root, raw_path)
    except KeyError:
        return []

    history = tv.history
    count = len(history)
    has_ram_synced = any(history[idx][0] >= MIN_SYNCED_EPOCH for idx in range(count))
    synced_window = all_history and now >= MIN_SYNCED_EPOCH
    if synced_window and has_ram_synced:
        cutoff = MIN_SYNCED_EPOCH
    if ram_only:
        ram_start = _history_start(history, cutoff) if has_ram_synced and now >= MIN_SYNCED_EPOCH else 0
        ram_end = _history_end(history, end_ts)
        ram_start, ram_end = min(ram_start, ram_end), ram_end
        flash_items = []
    else:
        ram_start = _history_start(history, cutoff)
        ram_end = _history_end(history, end_ts)
        flash_items = []
        need_flash = synced_window or count == 0 or (ram_start < count and cutoff < history[ram_start][0])
        if need_flash:
            flash_end = end_ts
            overlap_start = _history_start(history, MIN_SYNCED_EPOCH) if synced_window and has_ram_synced else (count if synced_window else ram_start)
            if overlap_start < count:
                flash_end = min(flash_end, history[overlap_start][0] - 1)
            if synced_window:
                scan_start = MIN_SYNCED_EPOCH
                async with root._history_lock:
                    flash_items = await _flash_history(target, scan_start, flash_end, limit=max_items)
                found_synced_flash = bool(flash_items)
                if has_ram_synced or found_synced_flash:
                    cutoff = MIN_SYNCED_EPOCH
                else:
                    scan_start = 0
                    fallback_end = min(end_ts, history[0][0] - 1) if count else end_ts
                    async with root._history_lock:
                        flash_items = await _flash_history(target, scan_start, fallback_end, limit=max_items)
            else:
                async with root._history_lock:
                    flash_items = await _flash_history(target, cutoff, flash_end, limit=max_items)
            if has_ram_synced and synced_window:
                flash_items = [item for item in flash_items if item[0] >= MIN_SYNCED_EPOCH]
            history = tv.history
            count = len(history)
            ram_start = _history_start(history, cutoff)
            ram_end = _history_end(history, end_ts)
            if ram_start < count:
                flash_items = [item for item in flash_items if item[0] < history[ram_start][0]]
            flash_items.sort(key=lambda item: item[0])

    if ram_only and has_ram_synced and now >= MIN_SYNCED_EPOCH:
        # The cutoff above excludes boot-recovered unsynced entries from RAM views.
        ram_start = _history_start(history, MIN_SYNCED_EPOCH)
        ram_end = _history_end(history, end_ts)

    ram_count = max(0, ram_end - ram_start)
    total = len(flash_items) + ram_count
    items = []
    for idx in _downsample_indices(total, max_items):
        if idx < len(flash_items):
            items.append(flash_items[idx])
        else:
            ts, value = history[ram_start + idx - len(flash_items)]
            items.append([ts, value])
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

        host_only = headers.get("host", "").split(":", 1)[0].strip().lower()
        if method in ("GET", "HEAD") and path == "/favicon.ico":
            await _send_response(writer, 204, "image/x-icon", b"")
            return

        if (method in ("GET", "HEAD") and not path.startswith("/api/") and
                ((host_only and host_only != "192.168.4.1") or path not in ("/", "/index.html"))):
            await _send_response(writer, 302, "text/plain", b"",
                                 "Location: http://192.168.4.1/#/\r\nCache-Control: no-store\r\n")
            return

        if method in ("GET", "HEAD") and path in ("/", "/index.html"):
            headers_sent = True
            await _stream_index(writer, head=(method == "HEAD"))
        elif method == "HEAD":
            await _send_response(writer, 404, "text/plain", b"")
        elif method == "GET" and path == "/api/nonce":
            await _send_json(writer, 200, {"nonce": issue_nonce()}, "Cache-Control: no-store\r\n")
        elif method == "GET" and path == "/api/state":
            await _send_json(writer, 200, {
                "nodes": sys.root.latest_values(),
                "ts": now_epoch_s(),
            }, "Cache-Control: no-store\r\n")
        elif method == "GET" and path == "/api/radar":
            radar = sys.root.children["comm_platform"].children["radar"]
            await _send_json(writer, 200, {
                "angle": radar.values["lidar_angle"].current,
                "distance": radar.values["distance"].current,
                "bins": radar.values["bins"].current,
                "ships": radar.values["ships"].current or [],
            }, "Cache-Control: no-store\r\n")
        elif method == "GET" and path == "/api/history":
            q = _parse_query(qs)
            target = q.get("path", "")
            mins = int(q.get("mins", "0") or "0")
            from_ts = int(q["from"]) if q.get("from") not in (None, "") else None
            to_ts = int(q["to"]) if q.get("to") not in (None, "") else None
            items = await _query_history(sys.root, target, mins, from_ts=from_ts, to_ts=to_ts,
                                         ram_only=q.get("ram") == "1")
            await _send_json(writer, 200, {"path": target, "count": len(items), "items": items, "ts": now_epoch_s()},
                             "Cache-Control: no-store\r\n")
        elif method == "GET" and path == "/api/history/download":
            headers_sent = True
            await _stream_history_download(writer, sys.root)
        elif method == "POST" and path == "/api/history/clear":
            u, r = verify_signed_request(
                headers.get("x-auth-user", ""), headers.get("x-auth-nonce", ""),
                method, path, raw_body, headers.get("x-auth-sig", ""),
            )
            if u is None:
                sys._log("WARN", "AUTH_DENIED", "Unauthorized /api/history/clear", headers.get("x-auth-user", ""))
                await _send_json(writer, 401, {"ok": False, "error": "Unauthorized"})
                return
            if not has_role(r, "operator"):
                sys._log("WARN", "AUTH_DENIED", f"{u}({r}) denied /api/history/clear", u)
                await _send_json(writer, 403, {"ok": False, "error": "Forbidden"})
                return
            await sys.root.clear_history_async(clear_ram=True)
            sys._log("INFO", "HISTORY_CLEARED", f"{u} cleared history", u)
            await _send_json(writer, 200, {"ok": True})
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
            old_now = now_epoch_s()
            req_ts = int(data["epoch_s"])
            target_ts = max(old_now, req_ts) if old_now >= MIN_SYNCED_EPOCH and req_ts < old_now else req_ts
            set_rtc_epoch(target_ts)
            await sys.root.rebase_unsynced_timestamps_async(target_ts, old_now)
            sys._log("INFO", "RTC_ADMIN_SYNC", f"{u} synced RTC", target_ts)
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
    except asyncio.TimeoutError:
        pass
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
