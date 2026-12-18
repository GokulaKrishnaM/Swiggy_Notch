"""One command to rebuild tables, history and the forecast model."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import time
from app import config as C
from app.data_prep import build_tables
from app.simulator import generate_history
from app.forecast import train

t = time.time()
dishes, outlets, areas = build_tables()
print(f"tables: dishes={len(dishes)} outlets={len(outlets)} areas={len(areas)}")
hist = generate_history(outlets, dishes)
hist.to_csv(C.HISTORY_CSV, index=False)
print(f"history windows: {len(hist)} ({time.time() - t:.1f}s)")
_, m = train(hist, outlets)
print("forecast metrics:", m)
