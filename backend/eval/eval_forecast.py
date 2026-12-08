"""Backtest the Analytics agent's forecast: hide the last N months, predict them, report the error.

  python eval/eval_forecast.py --csv data/ledger.csv
  python eval/eval_forecast.py --superstore Sample-Superstore.csv --date-col "Order Date" --value-col Sales
"""
import argparse, os, sys
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import csv
import analytics  # noqa: E402


def series_from_ledger(path):
    """Returns {"net": [...], "revenue": [...], "expenses": [...]} - one value per month."""
    out = {"net": defaultdict(float), "revenue": defaultdict(float), "expenses": defaultdict(float)}
    for r in csv.DictReader(open(path)):
        k, amt = r["entry_date"][:7], float(r["amount"])
        if r["entry_type"] == "revenue":
            out["revenue"][k] += amt; out["net"][k] += amt
        else:
            out["expenses"][k] += amt; out["net"][k] -= amt
    return {n: [d[k] for k in sorted(d)] for n, d in out.items()}


def monthly_from_proxy(path, date_col, value_col):
    m = defaultdict(float)
    for r in csv.DictReader(open(path, encoding="latin-1")):
        raw = r[date_col].strip()
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try: d = datetime.strptime(raw, fmt); break
            except ValueError: d = None
        if d: m[d.strftime("%Y-%m")] += float(r[value_col])
    return [m[k] for k in sorted(m)]


def wape(actual, pred):
    """Weighted absolute % error = sum|error| / sum|actual|. Stable even when net profit is small."""
    den = sum(abs(a) for a in actual)
    return 100 * sum(abs(a - p) for a, p in zip(actual, pred)) / den if den else float("nan")


def backtest(series, horizon=3, folds=6):
    """Rolling origin: for each fold, forecast the next `horizon` months from the history before it."""
    out, naive_out = [], []
    for k in range(folds):
        cut = len(series) - horizon - (folds - 1 - k)
        if cut < 3: continue
        hist, actual = series[:cut], series[cut:cut + horizon]
        pred = analytics.forecast(hist, horizon)["values"]
        out.append(wape(actual, pred))
        naive_out.append(wape(actual, [hist[-1]] * horizon))   # "same as last month" baseline
    return out, naive_out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv"); ap.add_argument("--superstore")
    ap.add_argument("--date-col", default="Order Date"); ap.add_argument("--value-col", default="Sales")
    ap.add_argument("--horizon", type=int, default=3)
    a = ap.parse_args()
    all_series = series_from_ledger(a.csv) if a.csv else {"sales": monthly_from_proxy(a.superstore, a.date_col, a.value_col)}
    print(f"horizon: {a.horizon} months, rolling-origin backtest (WAPE = lower is better)")
    for name, series in all_series.items():
        ours, naive = backtest(series, a.horizon)
        print(f"{name:9s} months={len(series):3d} folds={len(ours)}  FinAgent WAPE {sum(ours)/len(ours):5.1f}%   "
              f"naive(last month) {sum(naive)/len(naive):5.1f}%")
