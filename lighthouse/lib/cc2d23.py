import time
from default_values import LH_RH_FOG_THRESHOLD
from light import LighthouseEmitter

class CC2D23:
    def __init__(self, i2c, address=0x28):
        self.i2c = i2c
        self.address = address
        self._temp = None
        self._humidity = None
        time.sleep(0.060)  # Wait 60ms after power-on

    # TODO: Decouple with event driven architecture
    def check_for_fog(self, lighthouse: LighthouseEmitter):
        if self._humidity > LH_RH_FOG_THRESHOLD:
            lighthouse._fog_override = True
        else:
            lighthouse._fog_override = False

    def update(self):
        # Read 4 bytes from sensor for measurement status and sensor state
        data = self.i2c.readfrom(self.address, 4)

        # Check if valid (status is top 2 bits; 2 means command mode / invalid)
        status = (data[0] >> 6) & 0x03
        if status >= 2:
            raise RuntimeError("Sensor error")

        # Unpack the actual temp measurement
        raw_humidity = ((data[0] & 0x3F) << 8) | data[1]
        raw_temp     = (data[2] << 6) | (data[3] >> 2)

        # Convert to float
        self._humidity = (raw_humidity / 16384.0) * 100.0
        self._temp     = (raw_temp     / 16384.0) * 165.0 - 40.0

        # If humidity is too high, enable the fog mode
        #check_for_fog()


    def get_temperature(self):
        return self._temp

    def get_humidity(self):
        return self._humidity