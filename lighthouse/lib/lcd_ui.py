import time

from default_values import (
    LCD_ERROR_MS,
    LCD_ROTATE_MS,
    SCAN_MAX_DEG,
    SCAN_MIN_DEG,
    TABLE_MAX_MM,
)

# Custom 5x8 glyphs for 20x4 radar bars and sweep cursor
_GLYPHS = (
    (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1F),  # 0: empty + floor
    (0x00, 0x00, 0x00, 0x00, 0x00, 0x1F, 0x1F, 0x1F),  # 1: far bar
    (0x00, 0x00, 0x00, 0x1F, 0x1F, 0x1F, 0x1F, 0x1F),  # 2: mid bar
    (0x1F, 0x1F, 0x1F, 0x1F, 0x1F, 0x1F, 0x1F, 0x1F),  # 3: near/full bar
    (0x04, 0x0E, 0x1F, 0x00, 0x00, 0x00, 0x00, 0x1F),  # 4: sweep cursor
)


def _pad20(text: str) -> str:
    if len(text) >= 20:
        return text[:20]
    return text + (" " * (20 - len(text)))


class LcdController:
    """Buttonless 20x4 LCD UI with AUTO rotation, radar view, and fault blinking."""

    MODES = ("AUTO", "RADAR", "VALUES", "ERRORS")

    def __init__(self, lcd) -> None:
        self.lcd = lcd
        self.mode = "AUTO"
        self._cache = ["", "", "", ""]
        self._next_row = 0
        self._phase_start_ms = time.ticks_ms()
        self._phase_idx = 0
        if self.lcd is not None:
            for idx, bitmap in enumerate(_GLYPHS):
                self.lcd.create_char(idx, list(bitmap))

    def set_mode(self, mode: str) -> str:
        mode = str(mode).upper()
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
        servo = sys.root.children["comm_platform"].children["servo"]
        bins = radar.bins or [TABLE_MAX_MM] * 18
        span = max(1, SCAN_MAX_DEG - SCAN_MIN_DEG)
        cur_col = min(17, max(0, int((servo.angle - SCAN_MIN_DEG) * 18 / span)))

        # Map each of the 18 sweep bins to height 0..3 across rows 0..2
        rows = [[" "] * 20 for _ in range(3)]
        for col, d in enumerate(bins[:18]):
            level = 0
            if 20 <= d < 500:
                level = 3
            elif 500 <= d < 1200:
                level = 2
            elif 1200 <= d < TABLE_MAX_MM:
                level = 1

            for r in range(3):
                inv = 2 - r
                if level > inv:
                    rows[r][col] = chr(3)
                elif level == inv and level > 0:
                    rows[r][col] = chr(level)
                elif r == 2:
                    rows[r][col] = chr(4 if col == cur_col else 0)

        lines = ["".join(r) for r in rows]
        dist = radar.distance if radar.distance is not None else 0
        sc = radar.ship_count if radar.ship_count is not None else 0
        status = f"{int(servo.angle):03d}d {int(dist):04d}mm S:{sc}"
        lines.append(self._with_badge(status, badge))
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
        return [
            _pad20(f"{lvl} [{cur_idx + 1}/{len(codes)}]"),
            _pad20(code),
            _pad20(str(f["msg"])),
            _pad20(f"val: {f['val']}"),
        ]

    def render(self, sys) -> None:
        if self.lcd is None:
            return
        now_ms = time.ticks_ms()
        blink_on = ((now_ms // 500) % 2) == 0
        af = sys.active_faults
        badge = self._fault_badge(af, blink_on)

        if self.mode == "RADAR":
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
        else:  # AUTO: 0=Radar, 1..3=Values P1..P3, 4..=Active Faults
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

        for i in range(4):
            row = (self._next_row + i) % 4
            text = lines[row]
            if text != self._cache[row]:
                try:
                    self.lcd.print_line(text, row)
                    self._cache[row] = text
                    sys.fault("LCD_IO_ERROR", False, "ERROR", "", None)
                except OSError:
                    sys.fault("LCD_IO_ERROR", True, "ERROR", "LCD write failed", row)
                self._next_row = (row + 1) % 4
                break  # Round-robin 1 dirty row per tick (~34 ms) to avoid starving rows 1..3
