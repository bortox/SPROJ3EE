# test_board.py -- smoke test ESP32-S3-DevKitC-1 (MicroPython)
import sys, gc, os, esp32, machine
from time import sleep
import micropython

print("=== ESP32-S3 DevKit bring-up ===")
print("MicroPython :", sys.version.split(";")[0])
print("Chip        :", machine.unique_id().hex())


# --- Identificazione chip ---
info = esp32.raw_flags() if hasattr(esp32, "raw_flags") else None
print("Modello     :", os.uname().machine)

# --- RAM interna ---
gc.collect()
free = gc.mem_free()
alloc = gc.mem_alloc()
print("\n--- RAM interna (Python heap) ---")
print(f"Libera : {free:>8} byte  ({free/1024:.1f} KB)")
print(f"Usata  : {alloc:>8} byte  ({alloc/1024:.1f} KB)")
print(f"Totale : {free+alloc:>8} byte  ({(free+alloc)/1024:.1f} KB)")

micropython.mem_info()   # dettaglio allocatori (se importi: import micropython)

# --- Heap IDF (include PSRAM se configurata) ---
print("\n--- Heap IDF (esp32.idf_heap_info) ---")
try:
    for region in esp32.idf_heap_info(esp32.HEAP_DATA):
        print("Dati  :", region)
    for region in esp32.idf_heap_info(esp32.HEAP_EXEC):
        print("Exec  :", region)
except Exception as e:
    print("idf_heap_info non disponibile:", e)

# --- PSRAM ---
print("\n--- PSRAM ---")
# N32R16V = 16 MB PSRAM. Se MicroPython e' compilata con supporto SPIRAM,
# appare come heap aggiuntivo nell'output IDF sopra; verifica anche:
try:
    import micropython
    print("Heap totale disponibile via gc:", gc.mem_free() + gc.mem_alloc(), "byte")
    print("(con PSRAM attiva la build dedicata mostra decine di MB)")
except Exception:
    pass

# --- Filesystem ---
print("\n--- Flash / filesystem ---")
st = os.statvfs("/")
print(f"Filesystem: {st[0]*st[2]/1024:.0f} KB liberi / {(st[0]*st[3]+st[0]*st[2])/1024:.0f} KB totali")

# --- Periferiche base ---
print("\n--- Periferiche ---")
led = machine.Pin(2, machine.Pin.OUT)      # alcuni DevKitC non hanno LED su GPIO2
try:
    for _ in range(5):
        led.value(not led.value()); sleep(0.25)
    print("LED GPIO2: ok (blink 5x)")
except Exception as e:
    print("LED test saltato:", e)

i2c = machine.I2C(0, scl=machine.Pin(9), sda=machine.Pin(8), freq=100_000)
devs = i2c.scan()
print("I2C scan (SDA=8, SCL=9):", devs or "nessun dispositivo")

# --- Temperatura ---
try:
    print("Temp chip  : {:.1f} C".format(esp32.mcu_temperature()))
except AttributeError:
    print("Temp chip  : non supportata da questa build")