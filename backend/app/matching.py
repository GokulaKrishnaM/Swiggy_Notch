"""Fuzzy identification of a restaurant and its dishes from OCR-style text (standard library only).

Nothing here guesses: every function returns a status ("matched", "ambiguous", "low_confidence", "unknown", ...) and
a score, and callers only act on "matched". Names are compared against the existing dataset only.
"""
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

from . import config as C

STOP = {"the", "restaurant", "restaurants", "and", "by", "of", "a"}
DISH_STOP = {"the", "and", "of", "a", "with"}


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = s.lower().replace("&", " and ")
    s = re.sub(r"['’`]", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def tokens(s: str, stop=STOP):
    return [t for t in normalize(s).split() if t not in stop]


@lru_cache(maxsize=50000)
def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _tm(a: str, b: str) -> float:
    """Word similarity; a pair that is not clearly the same word (< 0.8) counts for much less."""
    s = _sim(a, b)
    return s if s >= 0.8 else s * 0.5


def score_tokens(q, c) -> float:
    """Similarity of two token lists in [0, 1]. Handles typos and incomplete or over-complete names."""
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    qs, cs = " ".join(q), " ".join(c)
    seq = _sim(qs, cs)
    qcov = sum(max(_tm(t, u) for u in c) for t in q) / len(q)
    ccov = sum(max(_tm(u, t) for t in q) for u in c) / len(c)
    base = 0.4 * seq + 0.4 * qcov + 0.2 * ccov
    if qcov >= 0.9 and len(c) > len(q):                    # incomplete name: every typed word is inside the candidate
        base = max(base, 0.80 + 0.12 * len(q) / len(c))
    elif ccov >= 0.9 and len(q) > len(c):                  # over-complete name: the candidate's words are all in the text
        base = max(base, 0.80 + 0.12 * len(c) / len(q))
    return min(base, 0.999)


def cover(q, c) -> float:
    """Share of the query's words that clearly appear in the candidate."""
    return sum(max(_sim(t, u) for u in c) >= 0.8 for t in q) / len(q) if q else 0.0


# ------------------------------------------------------------------ restaurants
class RestaurantMatcher:
    """Matches a name to a restaurant (a name shared by one or more branches/outlets) and then to a branch."""

    def __init__(self, outlets, dishes):
        self.outlets = outlets.reset_index(drop=True) if "outlet_id" in outlets.columns else outlets.reset_index()
        self.names = sorted(self.outlets.name.unique())
        self.tok = {n: tokens(n) for n in self.names}
        self.branches = {n: g.to_dict("records") for n, g in self.outlets.groupby("name")}
        self.area_tok = {a: tokens(a) for a in self.outlets.area.unique()}
        self.menu_tok = {o: [(r.dish_id, tokens(r.name, DISH_STOP)) for r in g.itertuples()]
                         for o, g in dishes.groupby("outlet_id")}

    def rank(self, name: str, top=4):
        q = tokens(name)
        scored = sorted(((score_tokens(q, self.tok[n]), n) for n in self.names), reverse=True)
        return [(round(s, 3), n) for s, n in scored[:top]]

    def identify(self, name: str, ocr_confidence: float = 1.0):
        """Return dict(status, score, name, ranked, threshold).
        status: matched | ambiguous | low_confidence | unknown. Only "matched" may be analysed."""
        ranked = self.rank(name)
        low_ocr = ocr_confidence < C.OCR_LOW
        accept, soft = (C.MATCH_ACCEPT_LOW_OCR, 0.88) if low_ocr else (C.MATCH_ACCEPT, 0.80)
        out = dict(ranked=[dict(name=n, score=s) for s, n in ranked], threshold=accept)
        if not tokens(name) or not ranked or ranked[0][0] < C.MATCH_REVIEW:
            return dict(out, status="unknown", score=ranked[0][0] if ranked else 0.0, name=None)
        best = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else 0.0
        q = tokens(name)
        best_cover = cover(q, self.tok[best[1]])
        # competitors: similarly scored restaurants that explain at least as much of the typed name as the best one
        close = [n for s, n in ranked if s >= C.MATCH_REVIEW and best[0] - s < C.MATCH_AMBIGUITY_MARGIN
                 and cover(q, self.tok[n]) >= best_cover - 1e-9]
        if best[0] >= soft and len(close) > 1:
            return dict(out, status="ambiguous", score=best[0], name=None, candidates=close)
        # accept on a high score, or on a decent score with a clear lead over the runner-up
        if best[0] >= accept or (best[0] >= soft and best[0] - second >= 0.20):
            return dict(out, status="matched", score=best[0], name=best[1])
        return dict(out, status="low_confidence", score=best[0], name=best[1])

    def resolve_branch(self, restaurant: str, area: str = None, dish_names=()):
        """Pick the outlet of a matched restaurant. Returns (outlet_row | None, basis, candidates)."""
        cands = self.branches[restaurant]
        if len(cands) == 1:
            return cands[0], "single_branch", cands
        if area:
            aq = tokens(area)
            scored = sorted(((score_tokens(aq, self.area_tok[c["area"]]), c) for c in cands), key=lambda x: -x[0])
            if scored[0][0] >= 0.85 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= C.MATCH_AMBIGUITY_MARGIN):
                return scored[0][1], "visible_area", cands
            return None, "area_not_found_among_branches", cands
        if dish_names:                                              # dishes can separate branches with different menus
            hits = []
            for c in cands:
                menu = self.menu_tok.get(c["outlet_id"], [])
                n = 0
                for d in dish_names:
                    q = tokens(d, DISH_STOP)
                    if q and any(score_tokens(q, m) >= C.DISH_ACCEPT for _, m in menu):
                        n += 1
                hits.append((n, c))
            hits.sort(key=lambda x: -x[0])
            if hits[0][0] > 0 and hits[0][0] > hits[1][0]:
                return hits[0][1], "dish_evidence", cands
        return None, "branch_ambiguous", cands


# ------------------------------------------------------------------ dishes
DIET_FAMILY = {"veg": "veg", "non-veg": "nonveg", "egg": "nonveg"}


def _variants(name: str):
    plain = re.sub(r"\([^)]*\)", " ", name or "")
    out = [tokens(name, DISH_STOP)]
    p = tokens(plain, DISH_STOP)
    if p and p != out[0]:
        out.append(p)
    return out


def match_dishes(observed, menu, strict=True):
    """observed: list of dicts(name, price?, diet_marker?); menu: DataFrame of ONE outlet's dishes.

    Returns (matched, ambiguous, unmatched). Candidates come only from the supplied menu, so a dish can never
    be matched to another restaurant. An observed veg/non-veg marker never matches a dish with the opposite diet.
    """
    rows = list(menu.itertuples())
    menu_tok = [_variants(r.name) for r in rows]
    matched, ambiguous, unmatched, used = [], [], [], set()
    for ob in observed:
        q_variants = _variants(ob["name"])
        marker = DIET_FAMILY.get(ob.get("diet_marker") or "", None)
        scored, conflict_best = [], None
        for r, mv in zip(rows, menu_tok):
            s = max(score_tokens(q, m) for q in q_variants for m in mv)
            price = ob.get("price")
            if price is not None and r.price_inr and r.price_inr > 0:
                rel = abs(price - r.price_inr) / r.price_inr
                s += 0.03 if rel <= 0.10 else (-0.05 if rel > 0.35 else 0.0)
            fam = DIET_FAMILY.get(r.diet_used)
            if marker and fam and marker != fam:
                if conflict_best is None or s > conflict_best[0]:
                    conflict_best = (s, r)
                continue                                         # diet restriction: never match the opposite diet
            scored.append((min(s, 1.0), r))
        scored.sort(key=lambda x: -x[0])
        if not scored or scored[0][0] < C.DISH_REVIEW:
            reason = "no similar dish on this restaurant's menu"
            if conflict_best and conflict_best[0] >= C.DISH_ACCEPT:
                reason = f"closest dish '{conflict_best[1].name}' has the opposite veg/non-veg label"
            unmatched.append(dict(observed_name=ob["name"], reason=reason, closest=None))
            continue
        best = scored[0]
        if best[0] < C.DISH_ACCEPT:
            unmatched.append(dict(observed_name=ob["name"], reason="low confidence",
                                  closest=dict(dish_id=best[1].dish_id, name=best[1].name, score=round(best[0], 3))))
            continue
        close = [x for x in scored if x[0] >= C.DISH_ACCEPT and best[0] - x[0] < C.DISH_AMBIGUITY_MARGIN
                 and normalize(x[1].name) != normalize(best[1].name)]
        if close:
            ambiguous.append(dict(observed_name=ob["name"], candidates=[
                dict(dish_id=x[1].dish_id, name=x[1].name, score=round(x[0], 3), price=float(x[1].price_inr))
                for x in [best] + close[:2]]))
            continue
        if best[1].dish_id in used:
            continue                                             # the same menu dish was already matched
        used.add(best[1].dish_id)
        r = best[1]
        matched.append(dict(observed_name=ob["name"], observed_price=ob.get("price"), dish_id=r.dish_id, name=r.name,
                            price=float(r.price_inr), diet=r.diet_used, confidence=round(best[0], 3),
                            observed_diet_marker=ob.get("diet_marker")))
    return matched, ambiguous, unmatched
