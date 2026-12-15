import network


def create_network(ssid, password):
    ap = network.WLAN(network.AP_IF)
    ap.config(essid="Lighthouse", password="light1234")
    ap.active(True)