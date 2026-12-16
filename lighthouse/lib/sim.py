import math
import time
import urandom

from default_values import (
    SERVO_DEG_SPAN,
    SHIP_WIDTH_MM,
    SIM_BG_DIST_MM,
    SIM_HUMIDITY_AMP,
    SIM_HUMIDITY_MEAN,
    SIM_HUMIDITY_STD,
    SIM_LDR_AMP,
    SIM_LDR_MEAN,
    SIM_LDR_STD,
    SIM_LIDAR_STD_MM,
    SIM_SERVO_READBACK_STD,
    SIM_TEMP_AMP,
    SIM_TEMP_MEAN,
    SIM_TEMP_STD,
)
from radar import get_board_edge_dist_mm


def fast_gauss(mu: float, sigma: float, lo=None, hi=None) -> float:
    """Fast approx-Gaussian sample via sum of 3 16-bit uniforms (mean=0, std=1)."""
    if sigma <= 0:
        val = mu
    else:
        # Sum 3 independent 16-bit uniform ints in [0, 65535] (Irwin-Hall n=3 -> bell curve)
        s = (
            urandom.getrandbits(16)
            + urandom.getrandbits(16)
            + urandom.getrandbits(16)
        )
        # Mean of 1 uniform is 32767.5 (3 -> 98302.5); std of 3 uniforms is 65536/2 = 32768.0
        # Subtract mean and divide by std to get z ~ approx N(0, 1) in [-3, +3]
        z = (s - 98302.5) / 32768.0
        # Shift and scale to target distribution N(mu, sigma^2)
        val = mu + sigma * z
    # Clamp to physical sensor limits if provided
    if lo is not None and val < lo:
        return lo
    if hi is not None and val > hi:
        return hi
    return val


class DriverSlot:
    """Routes attribute/method lookups to sim or live HAL based on a TrackedValue."""

    __slots__ = ("_hw", "_sim", "_sim_tv")

    def __init__(self, hw, sim, sim_tv) -> None:
        self._hw = hw
        self._sim = sim
        self._sim_tv = sim_tv

    def __getattr__(self, name):
        target = self._sim if (self._sim_tv.current or self._hw is None) else self._hw
        return getattr(target, name)


class SimWorld:
    """Shared virtual table & environment state read by all Sim* drivers."""

    def __init__(self) -> None:
        self._start_ms = time.ticks_ms()
        self.servo_angle = 0.0
        self.fog_override = False
        self.servo_backup_override = False
        self.emitter_backup_override = False
        self.led_main_ok = True
        self.led_sec_ok = True
        self.last_ir = None

        self.temp_mean = SIM_TEMP_MEAN
        self.temp_amp = SIM_TEMP_AMP
        self.temp_std = SIM_TEMP_STD
        self.humidity_mean = SIM_HUMIDITY_MEAN
        self.humidity_amp = SIM_HUMIDITY_AMP
        self.humidity_std = SIM_HUMIDITY_STD
        self.ldr_mean = SIM_LDR_MEAN
        self.ldr_amp = SIM_LDR_AMP
        self.ldr_std = SIM_LDR_STD
        self.lidar_std_mm = SIM_LIDAR_STD_MM
        self.bg_dist_mm = SIM_BG_DIST_MM
        self.servo_readback_std = SIM_SERVO_READBACK_STD
        self.ship_width_mm = float(SHIP_WIDTH_MM)

        # Two separated tracks stay inside the 600 mm square board.
        self.ship_paths = [
            lambda t: self._polar_ship(
                270.0 + 40.0 * math.sin(0.40 * t),
                22.0 + 5.0 * math.sin(0.30 * t),
            ),
            lambda t: self._polar_ship(
                470.0 + 40.0 * math.cos(0.35 * t),
                66.0 + 8.0 * math.cos(0.28 * t),
            ),
        ]

    @staticmethod
    def _polar_ship(radius, angle_deg):
        angle = math.radians(angle_deg)
        return -radius * math.cos(angle), radius * math.sin(angle)

    def elapsed_s(self) -> float:
        return time.ticks_diff(time.ticks_ms(), self._start_ms) / 1000.0


class SimCC2D23:
    """Duck-typed simulated CC2D23 temperature & humidity sensor."""

    def __init__(self, world: SimWorld) -> None:
        self._world = world
        self.temperature = world.temp_mean
        self.humidity = world.humidity_mean

    def update(self):
        t = self._world.elapsed_s()
        w = self._world
        base_t = w.temp_mean + w.temp_amp * math.sin(0.05 * t)
        base_h = w.humidity_mean + w.humidity_amp * math.cos(0.04 * t)
        self.temperature = fast_gauss(base_t, w.temp_std, -40.0, 125.0)
        self.humidity = fast_gauss(base_h, w.humidity_std, 0.0, 100.0)
        return self.temperature, self.humidity


class SimVL53L0X:
    """Duck-typed simulated VL53L0X lidar ray-casting against SimWorld.ship_paths."""

    def __init__(self, world: SimWorld) -> None:
        self._world = world
        self._continuous = False
        self.measurement_timing_budget_ms = 33.0
        self.inter_measurement_period_ms = 0
        self.signal_rate_limit = 0.25

    @property
    def data_ready(self) -> bool:
        return True

    def start_continuous(self, period_ms: int = 0) -> None:
        self._continuous = True
        self.inter_measurement_period_ms = int(period_ms)

    def stop_continuous(self) -> None:
        self._continuous = False

    @property
    def range(self) -> int:
        w = self._world
        t = w.elapsed_s()
        beam_deg = w.servo_angle
        half_w = w.ship_width_mm * 0.5
        best_dist = (get_board_edge_dist_mm(beam_deg) if w.bg_dist_mm is None
                     else w.bg_dist_mm)

        for path_fn in w.ship_paths:
            x, y = path_fn(t)
            d = math.sqrt(x * x + y * y)
            if d < 1.0:
                continue
            # Polar angle: 0 deg = -x, 90 deg = +y (straight ahead), 180 deg = +x
            ang_deg = math.degrees(math.atan2(y, -x))
            half_ang = math.degrees(math.atan2(half_w, d))
            if abs(beam_deg - ang_deg) <= half_ang and d < best_dist:
                best_dist = d

        noisy = fast_gauss(best_dist, w.lidar_std_mm, 10.0, 8190.0)
        return int(round(noisy))

    @property
    def distance(self) -> float:
        return self.range / 10.0


class SimServo:
    """Duck-typed simulated Servo + DAC121 readback."""

    def __init__(self, world: SimWorld) -> None:
        self._world = world
        self.angle = 0.0
        self.backup_override = False
        self.backup_enabled = False

    def set_angle(self, angle: float) -> float:
        clamped = max(0.0, min(float(SERVO_DEG_SPAN), float(angle)))
        self.angle = clamped
        self._world.servo_angle = clamped
        return clamped

    def set_backup(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        self.backup_override = enabled
        self.backup_enabled = enabled
        self._world.servo_backup_override = enabled
        return enabled

    def read_dac_angle(self) -> float:
        return fast_gauss(
            self.angle,
            self._world.servo_readback_std,
            0.0,
            float(SERVO_DEG_SPAN),
        )


class SimEmitter:
    """Duck-typed simulated LighthouseEmitter."""

    def __init__(self, world: SimWorld) -> None:
        self._world = world
        self.ldr_value = int(world.ldr_mean)

    def set_fog_override(self, enabled: bool) -> None:
        self._world.fog_override = bool(enabled)

    def set_backup_override(self, enabled: bool) -> None:
        self._world.emitter_backup_override = bool(enabled)

    @property
    def fog_override(self) -> bool:
        return self._world.fog_override

    @property
    def backup_override(self) -> bool:
        return self._world.emitter_backup_override

    @property
    def backup_pwm_active(self) -> bool:
        return self._world.fog_override or self._world.emitter_backup_override

    @property
    def led_feedback(self):
        return (self._world.led_main_ok, self._world.led_sec_ok)

    def update(self):
        t = self._world.elapsed_s()
        w = self._world
        base_ldr = w.ldr_mean + w.ldr_amp * math.sin(0.03 * t)
        self.ldr_value = int(round(fast_gauss(base_ldr, w.ldr_std, 0.0, 65535.0)))
        return self.ldr_value, self.led_feedback, self.backup_pwm_active


class SimNEC:
    """Duck-typed simulated NEC IR transmitter."""

    def __init__(self, world: SimWorld) -> None:
        self._world = world

    def send(self, device_id: int, command: int) -> None:
        if not isinstance(device_id, int) or not 0 <= device_id <= 255:
            raise ValueError("device_id must be an integer 0..255")
        if not isinstance(command, int) or not 0 <= command <= 255:
            raise ValueError("command must be an integer 0..255")
        self._world.last_ir = (device_id, command)
