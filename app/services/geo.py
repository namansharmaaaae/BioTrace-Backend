"""Distance maths for duplicate-tree detection. Plain Python, no PostGIS needed."""
from math import asin, cos, radians, sin, sqrt

_EARTH_RADIUS_M = 6_371_000
_METRES_PER_DEGREE = 111_000  # slightly under the real value, so the box never cuts corners


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle (haversine) distance in metres."""
    phi1, phi2 = radians(lat1), radians(lat2)
    a = (sin((phi2 - phi1) / 2) ** 2
         + cos(phi1) * cos(phi2) * sin(radians(lon2 - lon1) / 2) ** 2)
    return 2 * _EARTH_RADIUS_M * asin(sqrt(min(1.0, a)))


def bounding_box(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    """(min_lat, max_lat, min_lon, max_lon) containing the circle.

    Lets the database discard far-away trees cheaply before the exact check.
    """
    d_lat = radius_m / _METRES_PER_DEGREE
    d_lon = radius_m / (_METRES_PER_DEGREE * max(cos(radians(lat)), 0.01))
    return lat - d_lat, lat + d_lat, lon - d_lon, lon + d_lon
