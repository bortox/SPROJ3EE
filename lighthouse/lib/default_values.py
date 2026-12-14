from micropython import const
# https://docs.micropython.org/en/latest/develop/optimizations.html#variables
# https://docs.micropython.org/en/latest/library/micropython.html#micropython.const

# LIGHTHOUSE
LH_LDR_MIN_VALUE = const(0)
LH_LDR_MAX_VALUE = const(65535)
LH_BACKUP_PWM_FREQ = const(1000)
LH_RH_FOG_THRESHOLD = const(80) #RH value

# DATA
DT_MAX_LEN = const(100)

# DAC
DAC_PDM_MASK = const(0x3000)   # Bits 13:12
DAC_DATA_MASK = const(0x0FFF)  # Bits 11:0

# SERVO
SERVO_DEG_SPAN = const(180)
SERVO_BACKUP_PWM_FREQ = const(50)
