"""Train + evaluate the anomaly model for the Risk agent.

  # Dataset 2.2 (bank transactions, 2,512 rows, no fraud label -> unsupervised IsolationForest)
  python eval/train_anomaly.py bank --csv data/bank_transactions_data_2.csv

  # Dataset 2.1 (credit card fraud, labelled, 0.17% fraud -> report PR-AUC, not accuracy)
  python eval/train_anomaly.py card --csv data/creditcard.csv

Needs: pip install scikit-learn pandas joblib
"""
import argparse, os
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import average_precision_score, precision_recall_curve, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")


def bank_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["TransactionDate"] = pd.to_datetime(df["TransactionDate"], errors="coerce")
    df["hour"] = df["TransactionDate"].dt.hour
    df["weekend"] = (df["TransactionDate"].dt.dayofweek >= 5).astype(int)
    g = df.groupby("AccountID")["TransactionAmount"]
    df["amt_vs_account_mean"] = df["TransactionAmount"] / g.transform("mean")      # outlier for this account
    df["amt_zscore"] = (df["TransactionAmount"] - g.transform("mean")) / g.transform("std").replace(0, np.nan)
    df["amt_to_balance"] = df["TransactionAmount"] / df["AccountBalance"].replace(0, np.nan)
    df["devices_per_account"] = df.groupby("AccountID")["DeviceID"].transform("nunique")
    df["ips_per_account"] = df.groupby("AccountID")["IP Address"].transform("nunique")
    cols = ["TransactionAmount", "hour", "weekend", "amt_vs_account_mean", "amt_zscore", "amt_to_balance",
            "devices_per_account", "ips_per_account", "LoginAttempts", "TransactionDuration", "CustomerAge"]
    return df[cols].replace([np.inf, -np.inf], np.nan).fillna(0)


def run_bank(path, contamination):
    df = pd.read_csv(path)
    X = bank_features(df)
    sc = StandardScaler().fit(X)
    model = IsolationForest(n_estimators=300, contamination=contamination, random_state=42).fit(sc.transform(X))
    score = -model.score_samples(sc.transform(X))              # higher = more anomalous
    flagged = model.predict(sc.transform(X)) == -1
    print(f"rows: {len(df)}   flagged as anomalous: {flagged.sum()} ({flagged.mean():.1%})")
    top = df.assign(anomaly_score=score).sort_values("anomaly_score", ascending=False).head(10)
    print("top 10 most anomalous transactions:\n", top[["TransactionID", "AccountID", "TransactionAmount",
                                                         "LoginAttempts", "anomaly_score"]].to_string(index=False))
    print("\nNOTE: this dataset has no fraud label, so there is no accuracy to report - show the flagged cases and "
          "explain why each was flagged. Use the card dataset for measurable precision/recall.")
    os.makedirs(OUT, exist_ok=True)
    joblib.dump({"scaler": sc, "model": model, "features": list(X.columns)}, os.path.join(OUT, "bank_iforest.joblib"))


def run_card(path, contamination):
    df = pd.read_csv(path)
    X, y = df.drop(columns=["Class"]), df["Class"]
    X["Amount"] = np.log1p(X["Amount"])
    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.3, stratify=y, random_state=42)
    sc = StandardScaler().fit(Xtr)
    # unsupervised: fit on the training split only, never shown the labels
    model = IsolationForest(n_estimators=300, contamination=contamination or float(ytr.mean()),
                            random_state=42, n_jobs=-1).fit(sc.transform(Xtr))
    s = -model.score_samples(sc.transform(Xte))
    ap = average_precision_score(yte, s)
    print(f"test rows: {len(yte)}  fraud in test: {int(yte.sum())}")
    print(f"PR-AUC (average precision): {ap:.3f}   (random guessing = {yte.mean():.4f})")
    print(f"ROC-AUC: {roc_auc_score(yte, s):.3f}")
    p, r, th = precision_recall_curve(yte, s)
    for target in (0.5, 0.7, 0.8):
        i = np.argmax(r >= target) if (r >= target).any() else None
        if i is not None:
            print(f"  to catch {target:.0%} of fraud, precision is {p[i]:.1%}")
    os.makedirs(OUT, exist_ok=True)
    joblib.dump({"scaler": sc, "model": model, "features": list(X.columns)}, os.path.join(OUT, "card_iforest.joblib"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("which", choices=["bank", "card"]); ap.add_argument("--csv", required=True)
    ap.add_argument("--contamination", type=float, default=0.05)
    a = ap.parse_args()
    (run_bank if a.which == "bank" else run_card)(a.csv, a.contamination if a.which == "bank" else None)
