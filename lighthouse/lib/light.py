from lighthouse.lib.const import LH_LDR_MIN_VALUE, LH_LDR_MAX_VALUE, LH_BACKUP_PWM_FREQ
from machine import Pin, ADC, PWM
# The lighthouse has two digital inputs to see if each LED (main and reserve) bright enough or not
# The LEDs are powered by the board
# There is a failsafe PWM mechanism
# The LDR gives the light of the environment
# The LED in pins give the board output of LDR_LIGHT_OF_LED > MIN_THRESHOLD

# TODO: Decide if the light stays steady or blinks as real lighthouses
class LighthouseEmitter:
    # Pass the environment LDR, digital outputs of PCB for debugging LEDs and also pin for backup PWM
    def __init__ \
        (self, ldr_in: int, led_main_in: int, led_secondary_in: int, backup_signal: int):
        # Main settings
        self._led_main_in = Pin(led_main_in, Pin.IN)
        self._led_secondary_in = Pin(led_secondary_in, Pin.IN)
        self._adc = ADC(Pin(ldr_in))
        self.ldr_value = self._adc.read_u16()

        # Backup light system
        self._backup_signal = Pin(backup_signal, Pin.OUT, value=0)
        self._backup_pwm_enabled = False
        self.pwm = None

        self._fog_override = False
        self._backup_override = False

    # The temperature and humidity module will use this setter
    def set_fog_override(self, enabled: bool):
        if self._fog_override != enabled:
            self._fog_override = enabled
            self.check_backup_pwm()

    # TODO: How to detect a fault of the main system?
    def set_backup_override(self, enabled: bool):
        if self._backup_override != enabled:
            self._backup_override = enabled
            self.check_backup_pwm()




    def check_backup_pwm(self):
        if self._backup_override or self._fog_override:
            if not self._backup_pwm_enabled:
                # According to Marton we just need to send this signal,
                # the backup system will start and override PCB logic
                self.pwm = PWM(
                    self._backup_signal,
                    freq=LH_BACKUP_PWM_FREQ,
                    duty_u16=self._compute_duty()
                )
                self._backup_pwm_enabled = True
        # Else since we've already covered TT,TF,FT and FF is only missing
        else:
            if self._backup_pwm_enabled:
                # Remove PWM object and reinit PWM pin to be LOW
                self.pwm.deinit()
                self.pwm = None # MicroPython's garbage collector will take care of this
                self._backup_signal.init(Pin.OUT, value=0)
                self._backup_pwm_enabled = False

    def _compute_duty(self) -> int:
        if self._fog_override:
            return 65535  # Full brightness during fog regardless of ambient light
        span = LH_LDR_MAX_VALUE - LH_LDR_MIN_VALUE
        if span <= 0:
            # TODO: Raise configurationerror to errormanager
            return 0
        ratio = (self.ldr_value - LH_LDR_MIN_VALUE) / span
        return max(0, min(65535, int(ratio * 65535)))

    # Check if LEDs are on AND check environment light level.
    # We do not have access to LED individually, either to their LDRs
    def update(self):
        self.ldr_value = self._adc.read_u16()  # To test with esp what value is given
        if self._backup_pwm_enabled:
            self.pwm.duty_u16(self._compute_duty())
        # TODO: Test in complete darkness and see if the minimum dimming value outputs 0 or 1 for LEDs
        if not (self._led_main_in.value() or self._led_secondary_in.value()):
            pass
            # TODO Raise the error to the error manager, which when updated can flash the onboard led