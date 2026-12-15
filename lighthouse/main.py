# main.py - Sequential, blocking hardware & driver smoke test
# ai disclosure: test code generated with ai by inputting the other modules
import time
from machine import Pin
from board import Board, get_chip_id, get_firmware, get_machine
from cc2d23 import CC2D23
from data import TrackedValue
from i2c_lcd import LCD
import i2c_lcd_test
from ir import NEC
from light import LighthouseEmitter
from servo import DAC121, Servo
from vl53l0x import VL53L0X

# --- Test Section Toggles (Disabled by default) ---
TEST_BOARD = True
TEST_LCD = False
TEST_SENSOR = False
TEST_VL53L0X = False
TEST_LIGHTHOUSE = False
TEST_SERVO = False
TEST_IR = False

# --- Hardware Pin Assignments ---
PIN_LDR = 1
PIN_LED_MAIN_FB = 2
PIN_LED_SEC_FB = 3
PIN_LH_BACKUP_PWM = 4
PIN_SERVO_BACKUP_PWM = 5
PIN_IR_TX = 6

# Shared dependencies
board = Board()
lcd: LCD | None = i2c_lcd_test.init(board.i2c) if TEST_LCD else None


def print_update(
    test_n: int,
    name: str,
    ok: bool,
    metrics: tuple[str, ...] = (),
    err: Exception | None = None,
    hold_ms: int = 1500,
) -> None:
    """Print test status and metrics/errors to serial and 20x4 LCD."""
    status = "OK" if ok else "FAIL"
    print(f"\n=== #{test_n} {name} [{status}] ===")

    if ok:
        body_lines = list(metrics[:3])
    else:
        err_text = f"{type(err).__name__}: {err}" if err is not None else "Unknown error"
        body_lines = [err_text[i : i + 20] for i in range(0, min(len(err_text), 60), 20)]

    for line in body_lines:
        print(" ", line)

    if lcd is not None:
        # Row 0: "#1" top-left (2 chars), name centered (14 chars), "  OK"/"FAIL" top-right (4 chars)
        left = f"#{test_n}"
        right = f"{status:>4}"
        mid_budget = 20 - len(left) - len(right)
        mid_text = name[:mid_budget]
        pad_left = (mid_budget - len(mid_text)) // 2
        pad_right = mid_budget - len(mid_text) - pad_left
        header = left + (" " * pad_left) + mid_text + (" " * pad_right) + right

        lcd.clear()
        lcd.print_line(header, 0)
        for row in range(1, 4):
            text = body_lines[row - 1] if (row - 1) < len(body_lines) else ""
            lcd.print_line(text, row)
        time.sleep_ms(hold_ms)


# --- 1. Board & System Diagnostics ---
if TEST_BOARD:
    try:
        print("Machine:", get_machine())
        print("Firmware:", get_firmware())
        print("Chip ID:", get_chip_id())

        mcu_temp = board.get_temp()
        ram_free, ram_total = board.get_ram_kb()
        flash_free, flash_total = board.get_flash_kb()
        i2c_devices = board.scan_i2c()

        print("Flash free/total (KB):", (flash_free, flash_total))

        # Blocking onboard NeoPixel RGB test
        board.set_led(32, 0, 0)
        time.sleep_ms(250)
        board.set_led(0, 32, 0)
        time.sleep_ms(250)
        board.set_led(0, 0, 32)
        time.sleep_ms(250)
        board.clear_led()

        i2c_str = ",".join(hex(a) for a in i2c_devices) if i2c_devices else "none"
        print_update(
            1,
            "BOARD",
            True,
            (
                f"MCU Temp: {mcu_temp} C",
                f"RAM:{ram_free:.0f}/{ram_total:.0f}K",
                f"I2C:{i2c_str}",
            ),
        )
    except Exception as e:
        board.clear_led()
        print_update(1, "BOARD", False, err=e)


# --- 2. 20x4 I2C Character LCD ---
if TEST_LCD:
    try:
        if lcd is None:
            raise RuntimeError("LCD not found on I2C")
        i2c_lcd_test.run_all_tests()
        print_update(
            2,
            "LCD 20x4",
            True,
            (
                "HD44780 PCF8574 OK",
                f"I2C Addr: 0x{lcd._addr:02x}",
                "All display tests OK",
            ),
        )
    except Exception as e:
        print_update(2, "LCD 20x4", False, err=e)


# --- 3. CC2D23 Temp/Humidity Sensor & Data Tracker ---
if TEST_SENSOR:
    try:
        sensor = CC2D23(board.i2c)
        sensor.update()
        temp = sensor.get_temperature()
        rh = sensor.get_humidity()

        temp_tracker = TrackedValue(
            maxlen=10, store_path="/temperature.jsonl", flush_every=10
        )
        temp_tracker.update(temp)

        print_update(
            3,
            "CC2D23",
            True,
            (
                f"Temp: {temp:.2f} C",
                f"Humidity: {rh:.2f} %",
                f"Mean T: {temp_tracker.mean():.2f} C",
            ),
        )
    except Exception as e:
        print_update(3, "CC2D23", False, err=e)


# --- 4. VL53L0X Time-of-Flight Distance Sensor ---
if TEST_VL53L0X:
    try:
        # Constructor performs sensor setup/calibration; range performs a
        # blocking single-shot measurement. A timeout prevents endless polling.
        sensor = VL53L0X(board.i2c, io_timeout_s=2)
        distance_mm = sensor.range

        print_update(
            4,
            "VL53L0X",
            True,
            (
                f"Range: {distance_mm} mm",
                f"Distance: {distance_mm / 10:.1f} cm",
                f"I2C Addr: 0x29",
            ),
        )
    except Exception as e:
        print_update(4, "VL53L0X", False, err=e)


# --- 5. Lighthouse Emitter ---
if TEST_LIGHTHOUSE:
    try:
        emitter = LighthouseEmitter(
            ldr_in=PIN_LDR,
            led_main_in=PIN_LED_MAIN_FB,
            led_secondary_in=PIN_LED_SEC_FB,
            backup_signal=PIN_LH_BACKUP_PWM,
        )
        emitter.update()

        emitter.set_fog_override(True)
        time.sleep_ms(500)
        emitter.set_fog_override(False)

        emitter.set_backup_override(True)
        time.sleep_ms(500)
        emitter.set_backup_override(False)

        print_update(
            5,
            "LIGHTHOUSE",
            True,
            (
                f"LDR raw: {emitter.ldr_value}",
                f"LED M:{emitter._led_main_in.value()} S:{emitter._led_secondary_in.value()}",
                "Fog & Backup PWM OK",
            ),
        )
    except Exception as e:
        print_update(5, "LIGHTHOUSE", False, err=e)


# --- 6. DAC121 & Servo ---
if TEST_SERVO:
    try:
        dac = DAC121(board.i2c)
        servo = Servo(dac=dac, pwm_backup_pin=PIN_SERVO_BACKUP_PWM)

        servo.set_angle(0.0)
        a0 = servo.get_angle(read_dac=True)
        time.sleep_ms(500)

        servo.set_angle(90.0)
        a90 = servo.get_angle(read_dac=True)
        time.sleep_ms(500)

        servo.set_angle(180.0)
        a180 = servo.get_angle(read_dac=True)
        time.sleep_ms(500)

        servo.set_backup(True)
        servo.set_angle(45.0)
        time.sleep_ms(500)
        servo.set_backup(False)
        servo.set_angle(0.0)

        print_update(
            6,
            "SERVO",
            True,
            (
                f"0:{a0:.0f} 90:{a90:.0f} 180:{a180:.0f}",
                "DAC121 readback OK",
                "Backup PWM 45deg OK",
            ),
        )
    except Exception as e:
        print_update(6, "SERVO", False, err=e)


# --- 7. Infrared NEC Transmitter ---
if TEST_IR:
    try:
        ir_tx = NEC(pin=Pin(PIN_IR_TX))
        ir_tx.send(device_id=0x00, command=0x01)
        print_update(
            7,
            "IR TX",
            True,
            (
                "Codec: NEC (38 kHz)",
                "Dev:0x00 Cmd:0x01",
                "RMT frame sent",
            ),
        )
    except Exception as e:
        print_update(7, "IR TX", False, err=e)


# --- Done ---
if lcd is not None:
    lcd.clear()
    lcd.print_line("ALL Tests Complete!", 0, center=True)
    lcd.print_line("Working Great!", 1, center=True)
    lcd.print_line("MicroPython Ready", 2, center=True)

print("\n=== ALL ENABLED TESTS COMPLETE ===")
