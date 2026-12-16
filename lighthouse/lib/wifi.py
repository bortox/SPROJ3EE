import time
import asyncio
import socket
import network
from machine import RTC
from default_values import AP_SSID, AP_PASSWORD, STA_SSID, STA_PASSWORD

# MicroPython ESP32 uses 2000-01-01 as epoch 0; Unix uses 1970-01-01.
_EPOCH_OFFSET = 946684800 if time.gmtime(0)[0] == 2000 else 0


def set_rtc_epoch(epoch_s: int) -> None:
    """Set the hardware RTC from a Unix epoch timestamp (seconds since 1970, >= 2000-01-01)."""
    ep = int(epoch_s)
    if ep < 946684800:
        raise ValueError("epoch_s must be >= 946684800 (2000-01-01)")
    yr, mo, md, hr, mi, sc, wd, _ = time.gmtime(ep - _EPOCH_OFFSET)
    RTC().datetime((yr, mo, md, wd, hr, mi, sc, 0))


def create_network(
    ssid: str = AP_SSID,
    password: str = AP_PASSWORD,
    sta_ssid: str = STA_SSID,
    sta_password: str = STA_PASSWORD,
    sta_timeout_s: int = 5,
):
    """Bring up optional STA (for boot-time NTP sync) and the local AP."""
    ntp_synced = False
    ntp_err = None
    sta = None

    if sta_ssid:
        sta = network.WLAN(network.STA_IF)
        sta.active(False)
        time.sleep_ms(100)
        sta.active(True)

        sta.connect(sta_ssid, sta_password)
        deadline = time.ticks_add(time.ticks_ms(), sta_timeout_s * 1000)
        while not sta.isconnected() and time.ticks_diff(deadline, time.ticks_ms()) > 0:
            time.sleep_ms(100)

        if sta.isconnected():
            try:
                import ntptime
                ntptime.settime()
                ntp_synced = True
            except Exception as exc:
                ntp_err = str(exc)
            finally:
                try:
                    sta.disconnect()
                except OSError:
                    pass
                sta.active(False)
                time.sleep_ms(100)
        else:
            ntp_err = "STA connection timeout"
            # Stop background scanning so AP_IF can start cleanly
            try:
                sta.disconnect()
            except OSError:
                pass
            sta.active(False)
            time.sleep_ms(100)

    ap = network.WLAN(network.AP_IF)
    ap.active(False)
    time.sleep_ms(100)
    ap.active(True)
    if password and len(password) >= 8:
        ap.config(essid=ssid, password=password, authmode=network.AUTH_WPA_WPA2_PSK)
    else:
        ap.config(essid=ssid, authmode=network.AUTH_OPEN)

    return ap, sta, ntp_synced, ntp_err


async def start_captive_dns(ap_ip="192.168.4.1"):
    """Run a small wildcard A-record DNS responder for the captive AP."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    sock.bind(("0.0.0.0", 53))
    ip = bytes(int(part) for part in ap_ip.split("."))
    processed = 0
    try:
        while True:
            try:
                query, addr = sock.recvfrom(512)
                if len(query) < 17:
                    continue
                offset = 12
                while offset < len(query) and query[offset] != 0:
                    size = query[offset]
                    if size & 0xC0 or offset + size + 1 >= len(query):
                        break
                    offset += size + 1
                if offset + 5 > len(query) or query[offset] != 0:
                    continue
                qend = offset + 5
                qtype = query[offset + 1:offset + 3]
                qclass = query[offset + 3:offset + 5]
                if qclass != b"\x00\x01":
                    continue
                if qtype == b"\x00\x01":
                    header = query[:2] + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
                    answer = b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + ip
                    sock.sendto(header + query[12:qend] + answer, addr)
                else:
                    header = query[:2] + b"\x81\x80\x00\x01\x00\x00\x00\x00\x00\x00"
                    sock.sendto(header + query[12:qend], addr)
                processed += 1
                if processed % 8 == 0:
                    await asyncio.sleep_ms(0)
            except OSError as exc:
                if getattr(exc, "errno", None) not in (11, 35, 10035):
                    raise
                await asyncio.sleep_ms(20)
    finally:
        sock.close()
