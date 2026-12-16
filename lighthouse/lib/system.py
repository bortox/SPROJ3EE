import time
from machine import Pin

from board import Board
from cc2d23 import CC2D23
from data import EventLog, Node, TrackedValue, now_epoch_s
from default_values import (
    IR_DEVICE_ID,
    LH_LDR_MAX_VALUE,
    LH_LDR_MIN_VALUE,
    LH_RH_FOG_THRESHOLD,
    SCAN_MAX_DEG,
    SCAN_MIN_DEG,
    SCAN_STEP_DEG,
)
from i2c_lcd import LCD
from ir import NEC
from lcd_ui import LcdController
from light import LighthouseEmitter
from radar import ShipDetector
from servo import DAC121, Servo
from sim import (
    DriverSlot,
    SimCC2D23,
    SimEmitter,
    SimNEC,
    SimServo,
    SimVL53L0X,
    SimWorld,
)
from vl53l0x import VL53L0X


_HISTORY_FAST = 120000   # sampled every radar/emitter tick
_HISTORY_SLOW = 40000    # sampled every environment/DAC poll
_HISTORY_BOARD = 10000   # sampled every board/Wi-Fi poll
_HISTORY_SWEEP = 20000   # one ship count per radar sweep


def find_tracker(root: Node, path: str):
    """Resolve 'folder/.../value' inside a nested Node tree."""
    parts = [p for p in path.split("/") if p]
    if parts and parts[0] == root.name:
        parts = parts[1:]
    node = root
    for folder in parts[:-1]:
        node = node.children[folder]
    return node.values[parts[-1]]


def _fog_on(sys, _value):
    sys.emitter_node.fog_override = True


def _fog_off(sys, _value):
    sys.emitter_node.fog_override = False


RULES = (
    ("board/mcu_temp", "ERROR", "MCU_TEMP_MISSING", "MCU temperature unavailable",
     lambda v: v is None, lambda v: v is not None, None, None),
    ("board/mcu_temp", "WARN", "MCU_TEMP_HIGH", "MCU temperature above 75 C",
     lambda v: v is not None and 75 < v <= 85, lambda v: v is not None and v <= 75, None, None),
    ("board/mcu_temp", "ERROR", "MCU_TEMP_CRITICAL", "MCU temperature above 85 C",
     lambda v: v is not None and v > 85, lambda v: v is not None and v <= 85, None, None),
    ("board/ram_free", "ERROR", "RAM_CRITICAL", "Free RAM below 30 KB",
     lambda v: v < 30, lambda v: v >= 30, None, None),
    ("board/ram_free", "WARN", "RAM_LOW", "Free RAM below 500 KB",
     lambda v: 30 <= v < 500, lambda v: v >= 500, None, None),
    ("board/flash_free", "ERROR", "FLASH_CRITICAL", "Free flash below 32 KB",
     lambda v: v < 32, lambda v: v >= 32, None, None),
    ("board/flash_free", "WARN", "FLASH_LOW", "Free flash below 500 KB",
     lambda v: 32 <= v < 500, lambda v: v >= 500, None, None),
    ("lighthouse_tower/env/temp", "ERROR", "TEMP_RAIL", "Temperature outside sensor range",
     lambda v: v < -35 or v > 120, lambda v: -35 <= v <= 120, None, None),
    ("lighthouse_tower/env/humidity", "ERROR", "HUMIDITY_RAIL", "Humidity outside sensor range",
     lambda v: v <= 0 or v >= 99.9, lambda v: 0 < v < 99.9, None, None),
    ("lighthouse_tower/env/humidity", "WARN", "FOG_RISK", "Humidity indicates fog risk",
     lambda rh: rh > LH_RH_FOG_THRESHOLD, lambda rh: rh < (LH_RH_FOG_THRESHOLD - 5),
     _fog_on, _fog_off),
    ("comm_platform/radar/distance", "ERROR", "TOO_CLOSE", "Object closer than 400 mm",
     lambda d: 20 <= d < 400, lambda d: d > 450, None, None),
    ("comm_platform/radar/distance", "WARN", "RANGE_CROSSTALK", "Range below 20 mm floor",
     lambda d: d < 20, lambda d: d >= 20, None, None),
    ("comm_platform/radar/ship_count", "WARN", "FLEET_COUNT_MISMATCH", "Expected 2 ships on table",
     lambda c: c != 2, lambda c: c == 2, None, None),
    ("user_interaction/wifi/active", "ERROR", "WIFI_AP_DOWN", "Wi-Fi AP is inactive",
     lambda ok: not ok, lambda ok: bool(ok), None, None),
)


class LighthouseSystem:
    """Central nested Node tree, DriverSlot HAL/Sim wiring, rules, and radar loop."""

    DEFAULT_PINS = {
        "ldr_in": 1, "led_main_in": 2, "led_sec_in": 3, "emitter_backup": 4,
        "servo_backup": 5, "ir_tx": 6,
    }

    def __init__(self, ap=None, sta=None, ntp_synced: bool = False, ntp_err=None, pins=None) -> None:
        self.pins = pins or self.DEFAULT_PINS
        self.board = Board()
        self.world = SimWorld()
        self.detector = ShipDetector()
        self.active_faults = {}
        self._ap = ap
        self._sta = sta
        self._ntp_synced = ntp_synced
        self._ntp_err = ntp_err
        self._prev_temp = None
        self._prev_humidity = None
        self._stuck_ldr_count = 0
        self._scan_angle = SCAN_MIN_DEG
        self._scan_dir = 1
        self._ir_queue = []
        self._ir_last_ms = None

        self.root = Node("lighthouse")
        self._build_tree()
        self._init_drivers()
        self._bind_rules()
        self._boot_log()

    def _build_tree(self) -> None:
        sys_n = self.root.add_node(Node("system"))
        self.log = sys_n.add_value("log", EventLog(maxlen=60, label="System Log"))
        sys_n.add_value("active_faults", TrackedValue(initial=self.active_faults, maxlen=10, label="Active Faults", persist=False))
        self.sim_all_tv = sys_n.add_value("sim_all", TrackedValue(
            initial=True, settable=True, on_set=self._set_sim_all, label="Simulate All", role="admin",
        ))

        b_n = self.root.add_node(Node("board"))
        b_n.add_value("mcu_temp", TrackedValue(label="MCU Temp", unit="C", maxlen=_HISTORY_BOARD))
        b_n.add_value("ram_free", TrackedValue(label="Free RAM", unit="KB", maxlen=_HISTORY_BOARD))
        b_n.add_value("flash_free", TrackedValue(label="Free Flash", unit="KB", maxlen=_HISTORY_BOARD))
        b_n.add_value("i2c_devices", EventLog(maxlen=10, label="I2C Devices"))

        tower = self.root.add_node(Node("lighthouse_tower"))
        self.env_node = tower.add_node(Node("env"))
        self.env_node.add_value("temp", TrackedValue(maxlen=_HISTORY_SLOW, label="Temperature", unit="C"))
        self.env_node.add_value("humidity", TrackedValue(maxlen=_HISTORY_SLOW, label="Humidity", unit="%RH"))
        self.env_sim_tv = self.env_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("env", v),
            label="Simulated", role="admin",
        ))

        self.emitter_node = tower.add_node(Node("emitter"))
        self.emitter_node.add_value("ldr", TrackedValue(maxlen=_HISTORY_FAST, label="Ambient Light", unit="raw"))
        self.emitter_node.add_value("led_main_ok", TrackedValue(maxlen=250, label="Main LED OK", persist=False))
        self.emitter_node.add_value("led_sec_ok", TrackedValue(maxlen=250, label="Secondary LED OK", persist=False))
        self.emitter_node.add_value("fog_override", TrackedValue(
            initial=False, settable=True, on_set=self._set_fog_override, label="Fog Override",
        ))
        self.emitter_node.add_value("backup_override", TrackedValue(
            initial=False, settable=True, on_set=self._set_emitter_backup, label="Emitter Backup",
        ))
        self.emitter_node.add_value("backup_pwm_active", TrackedValue(initial=False, maxlen=250, label="Backup PWM", persist=False))
        self.em_sim_tv = self.emitter_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("emitter", v),
            label="Simulated", role="admin",
        ))

        plat = self.root.add_node(Node("comm_platform"))
        self.servo_node = plat.add_node(Node("servo"))
        self.servo_node.add_value("angle", TrackedValue(
            initial=0.0, maxlen=_HISTORY_FAST, settable=True, on_set=self._set_servo_angle, label="Servo Angle", unit="deg",
        ))
        self.servo_node.add_value("dac_readback", TrackedValue(maxlen=_HISTORY_SLOW, label="DAC Readback", unit="deg"))
        self.servo_node.add_value("backup_override", TrackedValue(
            initial=False, settable=True, on_set=self._set_servo_backup, label="Servo Backup",
        ))
        self.servo_node.add_value("backup_enabled", TrackedValue(initial=False, label="Backup Active"))
        self.servo_sim_tv = self.servo_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("servo", v),
            label="Simulated", role="admin",
        ))

        self.radar_node = plat.add_node(Node("radar"))
        self.radar_node.add_value("distance", TrackedValue(maxlen=_HISTORY_FAST, label="Range", unit="mm"))
        self.radar_node.add_value("lidar_angle", TrackedValue(initial=SCAN_MIN_DEG, label="Last Lidar Angle", unit="deg"))
        self.radar_node.add_value("ship_count", TrackedValue(initial=0, maxlen=_HISTORY_SWEEP, label="Ships Detected"))
        self.radar_node.add_value("ships", EventLog(maxlen=20, label="Detected Ships"))
        self.radar_node.add_value("bins", TrackedValue(initial=[2000] * 18, maxlen=5, label="Radar Bins", persist=False))
        self.radar_sim_tv = self.radar_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("radar", v),
            label="Simulated", role="admin",
        ))

        self.ir_node = plat.add_node(Node("ir"))
        self.ir_node.add_value("last_tx", EventLog(maxlen=20, label="Last IR Tx"))
        self.ir_sim_tv = self.ir_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("ir", v),
            label="Simulated", role="admin",
        ))

        ui_n = self.root.add_node(Node("user_interaction"))
        self.lcd_node = ui_n.add_node(Node("lcd"))
        self.lcd_node.add_value("mode", TrackedValue(
            initial="AUTO", settable=True, on_set=self._set_lcd_mode, label="LCD Mode",
        ))
        self.lcd_node.add_value("connected", TrackedValue(initial=False, label="LCD Connected"))
        self.lcd_node.add_value("backlight", TrackedValue(
            initial=True, settable=True, on_set=self._set_lcd_backlight, label="LCD Backlight",
        ))

        self.wifi_node = ui_n.add_node(Node("wifi"))
        self.wifi_node.add_value("active", TrackedValue(initial=bool(self._ap), label="AP Active"))
        self.wifi_node.add_value("clients", TrackedValue(initial=0, label="Wi-Fi Clients"))
        self.wifi_node.add_value("ntp_synced", TrackedValue(initial=self._ntp_synced, label="NTP Synced"))

    def _init_drivers(self) -> None:
        i2c = self.board.i2c
        devs = self.board.scan_i2c()
        self.root.children["board"].values["i2c_devices"].update(devs)

        hw_cc2d = self._probe(devs, 0x28, lambda: CC2D23(i2c), "CC2D23")
        hw_lidar = self._probe(devs, 0x29, lambda: self._start_lidar(i2c), "VL53L0X")
        hw_servo = self._probe(devs, 0x0D, lambda: Servo(DAC121(i2c), self.pins["servo_backup"]), "DAC121")
        hw_emitter = LighthouseEmitter(
            self.pins["ldr_in"], self.pins["led_main_in"],
            self.pins["led_sec_in"], self.pins["emitter_backup"],
        )
        hw_ir = NEC(Pin(self.pins["ir_tx"], Pin.OUT))

        # Only allow switching to live mode (settable=True) if hardware is present
        self.env_sim_tv.settable = hw_cc2d is not None
        self.em_sim_tv.settable = True
        self.servo_sim_tv.settable = hw_servo is not None
        self.radar_sim_tv.settable = hw_lidar is not None
        self.ir_sim_tv.settable = True
        self._sim_tvs = (self.env_sim_tv, self.em_sim_tv, self.servo_sim_tv, self.radar_sim_tv, self.ir_sim_tv)

        self.cc2d = DriverSlot(hw_cc2d, SimCC2D23(self.world), self.env_sim_tv)
        self.vl53 = DriverSlot(hw_lidar, SimVL53L0X(self.world), self.radar_sim_tv)
        self.emitter = DriverSlot(hw_emitter, SimEmitter(self.world), self.em_sim_tv)
        self.servo = DriverSlot(hw_servo, SimServo(self.world), self.servo_sim_tv)
        self.ir = DriverSlot(hw_ir, SimNEC(self.world), self.ir_sim_tv)

        lcd_hw = None
        for addr in (0x27, 0x3F):
            if addr in devs:
                try:
                    lcd_hw = LCD(i2c, addr=addr)
                    break
                except OSError as exc:
                    self.fault("LCD_INIT_FAIL", True, "WARN", str(exc), addr)
        if lcd_hw is None:
            self.fault("LCD_MISSING", True, "WARN", "20x4 LCD not detected on I2C", devs)
        self.lcd_node.values["connected"].update(lcd_hw is not None)
        self.lcd_ui = LcdController(lcd_hw)

    def _probe(self, devs, addr: int, factory, name: str):
        if addr not in devs:
            self.fault(f"{name}_OFFLINE", True, "WARN", f"{name} missing at 0x{addr:02X}", addr)
            return None
        try:
            return factory()
        except Exception as exc:
            self.fault(f"{name}_INIT_FAIL", True, "ERROR", str(exc), addr)
            return None

    def _start_lidar(self, i2c):
        dev = VL53L0X(i2c)
        dev.start_continuous()
        return dev

    def _bind_rules(self) -> None:
        for path, level, code, msg, trip_fn, clear_fn, on_trip, on_clear in RULES:
            tv = find_tracker(self.root, path)

            def _trip(val, c=code, lv=level, m=msg, cb=on_trip):
                self.active_faults[c] = {"level": lv, "msg": m, "val": val, "ts": now_epoch_s()}
                if cb is not None:
                    cb(self, val)

            def _clear(val, c=code, cb=on_clear):
                self.active_faults.pop(c, None)
                if cb is not None:
                    cb(self, val)

            tv.watch(trip_fn, clear_fn, level, code, msg, self.log, _trip, _clear)

    def _log(self, level: str, code: str, msg: str, val) -> None:
        self.log.update({"level": level, "code": code, "msg": msg, "val": val})

    def fault(self, code: str, active: bool, level: str, msg: str, val) -> None:
        if active:
            already = code in self.active_faults
            self.active_faults[code] = {"level": level, "msg": msg, "val": val, "ts": now_epoch_s()}
            if not already:
                self._log(level, code, msg, val)
        else:
            self.active_faults.pop(code, None)

    def _on_sim_change(self, subsys: str, value) -> bool:
        en = bool(value)
        if subsys == "emitter":
            old = self.emitter._sim if self.em_sim_tv.current else self.emitter._hw
            new = self.emitter._sim if (en or self.emitter._hw is None) else self.emitter._hw
            if old is not new:
                old.set_fog_override(False)
                old.set_backup_override(False)
                new.set_fog_override(bool(self.emitter_node.fog_override))
                new.set_backup_override(bool(self.emitter_node.backup_override))
        elif subsys == "servo":
            old = self.servo._sim if self.servo_sim_tv.current else self.servo._hw
            new = self.servo._sim if (en or self.servo._hw is None) else self.servo._hw
            if old is not new:
                # Intentional: log DAC/backup IO error and keep prior sim state instead of overriding to backup PWM
                try:
                    old.set_backup(False)
                    new.set_backup(bool(self.servo_node.backup_override))
                    new.set_angle(float(self.servo_node.angle or 0.0))
                except OSError as exc:
                    self.fault("SERVO_DAC_WRITE", True, "ERROR", str(exc), en)
                    return bool(self.servo_sim_tv.current)
        self._sync_sim_all_flag(override=(subsys, en))
        return en

    def _sync_sim_all_flag(self, override=None) -> None:
        key_map = {"env": self.env_sim_tv, "emitter": self.em_sim_tv, "servo": self.servo_sim_tv,
                   "radar": self.radar_sim_tv, "ir": self.ir_sim_tv}
        all_sim = True
        for name, tv in key_map.items():
            cur = override[1] if (override and override[0] == name) else bool(tv.current)
            if not cur:
                all_sim = False
                break
        self.sim_all_tv.update(all_sim)

    def _set_sim_all(self, value) -> bool:
        en = bool(value)
        for name, tv in (("env", self.env_sim_tv), ("emitter", self.em_sim_tv),
                         ("servo", self.servo_sim_tv), ("radar", self.radar_sim_tv), ("ir", self.ir_sim_tv)):
            if tv.settable:
                self._on_sim_change(name, en)
                tv.update(en)
        return en

    def _set_fog_override(self, value) -> bool:
        en = bool(value)
        self.emitter.set_fog_override(en)
        self.emitter_node.values["backup_pwm_active"].update(self.emitter.backup_pwm_active)
        return en

    def _set_emitter_backup(self, value) -> bool:
        en = bool(value)
        self.emitter.set_backup_override(en)
        self.emitter_node.values["backup_pwm_active"].update(self.emitter.backup_pwm_active)
        return en

    def _set_servo_backup(self, value) -> bool:
        en = bool(value)
        try:
            self.servo.set_backup(en)
        except OSError as exc:
            self.fault("SERVO_BACKUP_IO", True, "ERROR", str(exc), en)
        self.servo_node.values["backup_enabled"].update(self.servo.backup_enabled)
        return en

    def _set_servo_angle(self, value) -> float:
        req = float(value)
        clamped = max(0.0, min(180.0, req))
        self.world.servo_angle = clamped
        try:
            clamped = self.servo.set_angle(req)
            self.fault("SERVO_DAC_WRITE", False, "ERROR", "", None)
            if clamped != req:
                self._log("WARN", "SERVO_ANGLE_CLAMPED", "Servo angle clamped 0..180", req)
            return clamped
        except OSError as exc:
            self.fault("SERVO_DAC_WRITE", True, "ERROR", str(exc), req)
            self.servo_node.backup_override = True
            try:
                self.servo.set_angle(clamped)
            except OSError as exc2:
                self.fault("SERVO_BACKUP_IO", True, "ERROR", str(exc2), clamped)
            return clamped

    def _set_lcd_mode(self, value) -> str:
        return self.lcd_ui.set_mode(str(value))

    def _set_lcd_backlight(self, value) -> bool:
        en = bool(value)
        if self.lcd_ui.lcd is not None:
            try:
                self.lcd_ui.lcd.backlight() if en else self.lcd_ui.lcd.no_backlight()
            except OSError as exc:
                self.fault("LCD_IO_ERROR", True, "ERROR", str(exc), en)
        return en

    def step_radar(self) -> None:
        """Pipelined 150 ms step: read previous angle's range -> queue IR -> move servo."""
        self.drain_ir_queue()
        prev_ang = self._scan_angle
        try:
            dist = int(self.vl53.range)
            self.fault("VL53L0X_FAIL", False, "ERROR", "", None)
            self.radar_node.values["lidar_angle"].update(prev_ang)
            self.radar_node.values["distance"].update(dist)
            for cmd in self.detector.record_step(prev_ang, dist):
                self.send_ir(IR_DEVICE_ID, cmd, dist, prev_ang)
            self.radar_node.values["bins"].update(list(self.detector.bins))
        except (OSError, RuntimeError) as exc:
            self.detector.sweep_scan.pop(prev_ang, None)
            self.fault("VL53L0X_FAIL", True, "ERROR", str(exc), prev_ang)

        if (self._scan_dir == 1 and prev_ang >= SCAN_MAX_DEG) or (
            self._scan_dir == -1 and prev_ang <= SCAN_MIN_DEG
        ):
            self._finish_sweep()
            self._scan_dir *= -1

        next_ang = max(SCAN_MIN_DEG, min(SCAN_MAX_DEG, prev_ang + (self._scan_dir * SCAN_STEP_DEG)))
        self._scan_angle = next_ang
        self.servo_node.angle = next_ang

    def _finish_sweep(self) -> None:
        ships = self.detector.detect_sweep()
        self.radar_node.values["ships"].update(ships)
        self.radar_node.values["ship_count"].update(len(ships))

    def send_ir(self, device_id: int, command: int, dist_mm: int = 0, angle: float = 0.0) -> None:
        """Queue up to 5 IR commands and transmit with >= 108 ms spacing."""
        if len(self._ir_queue) >= 5:
            self._ir_queue.pop(0)
        self._ir_queue.append((device_id, command, dist_mm, angle))
        self.drain_ir_queue()

    def drain_ir_queue(self) -> None:
        if not self._ir_queue:
            return
        now_ms = time.ticks_ms()
        if self._ir_last_ms is not None and time.ticks_diff(now_ms, self._ir_last_ms) < 108:
            return
        device_id, command, dist_mm, angle = self._ir_queue.pop(0)
        self._ir_last_ms = now_ms
        try:
            self.ir.send(device_id, command)
            self.fault("IR_TX_FAIL", False, "ERROR", "", None)
            self.ir_node.values["last_tx"].update({
                "dev": device_id, "cmd": command, "dist_mm": dist_mm, "angle": angle,
            })
        except (ValueError, OSError, RuntimeError) as exc:
            self.fault("IR_TX_FAIL", True, "ERROR", str(exc), (device_id, command))

    def poll_emitter(self) -> None:
        ldr, (main_ok, sec_ok), pwm_active = self.emitter.update()
        em = self.emitter_node
        em.values["ldr"].update(ldr)
        em.values["led_main_ok"].update(main_ok)
        em.values["led_sec_ok"].update(sec_ok)
        em.values["backup_pwm_active"].update(pwm_active)

        self.fault("LDR_INVALID", not (LH_LDR_MIN_VALUE <= ldr <= LH_LDR_MAX_VALUE),
                   "ERROR", "LDR outside configured range", ldr)
        self._stuck_ldr_count = self._stuck_ldr_count + 1 if ldr in (LH_LDR_MIN_VALUE, LH_LDR_MAX_VALUE) else 0
        self.fault("LDR_STUCK", self._stuck_ldr_count >= 5, "WARN", "LDR stuck at ADC rail", ldr)
        both_bad = not main_ok and not sec_ok
        self.fault("LED_BLACKOUT", both_bad, "ERROR", "Both LED feedbacks off", False)
        self.fault("MAIN_LED_OFF", not main_ok and not both_bad, "WARN", "Main LED feedback off", False)
        self.fault("SECONDARY_LED_OFF", not sec_ok and not both_bad, "WARN", "Secondary LED feedback off", False)
        requested = em.fog_override or em.backup_override
        self.fault("BACKUP_PWM_MISMATCH", pwm_active != requested,
                   "ERROR", "Backup PWM mismatch", pwm_active)

    def poll_env(self) -> None:
        try:
            t, rh = self.cc2d.update()
            self.fault("CC2D23_FAIL", False, "ERROR", "", None)
            if self._prev_temp is not None and abs(t - self._prev_temp) > 5.0:
                self._log("WARN", "TEMP_SPIKE", "Temperature jumped > 5 C", t)
            if self._prev_humidity is not None and abs(rh - self._prev_humidity) > 15.0:
                self._log("WARN", "HUMIDITY_SPIKE", "Humidity jumped > 15 %RH", rh)
            self._prev_temp, self._prev_humidity = t, rh
            self.env_node.values["temp"].update(t)
            self.env_node.values["humidity"].update(rh)
        except (OSError, RuntimeError) as exc:
            self.fault("CC2D23_FAIL", True, "ERROR", str(exc), None)

        try:
            self.servo_node.values["dac_readback"].update(self.servo.read_dac_angle())
            self.fault("SERVO_DAC_READ", False, "ERROR", "", None)
        except OSError as exc:
            self.fault("SERVO_DAC_READ", True, "ERROR", str(exc), None)

    def poll_board_and_wifi(self) -> None:
        b = self.root.children["board"]
        b.values["mcu_temp"].update(self.board.get_temp())
        b.values["ram_free"].update(self.board.get_ram_kb()[0])
        b.values["flash_free"].update(self.board.get_flash_kb()[0])

        if self._ap is not None:
            active = bool(self._ap.active())
            self.wifi_node.values["active"].update(active)
            try:
                self.wifi_node.values["clients"].update(len(self._ap.status("stations")))
            except Exception:
                pass

    def _boot_log(self) -> None:
        self._log("INFO", "POWER_ON", "Lighthouse system booted", now_epoch_s())
        if self._ntp_err:
            self.fault("NTP_SYNC_FAIL", True, "WARN", "NTP sync failed: " + self._ntp_err, False)
        self.poll_board_and_wifi()
        self.poll_env()
        self.poll_emitter()
        self.step_radar()
        self.lcd_ui.render(self)
