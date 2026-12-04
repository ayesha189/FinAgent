# Evaluation scripts (run from the `backend/` folder)

Put downloaded datasets in `backend/data/` (not committed). Install extras: `pip install -r eval/requirements-eval.txt`

| Agent | Script | Dataset |
|---|---|---|
| Analytics & Reporting | `gen_synthetic_ledger.py`, then `eval_forecast.py` | synthetic, or Superstore / Store Sales |
| Transaction Processing | `eval_extraction.py` | Kaggle invoice images (1.1), HF receipts (1.2) |
| Risk & Anomaly | `train_anomaly.py bank` / `card` | Kaggle bank transactions (2.2), credit card fraud (2.1) |
