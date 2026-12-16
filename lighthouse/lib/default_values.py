from micropython import const
# https://docs.micropython.org/en/latest/develop/optimizations.html#variables
# https://docs.micropython.org/en/latest/library/micropython.html#micropython.const

# LIGHTHOUSE
LH_LDR_MIN_VALUE = const(0)
LH_LDR_MAX_VALUE = const(65535)
assert LH_LDR_MIN_VALUE < LH_LDR_MAX_VALUE
LH_BACKUP_PWM_FREQ = const(1000)
LH_RH_FOG_THRESHOLD = const(80) #RH value

# DATA
DT_MAX_LEN = const(100)

# DAC
DAC_PDM_MASK = const(0x3000)   # Bits 13:12
DAC_DATA_MASK = const(0x0FFF)  # Bits 11:0

# SERVO
SERVO_DEG_SPAN = const(90)
SERVO_DAC_VREF = 3.3
SERVO_DAC_V_AT_0 = 1.65
SERVO_DAC_V_AT_90 = 0.95
SERVO_BACKUP_PWM_FREQ = const(50)

# WIFI
AP_SSID = "Lighthouse"
AP_PASSWORD = "light1234"
STA_SSID = "LHtimesync"
STA_PASSWORD = "00000000"

# LIDAR / TABLE / IR / LCD
BOARD_SIDE_MM = const(600)
BOARD_DIAG_MAX_MM = const(849)     # ceil(600 * sqrt(2))
TABLE_MAX_MM = BOARD_DIAG_MAX_MM
BOARD_EDGE_MARGIN_MM = const(45)    # >= 3 * SIM_LIDAR_STD_MM (24 mm) to reject wall noise
LIDAR_CROSSTALK_MM = const(200)
SHIP_WIDTH_MM = const(150)
SHIP_MIN_WIDTH_MM = const(80)
SHIP_MAX_WIDTH_MM = const(260)
SCAN_MIN_DEG = const(0)
SCAN_MAX_DEG = const(90)
SCAN_STEP_DEG = const(2)  # about 30 mm between samples at the board's diagonal edge
RADAR_LOOP_MS = const(75)  # nominal 0-90 sweep = 45 intervals * 75 ms = 3.4 s

IR_DEVICE_ID = const(0x01)
IR_TOO_NEAR_MM = const(300)
IR_CMD_TOO_NEAR = const(0xFF)

LCD_ROTATE_MS = const(3000)
LCD_ERROR_MS = const(2500)

# SIMULATION DISTRIBUTIONS (mean, sine amplitude, approx Gaussian std)
SIM_TEMP_MEAN = 22.0
SIM_TEMP_AMP = 1.5
SIM_TEMP_STD = 0.25

SIM_HUMIDITY_MEAN = 55.0
SIM_HUMIDITY_AMP = 4.0
SIM_HUMIDITY_STD = 1.2

SIM_LDR_MEAN = 32000.0
SIM_LDR_AMP = 4000.0
SIM_LDR_STD = 450.0

SIM_LIDAR_STD_MM = 8.0
SIM_BG_DIST_MM = None
SIM_SERVO_READBACK_STD = 0.2
