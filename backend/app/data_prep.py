"""Turn the cleaned Chennai menu file into three tables: dishes, outlets, areas.

Coordinates: area coordinates are SYNTHETIC unless a real file (data/real_areas.csv with columns
area,lat,lon) covers every area used by an outlet. Synthetic coordinates are random points in a
Chennai-sized box: distances computed from them are NOT real distances.
"""
import warnings
import numpy as np
import pandas as pd
from . import config as C

COORD_SYNTHETIC, COORD_REAL = "synthetic", "real"


def validate_coordinates(df: pd.DataFrame, source: str = "coordinates") -> pd.DataFrame:
    """Reject missing, non-numeric or out-of-range latitude/longitude values."""
    missing = {"area", "lat", "lon"} - set(df.columns)
    if missing:
        raise ValueError(f"{source}: missing columns {sorted(missing)}")
    out = df.copy()
    out["area"] = out["area"].astype(str).str.strip()
    for col in ("lat", "lon"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    bad = out[out.lat.isna() | out.lon.isna()]
    if len(bad):
        raise ValueError(f"{source}: non-numeric or empty coordinates for areas {bad.area.tolist()[:5]}")
    bad = out[(out.lat < -90) | (out.lat > 90) | (out.lon < -180) | (out.lon > 180)]
    if len(bad):
        raise ValueError(f"{source}: latitude must be in [-90, 90] and longitude in [-180, 180]; "
                         f"bad areas {bad.area.tolist()[:5]}")
    if out.area.duplicated().any():
        raise ValueError(f"{source}: duplicate area rows {out.area[out.area.duplicated()].tolist()[:5]}")
    return out


def build_areas(outlet_areas, rng) -> pd.DataFrame:
    names = sorted(set(outlet_areas))
    la0, la1, lo0, lo1 = C.BBOX
    areas = pd.DataFrame({"area": names})
    areas["lat"] = rng.uniform(la0, la1, len(areas)).round(5)
    areas["lon"] = rng.uniform(lo0, lo1, len(areas)).round(5)
    areas["riders_base"] = rng.integers(3, 11, len(areas))          # always simulated
    areas["coord_source"] = COORD_SYNTHETIC

    if C.REAL_AREAS_CSV.exists():
        real = validate_coordinates(pd.read_csv(C.REAL_AREAS_CSV), str(C.REAL_AREAS_CSV))
        missing = sorted(set(names) - set(real.area))
        if missing:
            warnings.warn(f"{C.REAL_AREAS_CSV.name} does not cover {len(missing)} area(s) {missing[:5]}; "
                          "staying in SYNTHETIC coordinate mode (mixing real and random points would give "
                          "meaningless distances).", stacklevel=2)
        else:
            r = real.set_index("area").loc[names]
            areas["lat"], areas["lon"] = r.lat.to_numpy(), r.lon.to_numpy()
            areas["coord_source"] = COORD_REAL
    areas["synthetic_coords"] = areas.coord_source == COORD_SYNTHETIC      # legacy column kept for compatibility
    return validate_coordinates(areas, "areas").assign(riders_base=areas.riders_base,
                                                       coord_source=areas.coord_source,
                                                       synthetic_coords=areas.synthetic_coords)


def build_tables(save: bool = True):
    rng = np.random.default_rng(C.SEED)
    raw = pd.read_csv(C.RAW_CSV)

    # 1. keep real, cooked, non-duplicate dishes
    df = raw[(~raw.is_bulk_or_gift) & (~raw.is_addon) & (raw.is_cooked_item)].copy()
    df = df.drop_duplicates(["branch_id", "dish"])

    # 2. drop tiny outlets
    counts = df.groupby("branch_id").size()
    df = df[df.branch_id.isin(counts[counts >= C.MIN_DISHES_PER_OUTLET].index)].copy()

    # 3. ratings: only trust ratings with enough reviews
    ok = df.has_rating & (df.rating_count >= C.MIN_RATING_COUNT)
    df["rating_used"] = np.where(ok, df.rating_clean, np.nan)

    # 4. diet: only trust high-confidence labels
    df["diet_known"] = df.diet_confidence.str.startswith("high") | (df.diet_confidence == "name_rule")
    df["diet_used"] = np.where(df.diet_known, df.diet, "unknown")

    # 5. ids
    outlet_ids = {b: f"O{i + 1:03d}" for i, b in enumerate(sorted(df.branch_id.unique()))}
    df["outlet_id"] = df.branch_id.map(outlet_ids)
    df = df.sort_values(["outlet_id", "dish"]).reset_index(drop=True)
    df["dish_id"] = [f"D{i + 1:05d}" for i in range(len(df))]

    dishes = df[["dish_id", "outlet_id", "dish", "menu_category", "price_inr", "rating_used", "rating_count",
                 "diet_used", "dish_type", "effort_weight_est", "prep_time_min_est", "cuisine_derived",
                 "spice_level_est", "price_band"]].rename(columns={
        "dish": "name", "effort_weight_est": "weight", "prep_time_min_est": "prep_min",
        "cuisine_derived": "cuisine", "spice_level_est": "spice", "rating_used": "rating"})

    # 6. outlets with simulated kitchen capacity and popularity
    g = df.groupby("outlet_id")
    outlets = pd.DataFrame({
        "name": g.restaurant.first(), "brand": g.brand.first(), "area": g.area.first(),
        "n_dishes": g.size(), "total_rating_count": g.rating_count.sum(),
        "avg_rating": g.rating_used.mean().fillna(C.DEFAULT_RATING).round(2),
    }).reset_index()
    cap = 8 + 3.5 * np.log2(outlets.n_dishes) + rng.normal(0, 2, len(outlets))
    outlets["capacity"] = np.clip(np.round(cap), 10, 40).astype(int)      # weight units per 15 min (simulated)
    z = np.log1p(outlets.total_rating_count)
    z = (z - z.mean()) / z.std()
    outlets["rho"] = np.clip(0.55 * np.exp(0.5 * (0.6 * z + 0.8 * rng.normal(size=len(outlets)))), 0.15, 1.8).round(3)

    # 7. area coordinates (synthetic unless a complete real file is supplied)
    areas = build_areas(outlets.area, rng)

    if save:
        dishes.to_csv(C.DISHES_CSV, index=False)
        outlets.to_csv(C.OUTLETS_CSV, index=False)
        areas.to_csv(C.AREAS_CSV, index=False)
    return dishes, outlets, areas


def load_tables():
    areas = pd.read_csv(C.AREAS_CSV)
    if "coord_source" not in areas.columns:             # tables written by an older version
        areas["coord_source"] = np.where(areas.get("synthetic_coords", True), COORD_SYNTHETIC, COORD_REAL)
    return pd.read_csv(C.DISHES_CSV), pd.read_csv(C.OUTLETS_CSV), validate_coordinates(areas, str(C.AREAS_CSV)).assign(
        riders_base=areas.riders_base, coord_source=areas.coord_source)


def coordinate_mode(areas: pd.DataFrame) -> str:
    return COORD_REAL if (areas.coord_source == COORD_REAL).all() else COORD_SYNTHETIC


if __name__ == "__main__":
    d, o, a = build_tables()
    print(f"dishes={len(d)} outlets={len(o)} areas={len(a)} coordinate_mode={coordinate_mode(a)}")
