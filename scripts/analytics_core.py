# -*- coding: utf-8 -*-
"""Clean-room zero-imputation QC, statistical inference, OLS, and fold-local CV."""
from __future__ import annotations

import math
import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

try:
    import numpy as np  # type: ignore
except ImportError:
    np = None

try:
    from scipy import stats as sp_stats  # type: ignore
except ImportError:
    sp_stats = None

try:
    from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor  # type: ignore
    from sklearn.linear_model import LogisticRegression, Ridge  # type: ignore
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False

RNG_SEED = 42
BLANK_TOKENS = {"", ".", "-"}
MISSING_SENTINEL_TOKENS = {"na", "n/a", "nan", "null", "none", "missing", "inf", "-inf", "#n/a", "n.a."}
SENTINEL_VALS = {-999.0, -9999.0, -99999.0, 9999.0, 99999.0, -99.0}
LOD_RE = re.compile(r"^[<≤]\s*-?\d+(?:\.\d+)?(?:\s*[a-zA-Z/%μ]+)?" + r"$|^(?:<lod|lod|nd|bdl|blq)$", re.I)

_T975_TABLE = {
    1: 12.7062, 2: 4.3027, 3: 3.1824, 4: 2.7764, 5: 2.5706,
    6: 2.4469, 7: 2.3646, 8: 2.3060, 9: 2.2622, 10: 2.2281,
    11: 2.2010, 12: 2.1788, 13: 2.1604, 14: 2.1448, 15: 2.1314,
    16: 2.1199, 17: 2.1098, 18: 2.1009, 19: 2.0930, 20: 2.0860,
    25: 2.0595, 30: 2.0423, 40: 2.0211, 60: 2.0003, 120: 1.9799,
}


def _t_crit_975(df: float) -> float:
    if df <= 0:
        return 1.96
    if sp_stats is not None:
        try:
            return float(sp_stats.t.ppf(0.975, df))
        except Exception:
            pass
    d = max(1, int(round(df)))
    if d in _T975_TABLE:
        return _T975_TABLE[d]
    keys = sorted(_T975_TABLE.keys())
    if d > keys[-1]:
        return 1.96 + 2.372 / d
    for i in range(len(keys) - 1):
        if keys[i] < d < keys[i + 1]:
            lo, hi = keys[i], keys[i + 1]
            frac = (d - lo) / (hi - lo)
            return _T975_TABLE[lo] + frac * (_T975_TABLE[hi] - _T975_TABLE[lo])
    return 1.96


@dataclass
class QcOutcome:
    cleaned_rows: list[dict[str, Any]]
    audit_rows: list[dict[str, Any]]
    summary: dict[str, Any]
    numeric_matrix: dict[str, list[float | None]]
    iqr_outlier_rows: dict[str, list[int]]
    dup_row_indices: list[int]
    imbalance: dict[str, Any]
    leakage: dict[str, Any]
    flags_by_row: list[list[str]] = field(default_factory=list)
    anomaly_cells: list[dict[str, Any]] = field(default_factory=list)


def _fmt_p(p: float | None) -> str:
    if p is None or not math.isfinite(p):
        return "cannot_determine"
    if p < 1e-4:
        return f"{p:.3e}"
    return f"{p:.6f}"


def _classify_token(raw: Any) -> tuple[str, float | None]:
    if raw is None:
        return "null_or_empty", None
    s = str(raw).strip()
    low = s.lower()
    if low in BLANK_TOKENS:
        return "null_or_empty", None
    if low in MISSING_SENTINEL_TOKENS:
        return "sentinel_missing", None
    if LOD_RE.match(s):
        return "left_censored_lod", None
    try:
        v = float(s)
    except ValueError:
        return "non_numeric_string", None
    if not math.isfinite(v):
        return "null_or_empty", None
    if v in SENTINEL_VALS:
        return "sentinel_missing", None
    if v == 0.0:
        return "true_zero", 0.0
    return "valid_nonzero", v


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _std(xs: list[float], ddof: int = 1) -> float:
    n = len(xs)
    if n <= ddof:
        return 0.0
    m = _mean(xs)
    return math.sqrt(max(0.0, sum((x - m) ** 2 for x in xs) / (n - ddof)))


def _quantile(sorted_xs: list[float], q: float) -> float:
    if not sorted_xs:
        return 0.0
    pos = q * (len(sorted_xs) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_xs[lo]
    return sorted_xs[lo] + (pos - lo) * (sorted_xs[hi] - sorted_xs[lo])


def _median(xs: list[float]) -> float:
    return _quantile(sorted(xs), 0.5) if xs else 0.0


def _iqr_bounds(xs: list[float]) -> tuple[float, float, float, float]:
    s = sorted(xs)
    q1 = _quantile(s, 0.25)
    q3 = _quantile(s, 0.75)
    iqr = q3 - q1
    return q1, q3, q1 - 1.5 * iqr, q3 + 1.5 * iqr


def _skewness(xs: list[float]) -> float:
    n = len(xs)
    sd = _std(xs, 1)
    if n < 3 or sd == 0.0:
        return 0.0
    m = _mean(xs)
    return sum(((x - m) / sd) ** 3 for x in xs) / n


def _ranks(xs: list[float]) -> list[float]:
    n = len(xs)
    order = sorted(range(n), key=lambda i: xs[i])
    out = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            out[order[k]] = avg_r
        i = j + 1
    return out


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = _mean(xs), _mean(ys)
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    dx = math.sqrt(sum((a - mx) ** 2 for a in xs))
    dy = math.sqrt(sum((b - my) ** 2 for b in ys))
    if dx == 0.0 or dy == 0.0:
        return 0.0
    return max(-1.0, min(1.0, num / (dx * dy)))


def _spearman(xs: list[float], ys: list[float]) -> float:
    return _pearson(_ranks(xs), _ranks(ys))


def _norm_sf(z: float) -> float:
    return 0.5 * math.erfc(max(0.0, z) / math.sqrt(2.0))


def _chi2_sf_approx(x: float, df: int) -> float:
    if df <= 0:
        return 1.0
    if x <= 0.0:
        return 1.0
    if sp_stats is not None:
        return float(sp_stats.chi2.sf(x, df))
    # Wilson-Hilferty cube-root approximation
    k = float(df)
    z = ((x / k) ** (1.0 / 3.0) - (1.0 - 2.0 / (9.0 * k))) / math.sqrt(2.0 / (9.0 * k))
    return _norm_sf(z)


def _solve_linear(A: list[list[float]], b: list[float]) -> list[float] | None:
    m = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(m):
        piv = max(range(col, m), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            return None
        M[col], M[piv] = M[piv], M[col]
        d = M[col][col]
        for j in range(col, m + 1):
            M[col][j] /= d
        for r in range(m):
            if r == col:
                continue
            fac = M[r][col]
            for j in range(col, m + 1):
                M[r][j] -= fac * M[col][j]
    return [M[i][m] for i in range(m)]


def _invert_matrix(A: list[list[float]]) -> list[list[float]] | None:
    m = len(A)
    aug = [A[i][:] + [1.0 if i == j else 0.0 for j in range(m)] for i in range(m)]
    for col in range(m):
        piv = max(range(col, m), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-12:
            return None
        aug[col], aug[piv] = aug[piv], aug[col]
        d = aug[col][col]
        for j in range(2 * m):
            aug[col][j] /= d
        for r in range(m):
            if r == col:
                continue
            fac = aug[r][col]
            for j in range(2 * m):
                aug[r][j] -= fac * aug[col][j]
    return [row[m:] for row in aug]


def run_zero_impute_qc(columns: list[str], rows: list[dict[str, Any]], profile: dict[str, Any]) -> QcOutcome:
    num_cols = set(profile.get("numeric_columns") or [])
    group_col = profile.get("group_column")
    id_cols = set(profile.get("id_columns") or [])
    val_col = profile.get("value_column")
    n = len(rows)

    numeric_matrix: dict[str, list[float | None]] = {c: [] for c in profile.get("numeric_columns") or []}
    audit_rows: list[dict[str, Any]] = []
    iqr_outlier_rows: dict[str, list[int]] = {}
    flags_by_row: list[list[str]] = [[] for _ in range(n)]
    anomaly_cells: list[dict[str, Any]] = []
    true_zero_total = 0
    non_valid_total = 0

    for col in columns:
        counts = Counter()
        parsed_vals: list[float | None] = []
        is_num = col in num_cols
        for idx, r in enumerate(rows):
            raw_v = r.get(col, "")
            cat, num = _classify_token(raw_v)
            counts[cat] += 1
            if is_num:
                parsed_vals.append(num)
                if cat in ("sentinel_missing", "left_censored_lod", "non_numeric_string"):
                    flags_by_row[idx].append(f"{col}:{cat}")
                    non_valid_total += 1
                    if len(anomaly_cells) < 40:
                        anomaly_cells.append({"row": idx + 1, "column": col, "raw_value": str(raw_v), "bucket": cat})
                elif cat == "null_or_empty":
                    flags_by_row[idx].append(f"{col}:missing")
                    non_valid_total += 1
                    if len(anomaly_cells) < 40:
                        anomaly_cells.append({"row": idx + 1, "column": col, "raw_value": str(raw_v), "bucket": cat})
                elif cat == "true_zero":
                    true_zero_total += 1
            else:
                if cat in ("null_or_empty", "sentinel_missing"):
                    flags_by_row[idx].append(f"{col}:{cat}")
                    if len(anomaly_cells) < 40:
                        anomaly_cells.append({"row": idx + 1, "column": col, "raw_value": str(raw_v), "bucket": cat})
        out_iqr: list[int] = []
        out_modz = 0
        const_zero = False
        if is_num:
            numeric_matrix[col] = parsed_vals
            valid = [v for v in parsed_vals if v is not None]
            if valid:
                const_zero = _std(valid, 1) == 0.0
                if len(valid) >= 4 and not const_zero:
                    _, _, lo, hi = _iqr_bounds(valid)
                    med = _median(valid)
                    mad = _median([abs(x - med) for x in valid])
                    for idx, v in enumerate(parsed_vals):
                        if v is None:
                            continue
                        if v < lo or v > hi:
                            out_iqr.append(idx + 1)
                            flags_by_row[idx].append(f"{col}:iqr_outlier")
                        if mad > 0 and abs(0.6745 * (v - med) / mad) > 3.5:
                            out_modz += 1
                iqr_outlier_rows[col] = out_iqr
        # Avoid inflating missing_rate=1.0 for categorical/ID columns containing non-numeric labels
        if is_num:
            miss_cnt = counts["null_or_empty"] + counts["sentinel_missing"] + counts["left_censored_lod"] + counts["non_numeric_string"]
        else:
            miss_cnt = counts["null_or_empty"] + counts["sentinel_missing"]
        audit_rows.append(
            {
                "column": col,
                "n_total": n,
                "valid_nonzero": counts["valid_nonzero"],
                "true_zero": counts["true_zero"],
                "null_or_empty": counts["null_or_empty"],
                "sentinel_missing": counts["sentinel_missing"],
                "left_censored_lod": counts["left_censored_lod"],
                "non_numeric_string": (counts["non_numeric_string"] if is_num else 0),
                "text_categorical": (0 if is_num else counts["non_numeric_string"] + counts["left_censored_lod"]),
                "missing_rate": round(miss_cnt / max(n, 1), 4),
                "iqr_outliers": len(out_iqr),
                "modz_outliers": out_modz,
                "constant_variance_zero": const_zero,
            }
        )

    # Exact duplicate detection (1-based row index of duplicates)
    seen_full: set[tuple[str, ...]] = set()
    dup_indices: list[int] = []
    for idx, r in enumerate(rows):
        sig = tuple(str(r.get(c, "")).strip() for c in columns)
        if sig in seen_full:
            dup_indices.append(idx + 1)
            flags_by_row[idx].append("exact_duplicate")
        else:
            seen_full.add(sig)

    # Feature-only duplicate check (for cross-fold CV risk)
    feat_cols = [c for c in profile.get("numeric_columns") or [] if c not in id_cols and c != val_col]
    seen_feat: set[tuple[str, ...]] = set()
    dup_feat = 0
    if feat_cols:
        for r in rows:
            fsig = tuple(str(r.get(c, "")).strip() for c in feat_cols)
            if fsig in seen_feat:
                dup_feat += 1
            else:
                seen_feat.add(fsig)

    # Group counts & imbalance
    raw_grp: Counter[str] = Counter()
    excl_grp: Counter[str] = Counter()
    anal_grp: Counter[str] = Counter()
    if group_col and group_col in columns:
        for idx, r in enumerate(rows):
            g = str(r.get(group_col, "")).strip() or "(missing)"
            raw_grp[g] += 1
            if val_col and val_col in numeric_matrix and numeric_matrix[val_col][idx] is None:
                excl_grp[g] += 1
            else:
                anal_grp[g] += 1
    non_empty_counts = [v for v in anal_grp.values() if v > 0]
    imb_ratio = round(max(non_empty_counts) / max(min(non_empty_counts), 1), 3) if non_empty_counts else 1.0

    # Complete-case count across numeric columns
    complete_cases = 0
    cleaned_rows: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        all_ok = all(numeric_matrix[c][idx] is not None for c in numeric_matrix) if numeric_matrix else True
        if all_ok:
            complete_cases += 1
        rec: dict[str, Any] = {"_source_row": idx + 1}
        for c in columns:
            if c in numeric_matrix:
                parsed_v = numeric_matrix[c][idx]
                rec[c] = "" if parsed_v is None else r.get(c, "")
            else:
                rec[c] = r.get(c, "")
        rec["_qc_flag"] = ";".join(flags_by_row[idx]) if flags_by_row[idx] else "ok"
        cleaned_rows.append(rec)

    summary = {
        "raw_rows": n,
        "unique_rows": n - len(dup_indices),
        "exact_duplicate_rows": len(dup_indices),
        "complete_case_rows": complete_cases,
        "imputation_applied": False,
        "true_zero_cells_preserved": true_zero_total,
        "flagged_non_valid_numeric_cells": non_valid_total,
        "raw_group_counts": dict(raw_grp),
        "excluded_missing_by_group": dict(excl_grp),
        "analytic_group_counts": dict(anal_grp),
        "imbalance_ratio": imb_ratio,
    }
    imbalance = {"group_column": group_col, "analytic_counts": dict(anal_grp), "ratio_max_to_min": imb_ratio, "imbalanced": imb_ratio >= 2.0}
    leakage = {"duplicate_feature_rows_cross_fold_risk": dup_feat, "high_collinear_leak_pairs": []}
    return QcOutcome(cleaned_rows, audit_rows, summary, numeric_matrix, iqr_outlier_rows, dup_indices, imbalance, leakage, flags_by_row, anomaly_cells)


def describe_numeric(numeric_matrix: dict[str, list[float | None]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for col, vals in numeric_matrix.items():
        clean = [v for v in vals if v is not None]
        if not clean:
            out.append({"column": col, "n": 0, "mean": None, "sd": None, "median": None, "q1": None, "q3": None, "ci95_low": None, "ci95_high": None, "min": None, "max": None, "skew": None})
            continue
        m = _mean(clean)
        sd = _std(clean, 1)
        s = sorted(clean)
        q1, q3 = _quantile(s, 0.25), _quantile(s, 0.75)
        se = sd / math.sqrt(len(clean)) if len(clean) > 0 else 0.0
        tc = _t_crit_975(len(clean) - 1) if len(clean) > 1 else 1.96
        out.append(
            {
                "column": col,
                "n": len(clean),
                "mean": round(m, 4),
                "sd": round(sd, 4),
                "median": round(_quantile(s, 0.5), 4),
                "q1": round(q1, 4),
                "q3": round(q3, 4),
                "ci95_low": round(m - tc * se, 4),
                "ci95_high": round(m + tc * se, 4),
                "min": round(s[0], 4),
                "max": round(s[-1], 4),
                "skew": round(_skewness(clean), 4),
            }
        )
    return out


def _holm_adjust(ps: list[float]) -> list[float]:
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    adj = [0.0] * m
    running = 0.0
    for rank, idx in enumerate(order):
        val = min(1.0, (m - rank) * ps[idx])
        running = max(running, val)
        adj[idx] = running
    return adj


def _bh_adjust(ps: list[float]) -> list[float]:
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i], reverse=True)
    adj = [0.0] * m
    running = 1.0
    for pos, idx in enumerate(order):
        rank = m - pos
        val = min(1.0, (m / max(rank, 1)) * ps[idx])
        running = min(running, val)
        adj[idx] = running
    return adj


def _welch_t_pair(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    n1, n2 = len(xs), len(ys)
    m1, m2 = _mean(xs), _mean(ys)
    v1, v2 = _std(xs, 1) ** 2, _std(ys, 1) ** 2
    se2 = v1 / n1 + v2 / n2
    if se2 <= 0.0:
        return 0.0, float(n1 + n2 - 2), 1.0
    t = (m1 - m2) / math.sqrt(se2)
    denom = ((v1 / n1) ** 2) / max(n1 - 1, 1) + ((v2 / n2) ** 2) / max(n2 - 1, 1)
    df = (se2 ** 2) / denom if denom > 0 else float(n1 + n2 - 2)
    if sp_stats is not None:
        p = float(sp_stats.ttest_ind(xs, ys, equal_var=False).pvalue)
    else:
        p = 2.0 * _norm_sf(abs(t))
    return t, df, p


def _hedges_g(xs: list[float], ys: list[float]) -> float:
    n1, n2 = len(xs), len(ys)
    v1, v2 = _std(xs, 1) ** 2, _std(ys, 1) ** 2
    pooled = math.sqrt(max(0.0, ((n1 - 1) * v1 + (n2 - 1) * v2) / max(n1 + n2 - 2, 1)))
    if pooled == 0.0:
        return 0.0
    j = 1.0 - 3.0 / max(4.0 * (n1 + n2) - 9.0, 1.0)
    return j * (_mean(xs) - _mean(ys)) / pooled


def _cliffs_delta(xs: list[float], ys: list[float]) -> float:
    gt = sum(1 for x in xs for y in ys if x > y)
    lt = sum(1 for x in xs for y in ys if x < y)
    return (gt - lt) / max(len(xs) * len(ys), 1)


def _kruskal_wallis(groups: list[list[float]]) -> tuple[float, int, float, float]:
    pooled = [v for g in groups for v in g]
    N = len(pooled)
    k = len(groups)
    ranks = _ranks(pooled)
    pos = 0
    h_num = 0.0
    for g in groups:
        ni = len(g)
        rg = sum(ranks[pos : pos + ni])
        pos += ni
        h_num += (rg ** 2) / ni
    H = (12.0 / (N * (N + 1))) * h_num - 3.0 * (N + 1)
    # Tie correction
    rcounts = Counter(pooled)
    tie_sum = sum(c ** 3 - c for c in rcounts.values() if c > 1)
    denom = 1.0 - tie_sum / max(N ** 3 - N, 1)
    if denom > 0:
        H /= denom
    df = k - 1
    p = float(sp_stats.kruskal(*groups).pvalue) if sp_stats is not None else _chi2_sf_approx(H, df)
    eps2 = max(0.0, min(1.0, (H - k + 1) / max(N - k, 1)))
    return H, df, p, eps2


def run_group_inference(
    rows: list[dict[str, Any]],
    qc: QcOutcome,
    group_col: str | None,
    value_col: str | None,
    alpha: float = 0.05,
) -> dict[str, Any]:
    if not group_col or not value_col or value_col not in qc.numeric_matrix:
        return {"estimable": False, "reason": "missing_group_or_value_column", "low_n_groups": []}
    buckets: dict[str, list[float]] = defaultdict(list)
    for idx, r in enumerate(rows):
        g = str(r.get(group_col, "")).strip()
        v = qc.numeric_matrix[value_col][idx]
        if g and v is not None:
            buckets[g].append(v)
    if len(buckets) < 2:
        return {"estimable": False, "reason": "fewer_than_two_groups", "low_n_groups": list(buckets.keys())}

    names = sorted(buckets.keys())
    groups = [buckets[k] for k in names]
    group_desc = []
    low_n = []
    normality = {}
    all_normal = True
    for name, g in zip(names, groups):
        s = sorted(g)
        m, sd = _mean(g), _std(g, 1)
        se = sd / math.sqrt(len(g)) if g else 0.0
        tc = _t_crit_975(len(g) - 1) if len(g) > 1 else 1.96
        group_desc.append(
            {
                "group": name,
                "n": len(g),
                "mean": round(m, 4),
                "sd": round(sd, 4),
                "median": round(_quantile(s, 0.5), 4),
                "iqr": round(_quantile(s, 0.75) - _quantile(s, 0.25), 4),
                "ci95": [round(m - tc * se, 4), round(m + tc * se, 4)],
                "ci_method": f"student_t(df={max(len(g) - 1, 0)})",
            }
        )
        if len(g) < 3:
            low_n.append(name)
            all_normal = False
            normality[name] = {"test": "none", "p": None, "normal": False}
        elif sp_stats is not None and 3 <= len(g) <= 5000:
            stat, pval = sp_stats.shapiro(g)
            ok = float(pval) >= alpha
            all_normal = all_normal and ok
            normality[name] = {"test": "shapiro", "stat": round(float(stat), 4), "p": float(pval), "p_fmt": _fmt_p(float(pval)), "normal": ok}
        else:
            sk = _skewness(g)
            ok = abs(sk) <= 1.0
            all_normal = all_normal and ok
            normality[name] = {"test": "skew_fallback", "stat": round(sk, 4), "p": None, "normal": ok}

    if low_n:
        return {"estimable": False, "reason": "group_n_below_3", "low_n_groups": low_n, "groups": group_desc}
    if all(_std(g, 1) == 0.0 for g in groups):
        return {"estimable": False, "reason": "zero_variance_all_groups", "low_n_groups": [], "groups": group_desc}

    # Homoscedasticity check (Brown-Forsythe Levene)
    if sp_stats is not None:
        l_stat, l_p = sp_stats.levene(*groups, center="median")
        levene = {"stat": round(float(l_stat), 4), "p": float(l_p), "p_fmt": _fmt_p(float(l_p)), "homoscedastic": float(l_p) >= alpha}
    else:
        devs = [[abs(x - _median(g)) for x in g] for g in groups]
        H_lev, _, p_lev, _ = _kruskal_wallis(devs)
        levene = {"stat": round(H_lev, 4), "p": p_lev, "p_fmt": _fmt_p(p_lev), "homoscedastic": p_lev >= alpha}

    homoscedastic = bool(levene["homoscedastic"])
    tests: dict[str, Any] = {}
    if len(groups) == 2:
        t_stat, df_w, p_w = _welch_t_pair(groups[0], groups[1])
        hg = _hedges_g(groups[0], groups[1])
        cd = _cliffs_delta(groups[0], groups[1])
        if sp_stats is not None:
            u_stat, u_p = sp_stats.mannwhitneyu(groups[0], groups[1], alternative="two-sided")
            u_stat, u_p = float(u_stat), float(u_p)
        else:
            rks = _ranks(groups[0] + groups[1])
            n1, n2 = len(groups[0]), len(groups[1])
            u_stat = sum(rks[:n1]) - n1 * (n1 + 1) / 2.0
            mu = n1 * n2 / 2.0
            sd_u = math.sqrt(max(n1 * n2 * (n1 + n2 + 1) / 12.0, 1e-12))
            u_p = 2.0 * _norm_sf(abs(u_stat - mu) / sd_u)
        tests["welch_t"] = {"stat": round(t_stat, 4), "df": round(df_w, 2), "p": p_w, "p_fmt": _fmt_p(p_w), "hedges_g": round(hg, 4)}
        tests["mann_whitney_u"] = {"stat": round(u_stat, 4), "p": u_p, "p_fmt": _fmt_p(u_p), "cliffs_delta": round(cd, 4)}
        primary_test = "welch_t" if all_normal else "mann_whitney_u"
        primary_p = tests[primary_test]["p"]
    else:
        pooled = [v for g in groups for v in g]
        N = len(pooled)
        k = len(groups)
        grand = _mean(pooled)
        ss_b = sum(len(g) * (_mean(g) - grand) ** 2 for g in groups)
        ss_w = sum((x - _mean(g)) ** 2 for g in groups for x in g)
        df1, df2 = k - 1, N - k
        ms_b = ss_b / max(df1, 1)
        ms_w = ss_w / max(df2, 1)
        F_one = ms_b / max(ms_w, 1e-12)
        p_one = float(sp_stats.f_oneway(*groups).pvalue) if sp_stats is not None else _chi2_sf_approx(F_one * df1, df1)
        eta2 = ss_b / max(ss_b + ss_w, 1e-12)
        omega2 = max(0.0, (ss_b - df1 * ms_w) / max(ss_b + ss_w + ms_w, 1e-12))
        tests["one_way_anova"] = {"stat": round(F_one, 4), "df1": df1, "df2": df2, "p": p_one, "p_fmt": _fmt_p(p_one), "eta_sq": round(eta2, 4), "omega_sq": round(omega2, 4)}

        # Welch ANOVA omega^2 estimator
        ws = [len(g) / max(_std(g, 1) ** 2, 1e-12) for g in groups]
        W = sum(ws)
        xw = sum(wi * _mean(g) for wi, g in zip(ws, groups)) / W
        num_w = sum(wi * (_mean(g) - xw) ** 2 for wi, g in zip(ws, groups)) / max(k - 1, 1)
        lam = sum(((1.0 - wi / W) ** 2) / max(len(g) - 1, 1) for wi, g in zip(ws, groups))
        denom_w = 1.0 + (2.0 * (k - 2) / max(k * k - 1, 1)) * lam
        F_w = num_w / max(denom_w, 1e-12)
        df2_w = (k * k - 1) / max(3.0 * lam, 1e-12)
        p_w = float(sp_stats.f.sf(F_w, df1, df2_w)) if sp_stats is not None else _chi2_sf_approx(F_w * df1, df1)
        est_omega_w = max(0.0, ((F_w - 1.0) * df1) / max((F_w - 1.0) * df1 + N, 1e-12))
        tests["welch_anova"] = {"stat": round(F_w, 4), "df1": df1, "df2": round(df2_w, 2), "p": p_w, "p_fmt": _fmt_p(p_w), "est_omega_sq_welch": round(est_omega_w, 4)}

        H_kw, df_kw, p_kw, eps2 = _kruskal_wallis(groups)
        tests["kruskal_wallis"] = {"stat": round(H_kw, 4), "df": df_kw, "p": p_kw, "p_fmt": _fmt_p(p_kw), "epsilon_sq": round(eps2, 4)}
        primary_test = "one_way_anova" if (all_normal and homoscedastic) else ("welch_anova" if all_normal else "kruskal_wallis")
        primary_p = tests[primary_test]["p"]

    # Pairwise post-hoc with Holm & BH-FDR (Welch-t + Hedges' g 95% CI + Mann-Whitney U)
    pairs_raw: list[dict[str, Any]] = []
    pvals: list[float] = []
    mwu_pvals: list[float] = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            gi, gj = groups[i], groups[j]
            n1, n2 = len(gi), len(gj)
            t_p, df_p, p_p = _welch_t_pair(gi, gj)
            hg = _hedges_g(gi, gj)
            se_g = math.sqrt((n1 + n2) / max(n1 * n2, 1) + (hg * hg) / max(2.0 * (n1 + n2), 1.0))
            tc_g = _t_crit_975(max(n1 + n2 - 2, 1))
            if sp_stats is not None:
                u_s, u_p = sp_stats.mannwhitneyu(gi, gj, alternative="two-sided")
                u_s, u_p = float(u_s), float(u_p)
            else:
                rks = _ranks(gi + gj)
                u_s = sum(rks[:n1]) - n1 * (n1 + 1) / 2.0
                mu_u = n1 * n2 / 2.0
                sd_u = math.sqrt(max(n1 * n2 * (n1 + n2 + 1) / 12.0, 1e-12))
                u_p = 2.0 * _norm_sf(abs(u_s - mu_u) / sd_u)
            pvals.append(p_p)
            mwu_pvals.append(u_p)
            pairs_raw.append(
                {
                    "pair": f"{names[i]} vs {names[j]}",
                    "stat": round(t_p, 4),
                    "df": round(df_p, 2),
                    "p_raw": p_p,
                    "p_fmt": _fmt_p(p_p),
                    "hedges_g": round(hg, 4),
                    "hedges_g_ci95": [round(hg - tc_g * se_g, 4), round(hg + tc_g * se_g, 4)],
                    "cliffs_delta": round(_cliffs_delta(gi, gj), 4),
                    "mwu_u": round(u_s, 2),
                    "mwu_p_fmt": _fmt_p(u_p),
                }
            )
    holm = _holm_adjust(pvals)
    bh = _bh_adjust(pvals)
    mwu_holm = _holm_adjust(mwu_pvals)
    mwu_bh = _bh_adjust(mwu_pvals)
    for rec, ph, pb, mh, mb in zip(pairs_raw, holm, bh, mwu_holm, mwu_bh):
        rec["p_holm_fmt"] = _fmt_p(ph)
        rec["p_bh_fdr_fmt"] = _fmt_p(pb)
        rec["mwu_p_holm_fmt"] = _fmt_p(mh)
        rec["mwu_p_bh_fdr_fmt"] = _fmt_p(mb)

    return {
        "estimable": True,
        "group_column": group_col,
        "value_column": value_col,
        "groups": group_desc,
        "assumptions": {"normality": normality, "all_normal": all_normal, "levene": levene, "homoscedastic": homoscedastic},
        "primary_test": primary_test,
        "primary_posthoc_test": "mann_whitney_u" if primary_test == "kruskal_wallis" else "welch_t",
        "primary_p": primary_p,
        "primary_p_fmt": _fmt_p(primary_p),
        "tests": tests,
        "posthoc_pairs": pairs_raw,
    }


def _corr_p_from_r(r: float, n: int) -> float:
    if n < 3:
        return 1.0
    if abs(r) >= 0.999999:
        return 0.0
    t_val = abs(r) * math.sqrt((n - 2) / max(1.0 - r * r, 1e-12))
    if sp_stats is not None:
        try:
            return float(2.0 * sp_stats.t.sf(t_val, n - 2))
        except Exception:
            pass
    return 2.0 * _norm_sf(t_val)


def compute_correlations(qc: QcOutcome, num_cols: list[str]) -> list[dict[str, Any]]:
    rows_out: list[dict[str, Any]] = []
    p_raw_list: list[float] = []
    rho_p_list: list[float] = []
    for i in range(len(num_cols)):
        c1 = num_cols[i]
        v1 = qc.numeric_matrix.get(c1, [])
        for j in range(i + 1, len(num_cols)):
            c2 = num_cols[j]
            v2 = qc.numeric_matrix.get(c2, [])
            xs, ys = [], []
            for a, b in zip(v1, v2):
                if a is not None and b is not None:
                    xs.append(a)
                    ys.append(b)
            if len(xs) < 4:
                continue
            r = _pearson(xs, ys)
            rho = _spearman(xs, ys)
            if sp_stats is not None:
                try:
                    pr = float(sp_stats.pearsonr(xs, ys).pvalue)
                except Exception:
                    pr = _corr_p_from_r(r, len(xs))
                try:
                    ps = float(sp_stats.spearmanr(xs, ys).pvalue)
                except Exception:
                    ps = _corr_p_from_r(rho, len(xs))
            else:
                pr = _corr_p_from_r(r, len(xs))
                ps = _corr_p_from_r(rho, len(xs))
            if not math.isfinite(pr):
                pr = 1.0
            if not math.isfinite(ps):
                ps = 1.0
            if abs(r) < 0.9999:
                z = 0.5 * math.log((1.0 + r) / (1.0 - r))
                se = 1.0 / math.sqrt(max(len(xs) - 3, 1))
                ci_lo = math.tanh(z - 1.96 * se)
                ci_hi = math.tanh(z + 1.96 * se)
            else:
                ci_lo, ci_hi = r, r
            p_raw_list.append(pr)
            rho_p_list.append(ps)
            rows_out.append(
                {
                    "col_a": c1,
                    "col_b": c2,
                    "n": len(xs),
                    "pearson_r": round(r, 4),
                    "pearson_p_fmt": _fmt_p(pr),
                    "r_ci95": [round(ci_lo, 4), round(ci_hi, 4)],
                    "spearman_rho": round(rho, 4),
                    "spearman_p_fmt": _fmt_p(ps),
                }
            )
    if rows_out:
        p_holm = _holm_adjust(p_raw_list)
        p_bh = _bh_adjust(p_raw_list)
        s_holm = _holm_adjust(rho_p_list)
        s_bh = _bh_adjust(rho_p_list)
        for rec, ph, pb, sh, sb in zip(rows_out, p_holm, p_bh, s_holm, s_bh):
            rec["pearson_p_holm_fmt"] = _fmt_p(ph)
            rec["pearson_p_bh_fdr_fmt"] = _fmt_p(pb)
            rec["spearman_p_holm_fmt"] = _fmt_p(sh)
            rec["spearman_p_bh_fdr_fmt"] = _fmt_p(sb)
    rows_out.sort(key=lambda d: abs(d["pearson_r"]), reverse=True)
    return rows_out


def fit_ols(qc: QcOutcome, target: str | None, features: list[str]) -> dict[str, Any]:
    if not target or not features or target not in qc.numeric_matrix:
        return {"estimable": False, "reason": "insufficient_target_or_features"}
    feats = [f for f in features if f in qc.numeric_matrix]
    X_rows: list[list[float]] = []
    y_vals: list[float] = []
    for idx in range(len(qc.numeric_matrix[target])):
        yv = qc.numeric_matrix[target][idx]
        if yv is None:
            continue
        xrow = [qc.numeric_matrix[f][idx] for f in feats]
        if any(v is None for v in xrow):
            continue
        X_rows.append([1.0] + [float(v) for v in xrow if v is not None])
        y_vals.append(yv)
    n = len(y_vals)
    p = len(feats)
    if n <= p + 2:
        return {"estimable": False, "reason": f"insufficient_complete_cases({n}<={p + 2})"}

    # XtX and Xty
    dim = p + 1
    XtX = [[sum(X_rows[i][a] * X_rows[i][b] for i in range(n)) for b in range(dim)] for a in range(dim)]
    for d in range(dim):
        XtX[d][d] += 1e-9
    Xty = [sum(X_rows[i][a] * y_vals[i] for i in range(n)) for a in range(dim)]
    inv = _invert_matrix(XtX)
    beta = _solve_linear(XtX, Xty)
    if inv is None or beta is None:
        return {"estimable": False, "reason": "singular_design_matrix"}

    preds = [sum(X_rows[i][j] * beta[j] for j in range(dim)) for i in range(n)]
    resids = [y_vals[i] - preds[i] for i in range(n)]
    y_bar = _mean(y_vals)
    ss_res = sum(e * e for e in resids)
    ss_tot = sum((y - y_bar) ** 2 for y in y_vals)
    r2 = 1.0 - ss_res / max(ss_tot, 1e-12)
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1) / max(n - p - 1, 1)
    rmse = math.sqrt(ss_res / n)
    mae = sum(abs(e) for e in resids) / n
    f_stat = ((ss_tot - ss_res) / max(p, 1)) / max(ss_res / max(n - p - 1, 1), 1e-12)
    f_p = float(sp_stats.f.sf(f_stat, p, n - p - 1)) if sp_stats is not None else _chi2_sf_approx(f_stat * p, p)

    # Leverage h_i, HC3 SE, Cook's D
    h_vals = []
    for i in range(n):
        xi = X_rows[i]
        hi = sum(xi[a] * inv[a][b] * xi[b] for a in range(dim) for b in range(dim))
        h_vals.append(min(0.9999, max(0.0, hi)))
    mse = ss_res / max(n - dim, 1)
    cooks_gt = sum(
        1 for i in range(n) if ((resids[i] ** 2) / max(dim * mse, 1e-12)) * (h_vals[i] / max((1.0 - h_vals[i]) ** 2, 1e-12)) > 4.0 / n
    )
    hc3_diag = [0.0] * dim
    for a in range(dim):
        total = 0.0
        for i in range(n):
            v = sum(inv[a][b] * X_rows[i][b] for b in range(dim))
            total += (v * resids[i] / max(1.0 - h_vals[i], 1e-4)) ** 2
        hc3_diag[a] = math.sqrt(max(0.0, total))

    # VIF via feature correlation matrix inverse
    vifs: dict[str, float] = {}
    if p >= 2:
        corr_m = [[_pearson([r[a + 1] for r in X_rows], [r[b + 1] for r in X_rows]) for b in range(p)] for a in range(p)]
        for d in range(p):
            corr_m[d][d] += 1e-8
        cinv = _invert_matrix(corr_m)
        if cinv is not None:
            for j, f in enumerate(feats):
                vifs[f] = round(max(1.0, cinv[j][j]), 3)
    max_vif = max(vifs.values()) if vifs else 1.0

    # Breusch-Pagan LM test (aux regression of e^2 on X)
    e2 = [e * e for e in resids]
    e2_bar = _mean(e2)
    e2_tot = sum((v - e2_bar) ** 2 for v in e2)
    bp_stat = 0.0
    if e2_tot > 0:
        Xte2 = [sum(X_rows[i][a] * e2[i] for i in range(n)) for a in range(dim)]
        b_aux = _solve_linear(XtX, Xte2)
        if b_aux is not None:
            p_aux = [sum(X_rows[i][j] * b_aux[j] for j in range(dim)) for i in range(n)]
            r2_aux = max(0.0, 1.0 - sum((e2[i] - p_aux[i]) ** 2 for i in range(n)) / e2_tot)
            bp_stat = n * r2_aux
    bp_p = _chi2_sf_approx(bp_stat, p)

    # Residual Shapiro-Wilk normality check
    resid_shapiro_stat = None
    resid_shapiro_p = None
    if sp_stats is not None and 3 <= len(resids) <= 5000 and _std(resids, 1) > 0:
        try:
            rs_s, rs_p = sp_stats.shapiro(resids)
            resid_shapiro_stat = round(float(rs_s), 4)
            resid_shapiro_p = float(rs_p)
        except Exception:
            pass

    df_resid = max(n - p - 1, 1)
    tc_ols = _t_crit_975(df_resid)
    coefs = []
    for idx, name in enumerate(["intercept"] + feats):
        se_hc3 = hc3_diag[idx]
        t_val = beta[idx] / max(se_hc3, 1e-12)
        if sp_stats is not None:
            try:
                p_term = float(2.0 * sp_stats.t.sf(abs(t_val), df_resid))
            except Exception:
                p_term = 2.0 * _norm_sf(abs(t_val))
        else:
            p_term = 2.0 * _norm_sf(abs(t_val))
        coefs.append(
            {
                "term": name,
                "coef": round(beta[idx], 5),
                "hc3_se": round(se_hc3, 5),
                "t_hc3": round(t_val, 3),
                "p_fmt": _fmt_p(p_term),
                "ci95_low": round(beta[idx] - tc_ols * se_hc3, 5),
                "ci95_high": round(beta[idx] + tc_ols * se_hc3, 5),
                "vif": vifs.get(name),
            }
        )

    return {
        "estimable": True,
        "target": target,
        "features": feats,
        "n_complete": n,
        "df_resid": df_resid,
        "r2": round(r2, 4),
        "adj_r2": round(adj_r2, 4),
        "rmse": round(rmse, 4),
        "mae": round(mae, 4),
        "f_stat": round(f_stat, 3),
        "f_p_fmt": _fmt_p(f_p),
        "max_vif": round(max_vif, 3),
        "collinearity_flag": max_vif >= 10.0,
        "breusch_pagan_lm": round(bp_stat, 3),
        "breusch_pagan_p_fmt": _fmt_p(bp_p),
        "residual_shapiro_stat": resid_shapiro_stat,
        "residual_shapiro_p_fmt": _fmt_p(resid_shapiro_p) if resid_shapiro_p is not None else "unavailable",
        "cooks_d_gt_4_over_n": cooks_gt,
        "coefficients": coefs,
    }


def _standardize_fold(train_X: list[list[float]], test_X: list[list[float]]) -> tuple[list[list[float]], list[list[float]]]:
    d = len(train_X[0])
    means = [_mean([r[j] for r in train_X]) for j in range(d)]
    sds = [_std([r[j] for r in train_X], 0) or 1.0 for j in range(d)]
    tr = [[(r[j] - means[j]) / sds[j] for j in range(d)] for r in train_X]
    te = [[(r[j] - means[j]) / sds[j] for j in range(d)] for r in test_X]
    return tr, te


def _kfold_indices(n: int, k: int, seed: int = RNG_SEED) -> list[list[int]]:
    rng = random.Random(seed)
    idxs = list(range(n))
    rng.shuffle(idxs)
    folds = [[] for _ in range(k)]
    for pos, idx in enumerate(idxs):
        folds[pos % k].append(idx)
    return folds


def _stratified_folds(labels: list[str], k: int, seed: int = RNG_SEED) -> list[list[int]]:
    rng = random.Random(seed)
    by_cls: dict[str, list[int]] = defaultdict(list)
    for i, lb in enumerate(labels):
        by_cls[lb].append(i)
    folds: list[list[int]] = [[] for _ in range(k)]
    cursor = 0
    for lb in sorted(by_cls.keys()):
        idxs = by_cls[lb][:]
        rng.shuffle(idxs)
        for idx in idxs:
            folds[cursor % k].append(idx)
            cursor += 1
    return folds


def run_regression_cv(qc: QcOutcome, target: str | None, features: list[str], k: int = 5) -> dict[str, Any]:
    if not target or not features or target not in qc.numeric_matrix:
        return {"estimable": False, "reason": "missing_target_or_features"}
    feats = [f for f in features if f in qc.numeric_matrix]
    X_all, y_all = [], []
    for i in range(len(qc.numeric_matrix[target])):
        yv = qc.numeric_matrix[target][i]
        if yv is None:
            continue
        xr = [qc.numeric_matrix[f][i] for f in feats]
        if any(v is None for v in xr):
            continue
        X_all.append([float(v) for v in xr if v is not None])
        y_all.append(yv)
    n = len(y_all)
    if n < 10:
        return {"estimable": False, "reason": f"too_few_rows_for_cv({n}<10)"}
    k_eff = min(k, max(2, n // 3))
    folds = _kfold_indices(n, k_eff)

    model_scores: dict[str, dict[str, list[float]]] = {"ols": {"r2": [], "rmse": []}}
    if HAS_SKLEARN and np is not None:
        model_scores["ridge"] = {"r2": [], "rmse": []}
        model_scores["random_forest"] = {"r2": [], "rmse": []}

    for fi in range(k_eff):
        te_idx = set(folds[fi])
        tr_X = [X_all[i] for i in range(n) if i not in te_idx]
        tr_y = [y_all[i] for i in range(n) if i not in te_idx]
        te_X = [X_all[i] for i in folds[fi]]
        te_y = [y_all[i] for i in folds[fi]]
        tr_s, te_s = _standardize_fold(tr_X, te_X)

        # Pure-stdlib ridge-stabilized OLS
        dim = len(feats) + 1
        Xa = [[1.0] + r for r in tr_s]
        XtX = [[sum(Xa[i][a] * Xa[i][b] for i in range(len(Xa))) for b in range(dim)] for a in range(dim)]
        for d in range(dim):
            XtX[d][d] += 1e-4
        Xty = [sum(Xa[i][a] * tr_y[i] for i in range(len(Xa))) for a in range(dim)]
        beta = _solve_linear(XtX, Xty) or [0.0] * dim
        preds = [beta[0] + sum(r[j] * beta[j + 1] for j in range(len(feats))) for r in te_s]
        ybar = _mean(te_y)
        ss_r = sum((a - b) ** 2 for a, b in zip(te_y, preds))
        ss_t = sum((a - ybar) ** 2 for a in te_y)
        model_scores["ols"]["rmse"].append(math.sqrt(ss_r / len(te_y)))
        model_scores["ols"]["r2"].append(1.0 - ss_r / max(ss_t, 1e-12) if ss_t > 0 else 0.0)

        if HAS_SKLEARN and np is not None:
            tr_arr, te_arr = np.asarray(tr_s), np.asarray(te_s)
            ty_arr, ey_arr = np.asarray(tr_y), np.asarray(te_y)
            for mname, est in (
                ("ridge", Ridge(alpha=1.0)),
                ("random_forest", RandomForestRegressor(n_estimators=40, max_depth=8, random_state=RNG_SEED)),
            ):
                est.fit(tr_arr, ty_arr)
                pr = est.predict(te_arr)
                sr = float(np.sum((ey_arr - pr) ** 2))
                st = float(np.sum((ey_arr - np.mean(ey_arr)) ** 2))
                model_scores[mname]["rmse"].append(math.sqrt(sr / len(te_y)))
                model_scores[mname]["r2"].append(1.0 - sr / max(st, 1e-12) if st > 0 else 0.0)

    models_out = []
    for mname, sc in model_scores.items():
        r2m, r2s = _mean(sc["r2"]), _std(sc["r2"], 1)
        rm, rs = _mean(sc["rmse"]), _std(sc["rmse"], 1)
        models_out.append(
            {
                "model": mname,
                "cv_r2": {"mean": round(r2m, 4), "sd": round(r2s, 4)},
                "cv_rmse": {"mean": round(rm, 4), "sd": round(rs, 4)},
                "fold_r2": [round(x, 4) for x in sc["r2"]],
                "fold_rmse": [round(x, 4) for x in sc["rmse"]],
            }
        )
    best = max(models_out, key=lambda d: d["cv_r2"]["mean"])["model"]
    # Deduplicated regression CV leakage control
    seen_rx: set[tuple[float, ...]] = set()
    uniq_ri = []
    for i, xr in enumerate(X_all):
        sig = tuple(round(v, 8) for v in xr)
        if sig not in seen_rx:
            seen_rx.add(sig)
            uniq_ri.append(i)
    reg_dedup_ctrl: dict[str, Any] = {"estimable": False, "reason": "no_duplicates_present"}
    if len(uniq_ri) < n and len(uniq_ri) >= 6:
        ux = [X_all[i] for i in uniq_ri]
        uy = [y_all[i] for i in uniq_ri]
        uk = min(k, max(2, len(uy) // 3))
        ufolds = _kfold_indices(len(uy), uk)
        u_r2, u_rmse = [], []
        for fi in range(uk):
            te_set = set(ufolds[fi])
            tr_X = [ux[i] for i in range(len(uy)) if i not in te_set]
            tr_y = [uy[i] for i in range(len(uy)) if i not in te_set]
            te_X = [ux[i] for i in ufolds[fi]]
            te_y = [uy[i] for i in ufolds[fi]]
            tr_s, te_s = _standardize_fold(tr_X, te_X)
            dim = len(feats) + 1
            Xa = [[1.0] + r for r in tr_s]
            XtX = [[sum(Xa[i][a] * Xa[i][b] for i in range(len(Xa))) for b in range(dim)] for a in range(dim)]
            for d in range(dim):
                XtX[d][d] += 1e-4
            Xty = [sum(Xa[i][a] * tr_y[i] for i in range(len(Xa))) for a in range(dim)]
            beta = _solve_linear(XtX, Xty) or [0.0] * dim
            preds = [beta[0] + sum(r[j] * beta[j + 1] for j in range(len(feats))) for r in te_s]
            yb = _mean(te_y)
            sr = sum((a - b) ** 2 for a, b in zip(te_y, preds))
            st = sum((a - yb) ** 2 for a in te_y)
            u_rmse.append(math.sqrt(sr / len(te_y)))
            u_r2.append(1.0 - sr / max(st, 1e-12) if st > 0 else 0.0)
        base_r2 = next((m["cv_r2"]["mean"] for m in models_out if m["model"] == "ols"), 0.0)
        dr2 = round(_mean(u_r2), 4)
        reg_dedup_ctrl = {
            "estimable": True,
            "folds": uk,
            "n_unique": len(uy),
            "model": "ols",
            "dedup_cv_r2": dr2,
            "dedup_cv_rmse": round(_mean(u_rmse), 4),
            "leakage_gap_r2": round(base_r2 - dr2, 4),
        }
    return {
        "estimable": True,
        "folds": k_eff,
        "n_rows": n,
        "unique_feature_rows": len(uniq_ri),
        "duplicate_feature_rows": n - len(uniq_ri),
        "features": feats,
        "fold_local_scaling": True,
        "best_model": best,
        "models": models_out,
        "dedup_leakage_control": reg_dedup_ctrl,
    }


def _macro_f1(y_true: list[str], y_pred: list[str], classes: list[str]) -> float:
    f1s = []
    for c in classes:
        tp = sum(1 for a, b in zip(y_true, y_pred) if a == c and b == c)
        fp = sum(1 for a, b in zip(y_true, y_pred) if a != c and b == c)
        fn = sum(1 for a, b in zip(y_true, y_pred) if a == c and b != c)
        prec = tp / max(tp + fp, 1)
        rec = tp / max(tp + fn, 1)
        f1s.append((2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0)
    return _mean(f1s)


def run_classification_cv(
    rows: list[dict[str, Any]],
    qc: QcOutcome,
    group_col: str | None,
    clf_features: list[str],
    k: int = 5,
    excluded_leak_cols: list[str] | None = None,
) -> dict[str, Any]:
    if not group_col or not clf_features:
        return {"estimable": False, "reason": "missing_group_or_features"}
    feats = [f for f in clf_features if f in qc.numeric_matrix]
    X_all, y_all = [], []
    for i, r in enumerate(rows):
        lb = str(r.get(group_col, "")).strip()
        if not lb:
            continue
        xr = [qc.numeric_matrix[f][i] for f in feats]
        if any(v is None for v in xr):
            continue
        X_all.append([float(v) for v in xr if v is not None])
        y_all.append(lb)
    cls_counts = Counter(y_all)
    if len(cls_counts) < 2 or min(cls_counts.values()) < 3:
        return {"estimable": False, "reason": "insufficient_class_support"}
    k_eff = min(k, min(cls_counts.values()))
    classes = sorted(cls_counts.keys())
    folds = _stratified_folds(y_all, k_eff)

    model_scores: dict[str, dict[str, list[float]]] = {"nearest_centroid": {"acc": [], "f1": []}}
    model_oof: dict[str, tuple[list[str], list[str]]] = {"nearest_centroid": ([], [])}
    if HAS_SKLEARN and np is not None:
        model_scores["logistic_regression"] = {"acc": [], "f1": []}
        model_scores["random_forest"] = {"acc": [], "f1": []}
        model_oof["logistic_regression"] = ([], [])
        model_oof["random_forest"] = ([], [])

    for fi in range(k_eff):
        te_idx = set(folds[fi])
        tr_X = [X_all[i] for i in range(len(y_all)) if i not in te_idx]
        tr_y = [y_all[i] for i in range(len(y_all)) if i not in te_idx]
        te_X = [X_all[i] for i in folds[fi]]
        te_y = [y_all[i] for i in folds[fi]]
        tr_s, te_s = _standardize_fold(tr_X, te_X)

        # Nearest-centroid baseline (pure stdlib)
        centroids = {}
        for c in classes:
            crows = [tr_s[i] for i in range(len(tr_y)) if tr_y[i] == c]
            if crows:
                centroids[c] = [_mean([r[j] for r in crows]) for j in range(len(feats))]
        preds = [
            min(centroids.keys(), key=lambda c: sum((r[j] - centroids[c][j]) ** 2 for j in range(len(feats))))
            for r in te_s
        ]
        acc = sum(1 for a, b in zip(te_y, preds) if a == b) / len(te_y)
        model_scores["nearest_centroid"]["acc"].append(acc)
        model_scores["nearest_centroid"]["f1"].append(_macro_f1(te_y, preds, classes))
        model_oof["nearest_centroid"][0].extend(te_y)
        model_oof["nearest_centroid"][1].extend(preds)

        if HAS_SKLEARN and np is not None:
            tr_arr, te_arr = np.asarray(tr_s), np.asarray(te_s)
            for mname, est in (
                ("logistic_regression", LogisticRegression(max_iter=500, random_state=RNG_SEED)),
                ("random_forest", RandomForestClassifier(n_estimators=40, max_depth=8, random_state=RNG_SEED)),
            ):
                est.fit(tr_arr, tr_y)
                pr = [str(p) for p in est.predict(te_arr)]
                model_scores[mname]["acc"].append(sum(1 for a, b in zip(te_y, pr) if a == b) / len(te_y))
                model_scores[mname]["f1"].append(_macro_f1(te_y, pr, classes))
                model_oof[mname][0].extend(te_y)
                model_oof[mname][1].extend(pr)

    models_out = []
    for mname, sc in model_scores.items():
        models_out.append(
            {
                "model": mname,
                "cv_accuracy": {"mean": round(_mean(sc["acc"]), 4), "sd": round(_std(sc["acc"], 1), 4)},
                "cv_macro_f1": {"mean": round(_mean(sc["f1"]), 4), "sd": round(_std(sc["f1"], 1), 4)},
                "fold_accuracy": [round(x, 4) for x in sc["acc"]],
                "fold_macro_f1": [round(x, 4) for x in sc["f1"]],
            }
        )
    best = max(models_out, key=lambda d: d["cv_macro_f1"]["mean"])["model"]
    lbl_idx = {c: i for i, c in enumerate(classes)}
    cm = [[0 for _ in classes] for _ in classes]
    for yt, yp in zip(*model_oof[best]):
        if yt in lbl_idx and yp in lbl_idx:
            cm[lbl_idx[yt]][lbl_idx[yp]] += 1

    # Deduplicated grouped-CV leakage control (quantifies inflation from duplicate feature rows)
    seen_x: set[tuple[float, ...]] = set()
    uniq_idx = []
    for i, xr in enumerate(X_all):
        sig = tuple(round(v, 8) for v in xr)
        if sig not in seen_x:
            seen_x.add(sig)
            uniq_idx.append(i)

    dedup_ctrl: dict[str, Any] = {"estimable": False, "reason": "no_duplicates_present"}
    if len(uniq_idx) < len(y_all):
        ux = [X_all[i] for i in uniq_idx]
        uy = [y_all[i] for i in uniq_idx]
        ucls = Counter(uy)
        if len(ucls) >= 2 and min(ucls.values()) >= 2:
            uk = min(k, min(ucls.values()))
            ufolds = _stratified_folds(uy, uk)
            u_acc, u_f1 = [], []
            for fi in range(uk):
                te_s_idx = set(ufolds[fi])
                tr_X = [ux[i] for i in range(len(uy)) if i not in te_s_idx]
                tr_y = [uy[i] for i in range(len(uy)) if i not in te_s_idx]
                te_X = [ux[i] for i in ufolds[fi]]
                te_y = [uy[i] for i in ufolds[fi]]
                tr_s, te_s = _standardize_fold(tr_X, te_X)
                cents = {c: [_mean([r[j] for r in tr_s if True]) for j in range(len(feats))] for c in classes}
                for c in classes:
                    crows = [tr_s[i] for i in range(len(tr_y)) if tr_y[i] == c]
                    if crows:
                        cents[c] = [_mean([r[j] for r in crows]) for j in range(len(feats))]
                pr = [min(cents.keys(), key=lambda c: sum((r[j] - cents[c][j]) ** 2 for j in range(len(feats)))) for r in te_s]
                u_acc.append(sum(1 for a, b in zip(te_y, pr) if a == b) / len(te_y))
                u_f1.append(_macro_f1(te_y, pr, classes))
            base_f1 = next((m["cv_macro_f1"]["mean"] for m in models_out if m["model"] == "nearest_centroid"), 0.0)
            dm_f1 = round(_mean(u_f1), 4)
            dedup_ctrl = {
                "estimable": True,
                "folds": uk,
                "n_unique": len(uy),
                "model": "nearest_centroid",
                "dedup_cv_accuracy": round(_mean(u_acc), 4),
                "dedup_cv_macro_f1": dm_f1,
                "leakage_gap_f1": round(base_f1 - dm_f1, 4),
            }

    return {
        "estimable": True,
        "folds": k_eff,
        "n_rows": len(y_all),
        "unique_feature_rows": len(uniq_idx),
        "duplicate_feature_rows": len(y_all) - len(uniq_idx),
        "features": feats,
        "excluded_leak_columns": list(excluded_leak_cols or []),
        "fold_local_scaling": True,
        "best_model": best,
        "labels": list(classes),
        "confusion_matrix": cm,
        "models": models_out,
        "dedup_leakage_control": dedup_ctrl,
    }


def run_sensitivity_ablation(
    rows: list[dict[str, Any]],
    qc: QcOutcome,
    group_col: str | None,
    value_col: str | None,
) -> dict[str, Any]:
    if not value_col or value_col not in qc.numeric_matrix:
        return {"estimable": False, "reason": "missing_value_column"}
    raw_vals = [v for v in qc.numeric_matrix[value_col] if v is not None]
    dup_set = set(qc.dup_row_indices)
    dedup_vals = [v for idx, v in enumerate(qc.numeric_matrix[value_col]) if v is not None and (idx + 1) not in dup_set]
    out_set = set(qc.iqr_outlier_rows.get(value_col, []))
    trimmed_vals = [v for idx, v in enumerate(qc.numeric_matrix[value_col]) if v is not None and (idx + 1) not in out_set]

    def _pack(xs: list[float]) -> dict[str, Any]:
        if not xs:
            return {"n": 0, "mean": None, "sd": None, "median": None}
        return {"n": len(xs), "mean": round(_mean(xs), 4), "sd": round(_std(xs, 1), 4), "median": round(_median(xs), 4)}

    variants = {
        "raw_complete": _pack(raw_vals),
        "deduplicated": _pack(dedup_vals),
        "outlier_trimmed_iqr": _pack(trimmed_vals),
    }
    base_m = variants["raw_complete"]["mean"]
    deltas = {
        k: round(abs((v["mean"] or 0.0) - (base_m or 0.0)), 4) if (base_m is not None and v["mean"] is not None) else None
        for k, v in variants.items()
    }
    raw_sd = variants["raw_complete"]["sd"] or 0.0
    max_delta = max((d for d in deltas.values() if d is not None), default=0.0)
    # Stable when mean shifts remain modest relative to dispersion (<= 0.5 SD or <= 5% of raw mean)
    tol = max(0.5 * raw_sd, 0.05 * abs(base_m or 1.0))
    conclusion_stable = max_delta <= tol
    return {
        "estimable": True,
        "value_column": value_col,
        "variants": variants,
        "abs_mean_delta_vs_raw": deltas,
        "stability_tolerance": round(tol, 4),
        "conclusion_stable": conclusion_stable,
    }
