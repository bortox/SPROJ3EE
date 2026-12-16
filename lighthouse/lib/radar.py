import math

from default_values import (
    BOARD_EDGE_MARGIN_MM,
    BOARD_SIDE_MM,
    IR_CMD_TOO_NEAR,
    IR_TOO_NEAR_MM,
    LIDAR_CROSSTALK_MM,
    SCAN_MAX_DEG,
    SCAN_MIN_DEG,
    SCAN_STEP_DEG,
    SHIP_MAX_WIDTH_MM,
    SHIP_MIN_WIDTH_MM,
)


def get_board_edge_dist_mm(angle_deg: float) -> float:
    a = max(float(SCAN_MIN_DEG), min(float(SCAN_MAX_DEG), float(angle_deg)))
    rad = math.radians(a)
    return BOARD_SIDE_MM / max(math.cos(rad), math.sin(rad))


class ShipDetector:
    """Full-sweep angular ship clustering and per-step IR distance command encoder."""

    DEPTH_TOL_MM = 120

    def __init__(self) -> None:
        self.sweep_scan = {}  # {angle_deg: dist_mm}
        n_bins = max(1, int(round((SCAN_MAX_DEG - SCAN_MIN_DEG) / SCAN_STEP_DEG)) + 1)
        self.bins = [
            int(round(get_board_edge_dist_mm(SCAN_MIN_DEG + i * SCAN_STEP_DEG)))
            for i in range(n_bins)
        ]

    def _is_valid_target(self, dist_mm: int, angle_deg: float) -> bool:
        return LIDAR_CROSSTALK_MM <= dist_mm < (
            get_board_edge_dist_mm(angle_deg) - BOARD_EDGE_MARGIN_MM
        )

    def ir_commands_for(self, dist_mm: int, angle_deg: float = 0.0) -> list:
        """Return distance in cm (1..254), plus IR_CMD_TOO_NEAR if < IR_TOO_NEAR_MM."""
        if not self._is_valid_target(dist_mm, angle_deg):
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
        bin_idx = min(len(self.bins) - 1, max(0, int(round((ang - SCAN_MIN_DEG) / SCAN_STEP_DEG))))
        self.bins[bin_idx] = int(dist_mm)
        return self.ir_commands_for(int(dist_mm), angle_deg)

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
            if self._is_valid_target(d, ang):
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

        step = SCAN_STEP_DEG
        ships = []
        for cl in clusters:
            # A sampled cluster can under-report its width by up to one sweep step.
            span_deg = abs(cl[-1][0] - cl[0][0]) + (2 * step)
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
