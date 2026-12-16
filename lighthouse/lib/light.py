from default_values import LH_LDR_MIN_VALUE, LH_LDR_MAX_VALUE, LH_BACKUP_PWM_FREQ
from machine import Pin, ADC, PWM

# The lighthouse has two digital inputs to see if each LED (main and reserve) bright enough or not
# The LEDs are powered by the board
# There is a failsafe PWM mechanism
# The LDR gives the light of the environment
# The LED in pins give the board output of LDR_LIGHT_OF_LED > MIN_THRESHOLD

# TODO: Decide if the light stays steady or blinks as real lighthouses
class LighthouseEmitter:
    # Pass the environment LDR, digital outputs of PCB for debugging LEDs and also pin for backup PWM
    def __init__(self, ldr_in: int, led_main_in: int, led_secondary_in: int, backup_signal: int):
        self._led_main_in = Pin(led_main_in, Pin.IN)
        self._led_secondary_in = Pin(led_secondary_in, Pin.IN)
        self._adc = ADC(Pin(ldr_in))
        self._adc.atten(ADC.ATTN_11DB)
        self.ldr_value = self._adc.read_u16()
        self._backup_signal = Pin(backup_signal, Pin.OUT, value=0)
        self._backup_pwm_enabled = False
        self._fog_override = False
        self._backup_override = False
        self.pwm = None

    def set_fog_override(self, enabled: bool):
        self._fog_override = bool(enabled)
        self._sync_backup_pwm()

    def set_backup_override(self, enabled: bool):
        self._backup_override = bool(enabled)
        self._sync_backup_pwm()

    @property
    def fog_override(self):
        return self._fog_override

    @property
    def backup_override(self):
        return self._backup_override

    @property
    def backup_pwm_active(self):
        return self._backup_pwm_enabled

    @property
    def led_feedback(self):
        return bool(self._led_main_in.value()), bool(self._led_secondary_in.value())

    def _sync_backup_pwm(self):
        requested = self._backup_override or self._fog_override
        if requested:
            if not self._backup_pwm_enabled:
                self.pwm = PWM(
                    self._backup_signal,
                    freq=LH_BACKUP_PWM_FREQ,
                    duty_u16=self._compute_duty(),
                )
                self._backup_pwm_enabled = True
            else:
                self.pwm.duty_u16(self._compute_duty())
        elif self._backup_pwm_enabled:
            # Remove PWM object and reinit PWM pin to be LOW.
            self.pwm.deinit()
            self.pwm = None
            self._backup_signal.init(Pin.OUT, value=0)
            self._backup_pwm_enabled = False

    def _compute_duty(self) -> int:
        if self._fog_override:
            return 65535
        span = LH_LDR_MAX_VALUE - LH_LDR_MIN_VALUE
        ratio = (self.ldr_value - LH_LDR_MIN_VALUE) / span
        return max(0, min(65535, int(ratio * 65535)))

    def update(self):
        self.ldr_value = self._adc.read_u16()
        if self._backup_pwm_enabled:
            self.pwm.duty_u16(self._compute_duty())
        return self.ldr_value, self.led_feedback, self._backup_pwm_enabled
