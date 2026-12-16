import time


class CC2D23:
    """HAL driver for the CC2D23 temperature and humidity sensor."""

    def __init__(self, i2c, address=0x28):
        self.i2c = i2c
        self.address = address
        self.temperature = None
        self.humidity = None
        time.sleep_ms(60)

    def update(self):
        data = self.i2c.readfrom(self.address, 4)
        status = (data[0] >> 6) & 0x03
        if status >= 2:
            raise RuntimeError("CC2D23 sensor status error")

        raw_humidity = ((data[0] & 0x3F) << 8) | data[1]
        raw_temperature = (data[2] << 6) | (data[3] >> 2)
        self.humidity = raw_humidity * (100.0 / 16384.0)
        self.temperature = raw_temperature * (165.0 / 16384.0) - 40.0
        return self.temperature, self.humidity
