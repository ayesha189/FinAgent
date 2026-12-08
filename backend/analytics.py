"""Analytics: forecasting (later: Prophet, budget variance)."""


def forecast(monthly_net: list, horizon: int = 3) -> dict:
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
