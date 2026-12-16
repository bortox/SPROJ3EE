import time
from machine import Pin

from board import Board
from cc2d23 import CC2D23
from data import EventLog, Node, TrackedValue, now_epoch_s
from default_values import (
    IR_CMD_TOO_NEAR,
    IR_DEVICE_ID,
    IR_TOO_NEAR_MM,
    LIDAR_CROSSTALK_MM,
    LH_LDR_MAX_VALUE,
    LH_LDR_MIN_VALUE,
    LH_RH_FOG_THRESHOLD,
    SCAN_MAX_DEG,
    SCAN_MIN_DEG,
    SCAN_STEP_DEG,
    SERVO_DEG_SPAN,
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


_HISTORY_FAST = 12000
_HISTORY_SLOW = 4000
_HISTORY_BOARD = 2000
_HISTORY_SWEEP = 2000
_LIDAR_BUDGET_MIN = 20
_LIDAR_BUDGET_MAX = 200
_MANUAL_LIDAR_POLL_MS = 1000
_LDR_LEVELS = ("Dark", "Medium Brightness", "Bright", "Very Bright")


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
    ("comm_platform/radar/distance", "ERROR", "TOO_CLOSE", "Object closer than 300 mm",
     lambda d: LIDAR_CROSSTALK_MM <= d < IR_TOO_NEAR_MM,
     lambda d: d > (IR_TOO_NEAR_MM + 50), None, None),
    ("comm_platform/radar/distance", "WARN", "RANGE_CROSSTALK", "Range below 200 mm floor",
     lambda d: d < LIDAR_CROSSTALK_MM, lambda d: d >= LIDAR_CROSSTALK_MM, None, None),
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
        self._manual_lidar_last_ms = None
        self._lidar_timing_ms = 33
        self._lidar_inter_meas_ms = 0
        self._lidar_signal_rate = 0.25

        self.root = Node("lighthouse")
        self._build_tree()
        max_ts = self.root.recover_from_flash()
        if not self._ntp_synced and max_ts > now_epoch_s():
            from wifi import set_rtc_epoch
            set_rtc_epoch(max_ts + 1)
        self._init_drivers()
        self._bind_rules()
        self._boot_log()

    def _build_tree(self) -> None:
        sys_n = self.root.add_node(Node("system"))
        self.log = sys_n.add_value("log", EventLog(maxlen=60, label="System Log"))
        sys_n.add_value("active_faults", TrackedValue(initial=self.active_faults, maxlen=10, label="Active Faults", persist=False))
        self.sim_all_tv = sys_n.add_value("sim_all", TrackedValue(
            initial=True, settable=True, on_set=self._set_sim_all, label="Demo Mode", role="operator", persist=False,
        ))
        self.auto_mode_tv = sys_n.add_value("auto_mode", TrackedValue(
            initial=True, settable=True, on_set=self._set_auto_mode, label="Automatic Mode", role="operator",
        ))

        b_n = self.root.add_node(Node("board"))
        b_n.add_value("mcu_temp", TrackedValue(label="MCU Temp", unit="C", maxlen=_HISTORY_BOARD))
        b_n.add_value("ram_free", TrackedValue(label="Free RAM", unit="KB", maxlen=_HISTORY_BOARD))
        b_n.add_value("flash_free", TrackedValue(label="Free Flash", unit="KB", maxlen=_HISTORY_BOARD))
        b_n.add_value("i2c_devices", EventLog(maxlen=10, label="I2C Devices", persist=False))

        tower = self.root.add_node(Node("lighthouse_tower"))
        self.env_node = tower.add_node(Node("env"))
        self.env_node.add_value("temp", TrackedValue(maxlen=_HISTORY_SLOW, label="Temperature", unit="C"))
        self.env_node.add_value("humidity", TrackedValue(maxlen=_HISTORY_SLOW, label="Humidity", unit="%RH"))
        self.env_sim_tv = self.env_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("env", v),
            label="Simulated", role="admin", persist=False,
        ))

        self.emitter_node = tower.add_node(Node("emitter"))
        self.emitter_node.add_value("ldr", TrackedValue(maxlen=_HISTORY_FAST, label="Ambient Light", unit="raw"))
        self.ldr_level_tv = self.emitter_node.add_value("ldr_level", TrackedValue(
            initial=None, maxlen=30, label="LDR Brightness", persist=False,
        ))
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
            label="Simulated", role="admin", persist=False,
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
        self.servo_node.add_value("backup_enabled", TrackedValue(initial=False, label="Backup Active", persist=False))
        self.servo_sim_tv = self.servo_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("servo", v),
            label="Simulated", role="admin", persist=False,
        ))

        self.radar_node = plat.add_node(Node("radar"))
        self.radar_node.add_value("distance", TrackedValue(maxlen=_HISTORY_FAST, label="Range", unit="mm"))
        self.radar_node.add_value("lidar_angle", TrackedValue(initial=SCAN_MIN_DEG, label="Last LIDAR Angle", unit="deg"))
        self.radar_node.add_value("ship_count", TrackedValue(initial=0, maxlen=_HISTORY_SWEEP, label="Ships Detected"))
        self.radar_node.add_value("ships", EventLog(maxlen=20, label="Detected Ships", persist=False))
        self.radar_node.add_value("bins", TrackedValue(initial=list(self.detector.bins), maxlen=5, label="LIDAR Bins", persist=False))
        self.radar_node.add_value("timing_budget_ms", TrackedValue(
            initial=self._lidar_timing_ms, maxlen=100, settable=True,
            on_set=self._set_lidar_timing, label="ToF Timing Budget", unit="ms", role="operator",
        ))
        self.radar_node.add_value("inter_meas_ms", TrackedValue(
            initial=self._lidar_inter_meas_ms, maxlen=100, settable=True,
            on_set=self._set_lidar_inter_meas, label="ToF Inter-Measurement", unit="ms", role="operator",
        ))
        self.radar_node.add_value("signal_rate_limit", TrackedValue(
            initial=self._lidar_signal_rate, maxlen=100, settable=True,
            on_set=self._set_lidar_signal_rate, label="ToF Signal Rate Limit", unit="MCPS", role="operator",
        ))
        self.radar_sim_tv = self.radar_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("radar", v),
            label="Simulated", role="admin", persist=False,
        ))

        self.ir_node = plat.add_node(Node("ir"))
        self.ir_node.add_value("last_tx", EventLog(maxlen=20, label="Last IR Tx", persist=False))
        self.ir_node.add_value("last_device", TrackedValue(maxlen=20, label="Last IR Device"))
        self.ir_node.add_value("last_command", TrackedValue(maxlen=20, label="Last IR Command"))
        self.ir_node.add_value("ship_msg_count", TrackedValue(initial=0, maxlen=_HISTORY_SWEEP, label="Ship IR Msgs"))
        self.ir_node.add_value("too_close_count", TrackedValue(initial=0, maxlen=_HISTORY_SWEEP, label="Too Close IR Msgs"))
        self.ir_node.add_value("send", TrackedValue(
            initial=None, maxlen=3, settable=True, on_set=self._set_ir_send, label="Send IR",
            role="operator", persist=False,
        ))
        self.ir_sim_tv = self.ir_node.add_value("sim", TrackedValue(
            initial=True, settable=False, on_set=lambda v: self._on_sim_change("ir", v),
            label="Simulated", role="admin", persist=False,
        ))

        ui_n = self.root.add_node(Node("user_interaction"))
        self.lcd_node = ui_n.add_node(Node("lcd"))
        self.lcd_node.add_value("mode", TrackedValue(
            initial="AUTO", settable=True, on_set=self._set_lcd_mode, label="LCD Mode",
        ))
        self.lcd_node.add_value("screen", TrackedValue(initial=["", "", "", ""], maxlen=1, label="LCD Screen", persist=False))
        self.lcd_node.add_value("connected", TrackedValue(initial=False, label="LCD Connected", persist=False))
        self.lcd_node.add_value("backlight", TrackedValue(
            initial=True, settable=True, on_set=self._set_lcd_backlight, label="LCD Backlight",
        ))

        self.wifi_node = ui_n.add_node(Node("wifi"))
        self.wifi_node.add_value("active", TrackedValue(initial=bool(self._ap), label="AP Active", persist=False))
        self.wifi_node.add_value("clients", TrackedValue(initial=0, label="Wi-Fi Clients", persist=False))
        self.wifi_node.add_value("ntp_synced", TrackedValue(initial=self._ntp_synced, label="NTP Synced", persist=False))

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
        for hw, tv in ((hw_cc2d, self.env_sim_tv), (hw_emitter, self.em_sim_tv),
                       (hw_servo, self.servo_sim_tv), (hw_lidar, self.radar_sim_tv),
                       (hw_ir, self.ir_sim_tv)):
            if hw is None:
                tv.update(True)
        self.wifi_node.values["ntp_synced"].update(bool(self._ntp_synced))
        self._sync_sim_all_flag()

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
        dev.measurement_timing_budget_ms = self._lidar_timing_ms
        dev.signal_rate_limit = self._lidar_signal_rate
        dev.start_continuous(period_ms=self._lidar_inter_meas_ms)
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

    def _set_auto_mode(self, value) -> bool:
        en = bool(value)
        if en == bool(self.auto_mode_tv.current):
            return en
        self.detector.sweep_scan.clear()
        self._ir_queue.clear()
        if en:
            angle = float(self.servo_node.angle or 0)
            self._scan_angle = int(round(max(SCAN_MIN_DEG, min(SCAN_MAX_DEG, angle))))
            if self._scan_angle >= SCAN_MAX_DEG:
                self._scan_dir = -1
            elif self._scan_angle <= SCAN_MIN_DEG:
                self._scan_dir = 1
        else:
            self._manual_lidar_last_ms = None
        return en

    @staticmethod
    def _ldr_level(ldr) -> str:
        if ldr < 10000:
            return _LDR_LEVELS[0]
        if ldr < 24000:
            return _LDR_LEVELS[1]
        if ldr < 44000:
            return _LDR_LEVELS[2]
        return _LDR_LEVELS[3]

    def _set_lidar_timing(self, value) -> int:
        try:
            ms = int(value)
        except (TypeError, ValueError):
            ms = self._lidar_timing_ms
        ms = max(_LIDAR_BUDGET_MIN, min(_LIDAR_BUDGET_MAX, ms))
        old = self._lidar_timing_ms
        hw = self.vl53._hw
        if hw is not None:
            try:
                if hasattr(hw, "measurement_timing_budget_ms"):
                    hw.measurement_timing_budget_ms = ms
                else:
                    hw.measurement_timing_budget = ms * 1000
            except (OSError, RuntimeError, AttributeError, ValueError, AssertionError) as exc:
                self.fault("VL53L0X_TIMING_FAIL", True, "ERROR", str(exc), ms)
                return old
        self._lidar_timing_ms = ms
        self.fault("VL53L0X_TIMING_FAIL", False, "ERROR", "", ms)
        return ms

    def _set_lidar_inter_meas(self, value) -> int:
        try:
            ms = max(0, int(value))
        except (TypeError, ValueError):
            ms = 0
        ms = min(ms, 0xFFFF)
        old = self._lidar_inter_meas_ms
        hw = self.vl53._hw
        if hw is not None:
            try:
                hw.stop_continuous()
                hw.start_continuous(period_ms=ms)
            except (OSError, RuntimeError, AttributeError, ValueError) as exc:
                self.fault("VL53L0X_TIMING_FAIL", True, "ERROR", str(exc), ms)
                return old
        self._lidar_inter_meas_ms = ms
        self.fault("VL53L0X_TIMING_FAIL", False, "ERROR", "", ms)
        return ms

    def _set_lidar_signal_rate(self, value) -> float:
        try:
            rate = float(value)
        except (TypeError, ValueError):
            rate = self._lidar_signal_rate
        rate = max(0.0, min(511.99, rate))
        old = self._lidar_signal_rate
        hw = self.vl53._hw
        if hw is not None:
            try:
                hw.signal_rate_limit = rate
            except (OSError, RuntimeError, AttributeError, ValueError, AssertionError) as exc:
                self.fault("VL53L0X_TIMING_FAIL", True, "ERROR", str(exc), rate)
                return old
        self._lidar_signal_rate = rate
        self.fault("VL53L0X_TIMING_FAIL", False, "ERROR", "", rate)
        return rate

    def _set_ir_send(self, value):
        if self.auto_mode_tv.current:
            raise RuntimeError("Manual mode required")
        if not isinstance(value, dict):
            raise ValueError("IR device and address required")
        try:
            device = int(value.get("device"))
            address = int(value.get("address", value.get("command")))
        except (TypeError, ValueError):
            raise ValueError("IR device and address must be integers")
        if not 0 <= device <= 0xFF or not 0 <= address <= 0xFF:
            raise ValueError("IR device and address must be 0..255")
        self.send_ir(device, address, self.radar_node.distance or 0, self.servo_node.angle or 0)
        return {"device": device, "address": address}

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
        clamped = max(0.0, min(float(SERVO_DEG_SPAN), req))
        self.world.servo_angle = clamped
        self._scan_angle = clamped
        try:
            clamped = self.servo.set_angle(req)
            self.fault("SERVO_DAC_WRITE", False, "ERROR", "", None)
            if clamped != req:
                self._log("WARN", "SERVO_ANGLE_CLAMPED",
                          f"Servo angle clamped 0..{int(SERVO_DEG_SPAN)}", req)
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
        mode = self.lcd_ui.set_mode(str(value))
        self.lcd_ui.render(self)
        return mode

    def _set_lcd_backlight(self, value) -> bool:
        en = bool(value)
        if self.lcd_ui.lcd is not None:
            try:
                self.lcd_ui.lcd.backlight() if en else self.lcd_ui.lcd.no_backlight()
            except OSError as exc:
                self.fault("LCD_IO_ERROR", True, "ERROR", str(exc), en)
        return en

    def _read_lidar(self, angle):
        try:
            dist = int(self.vl53.range)
            self.fault("VL53L0X_FAIL", False, "ERROR", "", None)
            self.radar_node.values["lidar_angle"].update(angle)
            self.radar_node.values["distance"].update(dist)
            return dist
        except (OSError, RuntimeError) as exc:
            self.fault("VL53L0X_FAIL", True, "ERROR", str(exc), angle)
            return None

    def _advance_sweep(self, prev_ang) -> None:
        if (self._scan_dir == 1 and prev_ang >= SCAN_MAX_DEG) or (
            self._scan_dir == -1 and prev_ang <= SCAN_MIN_DEG
        ):
            self._finish_sweep()
            self._scan_dir *= -1

        next_ang = max(SCAN_MIN_DEG, min(SCAN_MAX_DEG, prev_ang + (self._scan_dir * SCAN_STEP_DEG)))
        self._scan_angle = next_ang
        self.servo_node.angle = next_ang

    def step_radar(self) -> None:
        """Read/move the sweep, holding the servo while queued IR commands remain."""
        was_pending = bool(self._ir_queue)
        self.drain_ir_queue()
        if self._ir_queue:
            return
        prev_ang = self._scan_angle
        if was_pending:
            self._advance_sweep(prev_ang)
            return
        dist = self._read_lidar(prev_ang)
        if dist is None:
            self.detector.sweep_scan.pop(prev_ang, None)
        else:
            for cmd in self.detector.record_step(prev_ang, dist):
                self.send_ir(IR_DEVICE_ID, cmd, dist, prev_ang)
            self.radar_node.values["bins"].update(list(self.detector.bins))
        if self._ir_queue:
            return
        self._advance_sweep(prev_ang)

    def tick_radar(self) -> None:
        """Run the automatic sweep, or the slower manual-mode lidar poll."""
        if self.auto_mode_tv.current:
            self.step_radar()
            return
        self.drain_ir_queue()
        now_ms = time.ticks_ms()
        last = self._manual_lidar_last_ms
        if last is not None and time.ticks_diff(now_ms, last) < _MANUAL_LIDAR_POLL_MS:
            return
        self._manual_lidar_last_ms = now_ms
        self.poll_lidar_manual()

    def poll_lidar_manual(self) -> None:
        angle = float(self.servo_node.angle or 0)
        if self._read_lidar(angle) is None:
            self.detector.sweep_scan.pop(int(angle), None)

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
            counter = ("too_close_count" if command == IR_CMD_TOO_NEAR else "ship_msg_count")
            counter_tv = self.ir_node.values[counter]
            counter_tv.update(counter_tv.current + 1)
            self.ir_node.values["last_device"].update(device_id)
            self.ir_node.values["last_command"].update(command)
            self.ir_node.values["last_tx"].update({
                "dev": device_id, "cmd": command, "dist_mm": dist_mm, "angle": angle,
            })
        except (ValueError, OSError, RuntimeError) as exc:
            self.fault("IR_TX_FAIL", True, "ERROR", str(exc), (device_id, command))

    def poll_emitter(self) -> None:
        ldr, (main_ok, sec_ok), pwm_active = self.emitter.update()
        em = self.emitter_node
        em.values["ldr"].update(ldr)
        self.ldr_level_tv.update(self._ldr_level(ldr))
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
