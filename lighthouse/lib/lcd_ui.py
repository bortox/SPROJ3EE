import time

from default_values import (
    IR_TOO_NEAR_MM,
    LIDAR_CROSSTALK_MM,
    LCD_ERROR_MS,
    LCD_ROTATE_MS,
)
from radar import get_board_edge_dist_mm


def _pad20(text: str) -> str:
    if len(text) >= 20:
        return text[:20]
    return text + (" " * (20 - len(text)))


def _wrap20(text: str, line_count: int = 2) -> list:
    """Word-wrap text into at most two 20-character LCD lines."""
    words = str(text or "").split()
    out = []
    current = ""
    for word in words:
        if len(out) >= line_count:
            break
        if len(word) > 20:
            if current:
                out.append(current)
                current = ""
            while len(word) > 20 and len(out) < line_count:
                out.append(word[:20])
                word = word[20:]
            if len(out) >= line_count:
                break
            current = word
        elif not current:
            current = word
        elif len(current) + 1 + len(word) <= 20:
            current = current + " " + word
        else:
            out.append(current)
            current = word
    if len(out) < line_count and current:
        out.append(current)
    while len(out) < line_count:
        out.append("")
    return [_pad20(item) for item in out[:line_count]]


class LcdController:
    """Buttonless 20x4 LCD UI with AUTO rotation, LIDAR view, and fault blinking."""

    MODES = ("AUTO", "LIDAR", "VALUES", "ERRORS")

    def __init__(self, lcd) -> None:
        self.lcd = lcd
        self.mode = "AUTO"
        self._cache = ["", "", "", ""]
        self.last_lines = ["", "", "", ""]
        self._phase_start_ms = time.ticks_ms()
        self._phase_idx = 0

    def set_mode(self, mode: str) -> str:
        mode = str(mode).upper()
        if mode == "RADAR":
            mode = "LIDAR"
        if mode not in self.MODES:
            raise ValueError("Invalid LCD mode")
        self.mode = mode
        self._phase_idx = 0
        self._phase_start_ms = time.ticks_ms()
        return mode

    def _fault_badge(self, active_faults: dict, blink_on: bool) -> str:
        w = sum(1 for f in active_faults.values() if f["level"] == "WARN")
        e = sum(1 for f in active_faults.values() if f["level"] == "ERROR")
        if not w and not e:
            return ""
        badge = (f"{w}W" if w else "") + (f"{e}E" if e else "")
        return badge if blink_on else (" " * len(badge))

    def _with_badge(self, left_text: str, badge: str) -> str:
        if not badge:
            return _pad20(left_text)
        avail = 20 - len(badge) - 1
        s = left_text[:avail]
        return _pad20(s + (" " * (avail - len(s))) + " " + badge)

    def _blink_val(self, text: str, fault_codes, active_faults: dict, blink_on: bool) -> str:
        if not blink_on and any(c in active_faults for c in fault_codes):
            return " " * len(text)
        return text

    def _render_radar(self, sys, badge: str) -> list:
        radar = sys.root.children["comm_platform"].children["radar"]
        angles = list(radar.values["lidar_angle"].history.iter_tail(4))
        distances = list(radar.values["distance"].history.iter_tail(4))
        count = min(len(angles), len(distances))
        lines = [_pad20("") for _ in range(4)]
        for i in range(count):
            angle = angles[len(angles) - count + i][1]
            dist = distances[len(distances) - count + i][1]
            angle = 0 if angle is None else float(angle)
            dist_mm = 0 if dist is None else int(dist)
            if LIDAR_CROSSTALK_MM <= dist_mm < IR_TOO_NEAR_MM:
                bar = "###"
            elif IR_TOO_NEAR_MM <= dist_mm < 450:
                bar = "## "
            elif 450 <= dist_mm < get_board_edge_dist_mm(angle):
                bar = "#  "
            else:
                bar = "   "
            text = f"{int(angle):03d}d {min(9999, max(0, dist_mm)):4d}mm {bar}"
            row = 4 - count + i
            lines[row] = self._with_badge(text, badge) if row == 3 else _pad20(text)
        return lines

    def _render_values(self, sys, page: int, badge: str, blink_on: bool) -> list:
        af = sys.active_faults
        tower = sys.root.children["lighthouse_tower"]
        env = tower.children["env"]
        em = tower.children["emitter"]
        plat = sys.root.children["comm_platform"]
        servo = plat.children["servo"]
        radar = plat.children["radar"]
        ir_n = plat.children["ir"]
        board = sys.root.children["board"]
        wifi_n = sys.root.children["user_interaction"].children["wifi"]

        if page == 0:
            t_s = "--.-" if env.temp is None else f"{env.temp:4.1f}"
            h_s = "--.-" if env.humidity is None else f"{env.humidity:4.1f}"
            l_s = "-----" if em.ldr is None else f"{int(em.ldr):5d}"
            t_s = self._blink_val(t_s, ("TEMP_RAIL", "CC2D23_FAIL", "TEMP_SPIKE"), af, blink_on)
            h_s = self._blink_val(h_s, ("HUMIDITY_RAIL", "FOG_RISK", "HUMIDITY_SPIKE"), af, blink_on)
            l_s = self._blink_val(l_s, ("LDR_INVALID", "LDR_STUCK"), af, blink_on)
            fog = "ON " if em.fog_override else "OFF"
            m_ok = "OK" if em.led_main_ok else "NO"
            s_ok = "OK" if em.led_sec_ok else "NO"
            return [
                _pad20(f"Temp: {t_s} C"),
                _pad20(f"Hum : {h_s} %RH"),
                _pad20(f"LDR : {l_s} Fog:{fog}"),
                self._with_badge(f"Main:{m_ok} Sec:{s_ok}", badge),
            ]
        if page == 1:
            ang_s = f"{servo.angle:5.1f}"
            d_s = "----" if radar.distance is None else f"{int(radar.distance):4d}"
            sc_s = str(radar.ship_count or 0)
            d_s = self._blink_val(d_s, ("TOO_CLOSE", "RANGE_CROSSTALK", "VL53L0X_FAIL"), af, blink_on)
            sc_s = self._blink_val(sc_s, ("FLEET_COUNT_MISMATCH",), af, blink_on)
            ir_s = "--" if not ir_n.last_tx else f"0x{ir_n.last_tx['cmd']:02X}"
            mode_s = "SIM" if sys.root.children["system"].sim_all else "MIX"
            return [
                _pad20(f"Servo: {ang_s} deg"),
                _pad20(f"Dist : {d_s} mm"),
                _pad20(f"Ships: {sc_s}   IR:{ir_s}"),
                self._with_badge(f"Mode:{mode_s}", badge),
            ]
        mcu_s = "--" if board.mcu_temp is None else f"{int(board.mcu_temp):2d}"
        ram_s = "--" if board.ram_free is None else f"{int(board.ram_free)}"
        fl_s = "--" if board.flash_free is None else f"{int(board.flash_free)}"
        mcu_s = self._blink_val(mcu_s, ("MCU_TEMP_HIGH", "MCU_TEMP_CRITICAL", "MCU_TEMP_MISSING"), af, blink_on)
        ram_s = self._blink_val(ram_s, ("RAM_LOW", "RAM_CRITICAL"), af, blink_on)
        fl_s = self._blink_val(fl_s, ("FLASH_LOW", "FLASH_CRITICAL"), af, blink_on)
        ap_s = "OK" if wifi_n.active else "NO"
        ntp_s = "OK" if wifi_n.ntp_synced else "NO"
        return [
            _pad20(f"MCU:{mcu_s}C RAM:{ram_s}K"),
            _pad20(f"Flash:{fl_s}K"),
            _pad20(f"AP:{ap_s} Clients:{wifi_n.clients or 0}"),
            self._with_badge(f"NTP:{ntp_s}", badge),
        ]

    def _render_errors(self, active_faults: dict, idx: int) -> list:
        if not active_faults:
            return [
                _pad20("SYSTEM STATUS"),
                _pad20("No active faults"),
                _pad20(""),
                _pad20(""),
            ]
        codes = sorted(active_faults)
        cur_idx = idx % len(codes)
        code = codes[cur_idx]
        f = active_faults[code]
        lvl = "ERR" if f["level"] == "ERROR" else "WRN"
        msg_lines = _wrap20(str(f.get("msg", "")))
        return [
            _pad20(f"{lvl} [{cur_idx + 1}/{len(codes)}]"),
            _pad20(code),
            msg_lines[0],
            msg_lines[1],
        ]

    def render(self, sys) -> None:
        now_ms = time.ticks_ms()
        blink_on = ((now_ms // 500) % 2) == 0
        af = sys.active_faults
        badge = self._fault_badge(af, blink_on)

        if self.mode in ("LIDAR", "RADAR"):
            lines = self._render_radar(sys, badge)
        elif self.mode == "ERRORS":
            if time.ticks_diff(now_ms, self._phase_start_ms) >= LCD_ERROR_MS:
                self._phase_start_ms = now_ms
                self._phase_idx += 1
            lines = self._render_errors(af, self._phase_idx)
        elif self.mode == "VALUES":
            if time.ticks_diff(now_ms, self._phase_start_ms) >= LCD_ROTATE_MS:
                self._phase_start_ms = now_ms
                self._phase_idx = (self._phase_idx + 1) % 3
            lines = self._render_values(sys, self._phase_idx, badge, blink_on)
        else:  # AUTO: 0=LIDAR, 1..3=Values P1..P3, 4..=Active Faults
            n_err = len(af)
            total_phases = 4 + n_err
            dur = 4000 if self._phase_idx == 0 else (LCD_ROTATE_MS if self._phase_idx < 4 else LCD_ERROR_MS)
            if time.ticks_diff(now_ms, self._phase_start_ms) >= dur:
                self._phase_start_ms = now_ms
                self._phase_idx = (self._phase_idx + 1) % total_phases
            if self._phase_idx == 0:
                lines = self._render_radar(sys, badge)
            elif self._phase_idx < 4:
                lines = self._render_values(sys, self._phase_idx - 1, badge, blink_on)
            else:
                lines = self._render_errors(af, self._phase_idx - 4)

        self.last_lines = lines
        try:
            sys.lcd_node.values["screen"].update(lines)
        except (AttributeError, KeyError):
            pass
        if self.lcd is None:
            return
        for row in range(4):
            text = lines[row]
            if text != self._cache[row]:
                try:
                    self.lcd.print_line(text, row)
                    self._cache[row] = text
                    sys.fault("LCD_IO_ERROR", False, "ERROR", "", None)
                except OSError:
                    sys.fault("LCD_IO_ERROR", True, "ERROR", "LCD write failed", row)
