from esp32 import RMT # Hardware peripheral to send very fast impulses
from machine import Pin


class InfraredTx:
    def __init__(self, pin: Pin, rmt: RMT = None, rmt_number: int = 0, carrier_freq: int = 38000) -> None:
        self.pin = pin
        if rmt is None:
            # resolution_hz=1000000 gives 1µs ticks (equivalent to clock_div=80 on an 80MHz clock)
            rmt = RMT(pin=self.pin, resolution_hz=1000000, tx_carrier=(carrier_freq, 50, True))
        self.rmt = rmt
        self.reset()

    def reset(self) -> None:
        self._buffer = []

    def _add(self, timing_us: float) -> None:
        self._buffer.append(int(timing_us))

    def trigger(self) -> None:
        rmt = self.rmt
        payload = tuple(self._buffer)
        rmt.write_pulses(payload, 1)
        rmt.wait_done()
        self.reset()

# Reference for data formats: https://www.vishay.com/docs/80071/dataform.pdf
class NEC(InfraredTx):
    # We build the message by adding first start and end burst
    # and then the device and command both normal and inverted,
    # then finally end burst. The buffer is then sent to RMT peripheral
    # linked to the IR led
    def send(self, device_id: int, command: int):
        self._add_start_burst()
        self._add_code(device_id)
        self._add_code(command)
        self._add_end_burst()
        self.trigger()

    def _add_code(self, data: int) -> None:
        self._add_serialized(data)
        self._add_serialized(data ^ 0xFF) # Invert for NEC codec

    # Send LSB first according to NEC protocol
    def _add_serialized(self, data: int) -> None:
        for index in range(8):
            self.add(bool((data >> index) & 1))

    # This times ON/OFF according to NEC codec
    def add(self, bit: bool) -> None:
        self._add(562.5)
        if bit:
            self._add(1687.5)
        else:
            self._add(562.5)

    # Add 9ms on, 4.5ms off, start burst
    def _add_start_burst(self) -> None:
        self._add(9000)
        self._add(4500)

    def _add_end_burst(self) -> None:
        self._add(562.5)