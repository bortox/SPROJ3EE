from lighthouse.lib.const import (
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


class Servo:
    """High-level servo control over a DAC121."""

    def __init__(self, dac: DAC121, pwm_backup_pin: int) -> None:
        self._dac = dac

        # PWM backup system
        self._pwm_backup_pin = Pin(pwm_backup_pin, Pin.OUT, value=0)
        self._backup_override = False
        self._backup_enabled = False
        self.pwm = None
        self.last_angle = 0.0
        self.set_angle(self.last_angle)

    def set_backup(self, enabled: bool):
        self._backup_override = enabled
        self.check_backup_pwm()


    def get_angle(self, read_dac: bool=False) -> float:
        if read_dac:
            return reading_to_angle(self._dac.get_data())
        else:
            return self.last_angle

    def check_backup_pwm(self):
        if self._backup_override:
            if not self._backup_enabled:
                # TODO check with Beni if we need something to disable the main system
                self.pwm = PWM(
                    self._pwm_backup_pin,
                    freq=SERVO_BACKUP_PWM_FREQ
                )
                self.pwm.duty_ns(angle_to_duty_cycle(self.last_angle))
                self._backup_enabled = True
        else:
            if self._backup_enabled:
                # Remove PWM object and reinit PWM pin to be LOW
                self.pwm.deinit()
                self.pwm = None  # MicroPython's garbage collector will take care of this
                self._pwm_backup_pin.init(Pin.OUT, value=0)
                self._backup_enabled = False

    def set_angle(self, angle: float) -> None:
        clamped = max(0.0, min(float(SERVO_DEG_SPAN), float(angle)))
        #TODO raise warning to the errormanager
        if not self._backup_enabled:
            self._dac.set_data(angle_to_reading(clamped))
        else:
            self.pwm.duty_ns(angle_to_duty_cycle(clamped))
        self.last_angle = clamped

