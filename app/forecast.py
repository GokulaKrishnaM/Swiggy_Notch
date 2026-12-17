"""30-minute demand forecast per outlet (weight units arriving in the next 30 minutes).

IMPORTANT: the training history is produced by app/simulator.py, so the reported accuracy shows that the
model can learn the simulator's patterns. It does NOT show accuracy on real restaurant demand.
"""
import json
import platform
import warnings
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.exceptions import InconsistentVersionWarning
from sklearn.metrics import mean_absolute_error, r2_score

from . import config as C

FEATURES = ["w0", "w1", "w2", "w3", "sum2", "sum4", "hour", "hsin", "hcos", "dow", "weekend",
            "rain", "event", "capacity", "rho"]


class ModelLoadError(RuntimeError):
    """The saved forecast model is missing, corrupted, or built with an incompatible environment."""


def make_features(w0, w1, w2, w3, t_min, dow, rain, event, capacity, rho) -> dict:
    h = t_min / 60.0
    return {"w0": w0, "w1": w1, "w2": w2, "w3": w3, "sum2": w0 + w1, "sum4": w0 + w1 + w2 + w3,
            "hour": h, "hsin": np.sin(2 * np.pi * h / 24), "hcos": np.cos(2 * np.pi * h / 24),
            "dow": dow, "weekend": (dow >= 5) * 1, "rain": rain * 1, "event": event * 1,
            "capacity": capacity, "rho": rho}


def training_table(history: pd.DataFrame, outlets: pd.DataFrame) -> pd.DataFrame:
    """One row per (day, outlet, decision time t).

    Features use only windows that END at or before t (lags 1..4 = [t-15,t), [t-30,t-15), ...).
    Target = arrivals in [t, t+30). Lags never cross midnight; before the first window of the day the
    lag is 0, which matches serving time (nothing has arrived yet). Rows without a full 30-minute
    future are dropped because the target is unknown.
    """
    h = history.merge(outlets[["outlet_id", "capacity", "rho"]], on="outlet_id").sort_values(["day", "outlet_id", "t"])
    g = h.groupby(["day", "outlet_id"])
    h["w0"], h["w1"], h["w2"], h["w3"] = (g.arr.shift(1), g.arr.shift(2), g.arr.shift(3), g.arr.shift(4))
    h["target"] = h.arr + g.arr.shift(-1)
    h = h.dropna(subset=["target"]).copy()
    for c in ("w0", "w1", "w2", "w3"):
        h[c] = h[c].fillna(0.0)
    f = make_features(h.w0, h.w1, h.w2, h.w3, h.t, h.dow, h.rain, h.event, h.capacity, h.rho)
    X = pd.DataFrame(f)[FEATURES]
    return X.assign(target=h.target.to_numpy(), day=h.day.to_numpy(), outlet_id=h.outlet_id.to_numpy(),
                    t=h.t.to_numpy())


def train(history: pd.DataFrame, outlets: pd.DataFrame, save: bool = True):
    tab = training_table(history, outlets)
    split = int(history.day.max() * 0.75)            # time-based split: earlier days train, later days test
    tr, te = tab[tab.day <= split], tab[tab.day > split]
    assert tr.day.max() < te.day.min(), "train/test days overlap"
    model = HistGradientBoostingRegressor(max_iter=250, learning_rate=0.08, random_state=C.SEED)
    model.fit(tr[FEATURES], tr.target)
    pred = model.predict(te[FEATURES])
    # baselines: (a) next 30 min = last 30 min, (b) historical mean for the same outlet and time of day
    prof = tr.groupby(["outlet_id", "t"]).target.mean().rename("prof")
    prof_pred = te.join(prof, on=["outlet_id", "t"]).prof.fillna(tr.target.mean()).to_numpy()
    metrics = {
        "train_days": f"0-{split}", "test_days": f"{split + 1}-{int(history.day.max())}",
        "train_rows": int(len(tr)), "test_rows": int(len(te)),
        "mae_model": round(float(mean_absolute_error(te.target, pred)), 3),
        "mae_baseline_last30": round(float(mean_absolute_error(te.target, te.sum2.to_numpy())), 3),
        "mae_baseline_same_time_mean": round(float(mean_absolute_error(te.target, prof_pred)), 3),
        "r2_model": round(float(r2_score(te.target, pred)), 3),
        "r2_baseline_last30": round(float(r2_score(te.target, te.sum2.to_numpy())), 3),
        "r2_baseline_same_time_mean": round(float(r2_score(te.target, prof_pred)), 3),
        "note": "Trained and tested on SIMULATED order history: this does not establish real-world accuracy.",
    }
    model.fit(tab[FEATURES], tab.target)             # refit on all days for serving
    if save:
        C.MODEL_DIR.mkdir(exist_ok=True)
        joblib.dump(model, C.MODEL_PATH)
        C.METRICS_PATH.write_text(json.dumps(metrics, indent=2))
        C.META_PATH.write_text(json.dumps({
            "sklearn": sklearn.__version__, "numpy": np.__version__, "pandas": pd.__version__,
            "python": platform.python_version(), "features": FEATURES, "seed": C.SEED,
            "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, indent=2))
    return model, metrics


def model_info() -> dict:
    return json.loads(C.META_PATH.read_text()) if C.META_PATH.exists() else {}


def load_model():
    """Load the saved model or raise ModelLoadError with a clear reason. Never hides version warnings."""
    if not C.MODEL_PATH.exists():
        raise ModelLoadError(f"forecast model file not found: {C.MODEL_PATH}. Run: python scripts/build_all.py")
    meta = model_info()
    if meta and meta.get("sklearn") != sklearn.__version__:
        raise ModelLoadError(f"model was trained with scikit-learn {meta.get('sklearn')} but {sklearn.__version__} "
                             "is installed. Retrain with: python scripts/build_all.py")
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            model = joblib.load(C.MODEL_PATH)
    except Exception as exc:                          # truncated / corrupted / incompatible pickle
        raise ModelLoadError(f"forecast model could not be read ({type(exc).__name__}: {exc}). "
                             "Retrain with: python scripts/build_all.py") from exc
    for w in caught:
        if issubclass(w.category, InconsistentVersionWarning):
            raise ModelLoadError(f"model/scikit-learn version mismatch: {w.message}")
        warnings.warn_explicit(w.message, w.category, w.filename, w.lineno)    # surface, do not suppress
    if getattr(model, "n_features_in_", len(FEATURES)) != len(FEATURES):
        raise ModelLoadError("model feature count does not match the application (rebuild the model)")
    probe = pd.DataFrame([make_features(0, 0, 0, 0, 720, 1, 0, 0, 20, 0.5)])[FEATURES]
    if not np.isfinite(model.predict(probe)).all():
        raise ModelLoadError("model returned a non-finite prediction on a probe row (rebuild the model)")
    return model


def rebuild_model(dishes, outlets):
    """Regenerate simulated history and retrain. Takes a few seconds."""
    from .simulator import generate_history
    hist = generate_history(outlets, dishes)
    model, metrics = train(hist, outlets)
    return model, metrics


def ensure_model(dishes, outlets, rebuild: bool = None):
    """Return (model, error). error is None when a usable model is loaded; otherwise a clear message."""
    rebuild = C.AUTO_REBUILD_MODEL if rebuild is None else rebuild
    try:
        return load_model(), None
    except ModelLoadError as first:
        if not rebuild:
            return None, str(first)
        warnings.warn(f"{first}; rebuilding the forecast model now", RuntimeWarning, stacklevel=2)
        try:
            rebuild_model(dishes, outlets)
            return load_model(), None
        except Exception as exc:
            return None, f"{first} | rebuild failed: {exc}"
