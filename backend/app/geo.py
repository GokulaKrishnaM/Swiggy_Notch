"""Distance and travel-time helpers (coordinates are synthetic, see data_prep)."""
import math
from . import config as C

ROAD_FACTOR = 1.3  # straight-line to road distance


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(a))


def speed_kmph(minute_of_day: float, rain: bool) -> float:
    hour = int(minute_of_day // 60)
    peak = hour in (12, 13, 19, 20, 21)
    return C.SPEED_KMPH_PEAK if (peak or rain) else C.SPEED_KMPH_NORMAL


def travel_min(km: float, minute_of_day: float, rain: bool = False) -> float:
    """Travel time = road distance / speed + hand-off time."""
    return km * ROAD_FACTOR / speed_kmph(minute_of_day, rain) * 60 + C.HANDOFF_MIN


def rider_to_pickup_min(riders_near: float, rain: bool = False) -> float:
    """More riders near the restaurant -> a rider reaches it sooner."""
    return 4.0 + 10.0 / math.sqrt(max(1.0, riders_near)) + (2.0 if rain else 0.0)
