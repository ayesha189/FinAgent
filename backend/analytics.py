"""Analytics: forecasting (later: Prophet, budget variance)."""
import logging


PROPHET_MIN_MONTHS = 12


def prophet_forecast(monthly_net: list, horizon: int, months: list | None = None) -> dict:
    """months: "YYYY-MM" labels matching monthly_net. Without them the months are taken as consecutive."""
    import pandas as pd
    from prophet import Prophet

    ds = (pd.to_datetime([m + "-01" for m in months]) if months
          else pd.date_range("2000-01-01", periods=len(monthly_net), freq="MS"))
    model = Prophet(yearly_seasonality=len(monthly_net) >= 24, weekly_seasonality=False,
                    daily_seasonality=False)
    model.fit(pd.DataFrame({"ds": ds, "y": monthly_net}))
    future = pd.DataFrame({"ds": pd.date_range(ds[-1] + pd.offsets.MonthBegin(1), periods=horizon, freq="MS")})
    return {"method": "prophet", "note": "12+ months of history: Prophet model used.",
            "values": [round(float(v), 2) for v in model.predict(future)["yhat"]]}


def forecast(monthly_net: list, horizon: int = 3, months: list | None = None) -> dict:
    """Prophet when there is enough history; the simple formulas if it is short, missing or fails."""
    if len(monthly_net) >= PROPHET_MIN_MONTHS:
        try:
            return prophet_forecast(monthly_net, horizon, months)
        except Exception:
            logging.getLogger(__name__).warning("Prophet failed, using the formula forecast", exc_info=True)
    return formula_forecast(monthly_net, horizon)


def formula_forecast(monthly_net: list, horizon: int = 3) -> dict:
    n = len(monthly_net)
    if n == 0:
        return {"method": "none", "note": "No history yet.", "values": []}
    if n < 6:
        avg = sum(monthly_net[-3:]) / len(monthly_net[-3:])
        return {"method": "moving_average", "note": "Less than 6 months of history: simple trend used.",
                "values": [round(avg, 2)] * horizon}
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(monthly_net) / n
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, monthly_net)) / sum((x - mx) ** 2 for x in xs)
    icpt = my - slope * mx
    if n >= 24:  # two full years: add a month-of-year seasonal adjustment on top of the trend
        resid = [y - (icpt + slope * x) for x, y in zip(xs, monthly_net)]
        season = [sum(resid[m::12]) / len(resid[m::12]) for m in range(12)]
        return {"method": "seasonal_trend", "note": "24+ months of history: linear trend plus yearly seasonality.",
                "values": [round(icpt + slope * (n + i) + season[(n + i) % 12], 2) for i in range(horizon)]}
    return {"method": "linear_trend", "note": "6+ months of history: linear trend used.",
            "values": [round(icpt + slope * (n + i), 2) for i in range(horizon)]}


def budget_variance(budgets: list, expenses: list, start_month: str, end_month: str) -> list:
    """budgets: (month, category, amount). expenses: (month, category, amount).
    Only months that have a budget are compared. Positive variance = under budget."""
    picked = [b for b in budgets if start_month <= b[0] <= end_month]
    months = {m for m, _, _ in picked}
    plan, actual = {}, {}
    for _, cat, amt in picked:
        plan[cat] = plan.get(cat, 0) + amt
    for m, cat, amt in expenses:
        if m in months:
            cat = cat.strip().lower()
            actual[cat] = actual.get(cat, 0) + amt
    rows = []
    for cat in sorted(set(plan) | set(actual)):
        b, a = plan.get(cat, 0), actual.get(cat, 0)
        status = "no_budget" if cat not in plan else "over" if a > b else "within"
        rows.append({"category": cat, "budget": b, "actual": a, "variance": b - a,
                     "used_percent": round(100 * a / b, 1) if b else None, "status": status})
    return rows
