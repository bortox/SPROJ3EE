from data import Node, TrackedValue
from default_values import (
    DAC_DATA_MASK,
    DAC_PDM_MASK,
    SERVO_DEG_SPAN,
    SERVO_BACKUP_PWM_FREQ,
)
from machine import I2C, const, PWM, Pin

# Full-scale DAC code (4095 for a 12-bit converter).
DAC_MAX_CODE = DAC_DATA_MASK

# Low level I2C driver for the DAC121 12-bit DAC with power modes and registers
class DAC121:
    # We don't need other modes than normal as of now but
    # the low level driver will still include functionality for completeness
    class PowerDownMode:
        NORMAL = const(0b00)
        PD_1K  = const(0b01)   # 1 kΩ to GND
        PD_100K = const(0b10)  # 100 kΩ to GND
        HIGH_Z = const(0b11)   # High impedance

    PDM_SHIFT = const(12) # PDM is on first 4 bits of message out of 16, so shifted by 12

    def __init__(self, i2c: I2C, addr: int = 0x0D) -> None:
        self.i2c = i2c
        self.addr = addr
        self._pdm = DAC121.PowerDownMode.NORMAL

    # Register IO

    def _write_16bit(self, value: int) -> None:
        self.i2c.writeto(self.addr, value.to_bytes(2, 'big'))

    def _read_16bit(self) -> int:
        return int.from_bytes(self.i2c.readfrom(self.addr, 2), 'big')

    # Register helper

    def _build_register(self, mode: int, data: int) -> int:
        return ((mode << self.PDM_SHIFT) & DAC_PDM_MASK) | (data & DAC_DATA_MASK)

    # API of higher level to write and read data and power down modes

    def init_register(self, mode: int, data: int) -> None:
        self._pdm = mode
        self._write_16bit(self._build_register(mode, data))

    def set_power_down_mode(self, mode: int) -> None:
        self._pdm = mode
        reg_val = (self._read_16bit() & ~DAC_PDM_MASK) | ((mode << self.PDM_SHIFT) & DAC_PDM_MASK)
        self._write_16bit(reg_val)

    def get_power_down_mode(self) -> int:
        return (self._read_16bit() & DAC_PDM_MASK) >> self.PDM_SHIFT

    def set_data(self, data: int) -> None:
        self._write_16bit(self._build_register(self._pdm, data))

    def get_data(self) -> int:
        return self._read_16bit() & DAC_DATA_MASK


# Helper functions from angle to DAC

# Convert 12-bit DAC code to a servo angle in degrees
def reading_to_angle(value: int) -> float:
    # TODO: Raise error to errormanager if out of bounds
    return value * SERVO_DEG_SPAN / DAC_MAX_CODE

# Convert a servo angle in degrees to a 12-bit DAC code
def angle_to_reading(angle: float) -> int:
    return int(round(angle * DAC_MAX_CODE / SERVO_DEG_SPAN))

# Convert an angle to a PWM duty cycle in NS
# TODO check values with beni for pcb
def angle_to_duty_cycle(angle: float)  -> int:
    return int(750000 + angle * 1500000 / SERVO_DEG_SPAN)


class Servo(Node):
    """High-level servo control over a DAC121."""

    def __init__(self, dac: DAC121, pwm_backup_pin: int, name: str = "servo") -> None:
        super().__init__(name)
        self._dac = dac

        # PWM backup system
        self._pwm_backup_pin = Pin(pwm_backup_pin, Pin.OUT, value=0)
        self.pwm = None

        # Per-instance TrackedValues (zero decorators, multi-instance safe)
        self.last_angle = TrackedValue(0.0, settable=True, on_set=self._apply_angle)
        self.backup_override = TrackedValue(False, settable=True, on_set=self._apply_backup)
        self.backup_enabled = TrackedValue(False)

        self.last_angle = 0.0

    def _apply_angle(self, angle: float) -> float:
        clamped = max(0.0, min(float(SERVO_DEG_SPAN), float(angle)))
        if not self.backup_enabled:
            self._dac.set_data(angle_to_reading(clamped))
        else:
            self.pwm.duty_ns(angle_to_duty_cycle(clamped))
        return clamped

    def _apply_backup(self, enabled: bool) -> bool:
        enabled = bool(enabled)
        if enabled and not self.backup_enabled:
            self.pwm = PWM(self._pwm_backup_pin, freq=SERVO_BACKUP_PWM_FREQ)
            self.pwm.duty_ns(angle_to_duty_cycle(self.last_angle))
            self.values["backup_enabled"].update(True)
        elif not enabled and self.backup_enabled:
            self.pwm.deinit()
            self.pwm = None
            self._pwm_backup_pin.init(Pin.OUT, value=0)
            self.values["backup_enabled"].update(False)
        return enabled

    def set_backup(self, enabled: bool):
        self.backup_override = enabled

    def get_angle(self, read_dac: bool=False) -> float:
        return reading_to_angle(self._dac.get_data()) if read_dac else self.last_angle

    def set_angle(self, angle: float) -> None:
        self.last_angle = angle