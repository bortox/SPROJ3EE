import math

from default_values import (
    IR_CMD_TOO_NEAR,
    IR_TOO_NEAR_MM,
    SCAN_MAX_DEG,
    SCAN_MIN_DEG,
    SHIP_MAX_WIDTH_MM,
    SHIP_MIN_WIDTH_MM,
    TABLE_MAX_MM,
)


class ShipDetector:
    """Full-sweep angular ship clustering and per-step IR distance command encoder."""

    DEPTH_TOL_MM = 120

    def __init__(self) -> None:
        self.sweep_scan = {}  # {angle_deg: dist_mm}
        self.bins = [TABLE_MAX_MM] * 18  # equal-angle bins for the 90-deg sweep

    def ir_commands_for(self, dist_mm: int) -> list:
        """Return distance in cm (1..254), plus IR_CMD_TOO_NEAR if < IR_TOO_NEAR_MM."""
        if not (20 <= dist_mm < TABLE_MAX_MM):
            return []
        dist_cm = min(254, max(1, round(dist_mm / 10)))
        cmds = [dist_cm]
        if dist_mm < IR_TOO_NEAR_MM:
            cmds.append(IR_CMD_TOO_NEAR)
        return cmds

    def record_step(self, angle_deg: int, dist_mm: int) -> list:
        """Store latest reading for angle_deg and return IR commands to transmit."""
        ang = int(round(angle_deg))
        self.sweep_scan[ang] = int(dist_mm)
        span = max(1, SCAN_MAX_DEG - SCAN_MIN_DEG)
        bin_idx = min(17, max(0, int((ang - SCAN_MIN_DEG) * 18 / span)))
        self.bins[bin_idx] = int(dist_mm)
        return self.ir_commands_for(int(dist_mm))

    def detect_sweep(self) -> list:
        """Cluster contiguous foreground readings and filter by physical chord width."""
        angles = sorted(self.sweep_scan)
        if not angles:
            return []

        clusters = []
        cur = []
        prev_d = None
        for ang in angles:
            d = self.sweep_scan[ang]
            if 20 <= d < TABLE_MAX_MM:
                if not cur or abs(d - prev_d) <= self.DEPTH_TOL_MM:
                    cur.append((ang, d))
                else:
                    clusters.append(cur)
                    cur = [(ang, d)]
                prev_d = d
            else:
                if cur:
                    clusters.append(cur)
                    cur = []
                prev_d = None
        if cur:
            clusters.append(cur)

        step = abs(angles[1] - angles[0]) if len(angles) > 1 else 4
        ships = []
        for cl in clusters:
            span_deg = abs(cl[-1][0] - cl[0][0]) + step
            min_d = min(d for _, d in cl)
            width_mm = 2.0 * min_d * math.tan(math.radians(span_deg * 0.5))
            if SHIP_MIN_WIDTH_MM <= width_mm <= SHIP_MAX_WIDTH_MM:
                center_ang = round((cl[0][0] + cl[-1][0]) * 0.5, 1)
                ships.append({
                    "angle": center_ang,
                    "dist_mm": min_d,
                    "width_mm": int(round(width_mm)),
                })
        return ships
