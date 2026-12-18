"""All tunable numbers live here so the team can change them in one place."""
from pathlib import Path
import os

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
MODEL_DIR = ROOT / "models"
RAW_CSV = DATA_DIR / "tn_dishes_clean.csv"
DISHES_CSV = DATA_DIR / "dishes.csv"
OUTLETS_CSV = DATA_DIR / "outlets.csv"
AREAS_CSV = DATA_DIR / "areas.csv"          # synthetic coordinates: replace with real ones if you have them
HISTORY_CSV = DATA_DIR / "history_windows.csv"
MODEL_PATH = MODEL_DIR / "forecast.joblib"
METRICS_PATH = MODEL_DIR / "forecast_metrics.json"

SEED = 42

# ---- data cleaning ----
MIN_DISHES_PER_OUTLET = 15          # drop tiny outlets
MIN_RATING_COUNT = 5                # ratings with fewer reviews are ignored
DEFAULT_RATING = 4.0

# ---- kitchen model ----
WINDOW_MIN = 15                     # capacity is "weight units per 15 minutes"
OVERLOAD_L = 1.0                    # L >= 1 -> expected demand exceeds 30 min of capacity
BUSY_L = 0.7
SAFE_L = 0.8                        # an alternative must stay below this after taking the order

# ---- geography / delivery ----
BBOX = (12.95, 13.15, 80.17, 80.29)  # lat_min, lat_max, lon_min, lon_max (rough Chennai box)
MAX_KM = 7.0
SPEED_KMPH_NORMAL = 22.0
SPEED_KMPH_PEAK = 14.0
HANDOFF_MIN = 2.0
MAX_ETA_MIN = 60.0                  # cap simulated delivery ETA at 1 hour

# ---- recommendation ----
MIN_SAVING_MIN = 8.0                # only suggest a switch if it saves at least this
MIN_SIMILARITY = 0.35
TOP_K = 3
PREF_WEIGHTS = {                    # sim, price, rating, headroom, speed
    "balanced": (0.35, 0.15, 0.15, 0.15, 0.20),
    "speed":    (0.25, 0.05, 0.10, 0.15, 0.45),
    "price":    (0.30, 0.35, 0.10, 0.10, 0.15),
    "quality":  (0.30, 0.05, 0.35, 0.10, 0.20),
}

# ---- simulation ----
HOUR_PROFILE = {8: .25, 9: .25, 10: .3, 11: .5, 12: .9, 13: 1.0, 14: .6, 15: .3, 16: .4,
                17: .6, 18: .8, 19: 1.0, 20: 1.0, 21: .8, 22: .4}
OPEN_HOUR, CLOSE_HOUR = 8, 23
HISTORY_DAYS = 28

# ---- kitchen stations (see engine.py): occupancy lasts until the food is ready ----
MAX_STATIONS = 14
STATION_TARGET = 0.95               # smallest station count whose saturated throughput is >= 95% of nominal capacity

# ---- request lifecycle ----
REQUEST_TTL_MIN = 15                # a recommendation can only be accepted within this many (simulated) minutes
MAX_STORED_REQUESTS = 50000

# ---- cooking queue ----
QUEUE_MAX_WAIT_MIN = 25.0           # an order waiting longer than this is served first (starvation guard)

# ---- model files ----
META_PATH = MODEL_DIR / "forecast_meta.json"
REAL_AREAS_CSV = DATA_DIR / "real_areas.csv"   # OPTIONAL real coordinates: columns area,lat,lon


def _env_bool(name, default):
    return os.getenv(name, str(int(default))).strip().lower() in ("1", "true", "yes", "on")


# ---- deployment settings (environment variables) ----
APP_ENV = os.getenv("APP_ENV", "dev").strip().lower()          # dev | production
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "")                 # protects /demo/* ; REQUIRED in production
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "300"))   # per client IP, 0 disables
AUTO_REBUILD_MODEL = _env_bool("AUTO_REBUILD_MODEL", True)

# ---- screen-monitoring companion (monitoring sessions) ----
MONITOR_API_KEY = os.getenv("MONITOR_API_KEY", "")     # protects /monitor/*; REQUIRED in production
MONITOR_SESSION_TTL_S = int(os.getenv("MONITOR_SESSION_TTL_S", "900"))   # inactivity expiry
MONITOR_TOMBSTONE_S = 600            # how long an expired/stopped session answers 410/409 before it is forgotten (404)
MONITOR_MAX_SESSIONS = 500
MONITOR_MAX_OBSERVATIONS = 2000      # per session
MONITOR_MAX_BODY_BYTES = 64 * 1024
MONITOR_CLOCK_SKEW_S = 300           # observed_at may be at most this far in the future
MONITOR_UNIDENTIFIED_RESET = 3       # consecutive unidentified observations before "current restaurant" is cleared
MONITOR_MAX_ANALYSED_DISHES = 5

# ---- name matching thresholds ----
MATCH_ACCEPT = 0.85                  # restaurant name score needed to identify a restaurant
MATCH_REVIEW = 0.60                  # below this the restaurant is "unknown"; between = "low_confidence" (never analysed)
MATCH_AMBIGUITY_MARGIN = 0.07        # two different restaurants closer than this -> ambiguous
OCR_LOW = 0.60                       # below this OCR confidence the acceptance threshold is raised
MATCH_ACCEPT_LOW_OCR = 0.92
DISH_ACCEPT = 0.82
DISH_REVIEW = 0.60
DISH_AMBIGUITY_MARGIN = 0.04

# ---- live weather (Open-Meteo) ----
# WEATHER_MODE: off (default, behaviour unchanged) | live (Open-Meteo). A demo scenario set via
# POST /weather/scenario overrides either mode until cleared.
WEATHER_MODE = os.getenv("WEATHER_MODE", "off").strip().lower()
WEATHER_URL = os.getenv("WEATHER_URL", "https://api.open-meteo.com/v1/forecast")
WEATHER_API_KEY = os.getenv("WEATHER_API_KEY", "")       # optional: Open-Meteo commercial plan only
WEATHER_TIMEOUT_S = float(os.getenv("WEATHER_TIMEOUT_S", "4"))
WEATHER_CACHE_S = int(os.getenv("WEATHER_CACHE_S", "600"))         # refresh live data every 10 min
WEATHER_STALE_MAX_S = int(os.getenv("WEATHER_STALE_MAX_S", "3600"))  # keep using old data this long if the API fails
WEATHER_RETRY_S = 60                    # after a failed call, wait this long before trying again
RAIN_MM_THRESHOLD = 0.3                 # precipitation (mm in the last interval) that counts as "raining"
RAIN_PROB_SOON = 60                     # % chance in the next 3 h that counts as "rain expected soon"
