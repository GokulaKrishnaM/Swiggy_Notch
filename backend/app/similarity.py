"""Dish similarity. Vectors are built once; one lookup is a single sparse dot product."""
import numpy as np
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import OneHotEncoder, normalize

CAT_WEIGHTS = {"dish_type": 0.8, "cuisine": 0.6, "diet_used": 0.4, "spice": 0.3, "price_band": 0.3}


class DishIndex:
    def __init__(self, dishes):
        self.dishes = dishes.reset_index(drop=True)
        names = self.dishes.name.fillna("").str.lower()
        blocks = [normalize(TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 4), min_df=2).fit_transform(names))]
        for col, w in CAT_WEIGHTS.items():
            enc = OneHotEncoder(handle_unknown="ignore").fit_transform(self.dishes[[col]].fillna("na").astype(str))
            blocks.append(normalize(enc) * w)
        self.M = normalize(sparse.hstack(blocks).tocsr())
        self.pos = {d: i for i, d in enumerate(self.dishes.dish_id)}
        self.outlet_idx = {o: g.index.to_numpy() for o, g in self.dishes.groupby("outlet_id")}
        self.diet = self.dishes.diet_used.to_numpy()

    def sims(self, dish_id: str) -> np.ndarray:
        i = self.pos[dish_id]
        return (self.M @ self.M[i].T).toarray().ravel()

    def best_in_outlet(self, dish_id: str, outlet_id: str, sims=None, strict_veg: bool = False):
        """Most similar dish inside one outlet. A veg dish is never replaced by a non-veg one.
        strict_veg=True: only dishes labelled veg qualify (unknown labels are excluded too)."""
        s = self.sims(dish_id) if sims is None else sims
        idx = self.outlet_idx.get(outlet_id)
        if idx is None or len(idx) == 0:
            return None
        cand = s[idx].copy()
        if strict_veg:
            cand[self.diet[idx] != "veg"] = -1
        elif self.diet[self.pos[dish_id]] == "veg":
            cand[np.isin(self.diet[idx], ["non-veg", "egg"])] = -1
        j = int(np.argmax(cand))
        if cand[j] < 0:
            return None
        return self.dishes.dish_id.iloc[idx[j]], float(cand[j])

    def search(self, q: str, limit: int = 20):
        m = self.dishes[self.dishes.name.str.contains(q, case=False, na=False, regex=False)]
        return m.head(limit)
