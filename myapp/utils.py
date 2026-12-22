from math import acos, pi, sqrt


def litres(h, D, L, k=1.0):
    if h <= 0 or D <= 0 or L <= 0:
        return 0.0
    R = D / 2.0
    if h >= D:
        return k * pi * R * R * L / 1e6
    ratio = max(-1.0, min(1.0, (R - h) / R))
    rad = max(0.0, 2.0 * R * h - h * h)
    a = R * R * acos(ratio) - (R - h) * sqrt(rad)
    return k * a * L / 1e6


def calibrated_litres(tank, h_mm):
    """Theoretical horizontal-cylinder litres, adjusted via TankCalibration points."""
    theo = litres(h_mm, tank.diameter_mm, tank.length_mm, tank.volume_factor)
    if h_mm <= 0:
        return 0.0

    pts = list(
        tank.calibrations.order_by("depth_m").values_list("depth_m", "litres_actual")
    )
    if not pts:
        return round(theo, 2)

    offsets = [
        (d_m, actual - litres(d_m * 1000.0, tank.diameter_mm, tank.length_mm, tank.volume_factor))
        for d_m, actual in pts
    ]
    d_m = h_mm / 1000.0

    if len(offsets) == 1 or d_m <= offsets[0][0]:
        adj = offsets[0][1]
    elif d_m >= offsets[-1][0]:
        adj = offsets[-1][1]
    else:
        adj = 0.0
        for (x0, y0), (x1, y1) in zip(offsets, offsets[1:]):
            if x0 <= d_m <= x1:
                span = x1 - x0
                t = (d_m - x0) / span if span > 0 else 0.0
                adj = y0 + t * (y1 - y0)
                break

    val = max(0.0, min(theo + adj, tank.capacity_litres))
    return round(val, 2)