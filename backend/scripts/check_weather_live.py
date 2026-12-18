"""Check the REAL Open-Meteo connection from your own machine (the build workspace could not reach it).

    python scripts/check_weather_live.py

Calls Open-Meteo once for every area, prints the weather per area, and exits 1 if the call failed.
"""
import pathlib
import sys

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app import config as C            # noqa: E402
from app.weather import WeatherService  # noqa: E402

C.WEATHER_MODE = "live"
w = WeatherService(pd.read_csv(C.DATA_DIR / "weather_points.csv"))
w.refresh_if_due(force=True)
s = w.summary()
if s["last_error"] or not s["areas_with_weather"]:
    print("FAILED:", s["last_error"])
    sys.exit(1)
print(f"OK: {s['areas_with_weather']} areas, fetched {s['fetched_at']}, raining in {len(s['areas_raining'])}\n")
for a in sorted(w.area_point):
    v = w.area(a)
    print(f"{a:28s} {v['description']:18s} rain={str(v['raining']):5s} {v['rain_rate_mm_per_h']:5.1f} mm/h "
          f"{v['temperature_c']} C  next3h={v['rain_probability_next_3h']}%  ({v['point_source']})")
