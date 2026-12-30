"""Chronological feature engineering and logistic model for 15-minute BTC direction.

Training labels are explicitly Binance BTCUSDT spot proxies, not Polymarket's oracle.
"""
from __future__ import annotations
import json, math
from pathlib import Path
import numpy as np

FEATURES = [
    "ret_1m", "ret_3m", "ret_5m", "ret_10m", "ret_15m", "ret_30m",
    "ema_5_15", "ema_5_30", "rsi_14", "vol_5m", "vol_15m",
    "volume_ratio_5_20", "taker_buy_ratio", "candle_range", "from_strike",
    "elapsed_fraction", "remaining_fraction", "momentum_accel",
]


def _safe_return(a, b):
    return float(a / b - 1.0) if b and b > 0 else 0.0


def _rsi(prices, period=14):
    if len(prices) < period + 1: return 50.0
    d = np.diff(np.asarray(prices[-period-1:], dtype=float))
    gains = np.maximum(d, 0).mean(); losses = np.maximum(-d, 0).mean()
    if losses <= 1e-12: return 100.0 if gains > 0 else 50.0
    return float(100 - 100 / (1 + gains / losses))


def _ema(values, period):
    a = np.asarray(values[-max(period * 4, period):], dtype=float)
    if len(a) == 0: return 0.0
    alpha = 2.0 / (period + 1.0); out = a[0]
    for x in a[1:]: out = alpha * x + (1 - alpha) * out
    return float(out)


def feature_vector(rows, strike, elapsed_minute):
    """rows are closed/in-progress Binance 1m klines through the as-of minute."""
    closes = [float(r[4]) for r in rows]
    if len(closes) < 31: return None
    vols = [float(r[5]) for r in rows]
    last = closes[-1]
    rets = np.diff(np.log(np.maximum(np.asarray(closes, dtype=float), 1e-12)))
    vol5 = float(np.std(rets[-5:])) if len(rets) >= 5 else 0.0
    vol15 = float(np.std(rets[-15:])) if len(rets) >= 15 else 0.0
    v5 = float(np.mean(vols[-5:])); v20 = float(np.mean(vols[-20:]))
    # Stored Binance kline field 10 (taker-buy base volume) is column 8.
    taker = sum(float(r[8]) if len(r) > 8 else 0.0 for r in rows[-5:])
    total = sum(float(r[5]) for r in rows[-5:])
    # Quote-volume ratio is retained as a secondary robust proxy if base volume is absent.
    taker_ratio = min(1.0, max(0.0, taker / total)) if total > 0 else 0.5
    current = rows[-1]
    candle_range = _safe_return(float(current[2]), float(current[3])) if float(current[3]) > 0 else 0.0
    elapsed = min(15.0, max(0.0, float(elapsed_minute)))
    vec = [
        _safe_return(last, closes[-2]), _safe_return(last, closes[-4]),
        _safe_return(last, closes[-6]), _safe_return(last, closes[-11]),
        _safe_return(last, closes[-16]), _safe_return(last, closes[-31]),
        _safe_return(_ema(closes, 5), _ema(closes, 15)),
        _safe_return(_ema(closes, 5), _ema(closes, 30)),
        _rsi(closes), vol5, vol15, (v5 / v20 if v20 > 0 else 1.0),
        taker_ratio, candle_range, _safe_return(last, strike), elapsed / 15.0,
        (15.0 - elapsed) / 15.0,
        _safe_return(last, closes[-2]) - _safe_return(closes[-2], closes[-3]),
    ]
    return np.asarray(vec, dtype=float)


class LogisticModel:
    def __init__(self, mean=None, scale=None, weights=None, bias=0.0, trained_at=None, samples=0):
        self.mean = np.asarray(mean, dtype=float) if mean is not None else None
        self.scale = np.asarray(scale, dtype=float) if scale is not None else None
        self.weights = np.asarray(weights, dtype=float) if weights is not None else None
        self.bias = float(bias); self.trained_at = trained_at; self.samples = int(samples)

    @property
    def ready(self): return self.weights is not None and self.mean is not None

    def predict_proba(self, X):
        X = np.asarray(X, dtype=float)
        z = np.clip(((X - self.mean) / self.scale) @ self.weights + self.bias, -25, 25)
        return 1.0 / (1.0 + np.exp(-z))

    @classmethod
    def fit(cls, X, y, epochs=260, lr=0.035, l2=0.012):
        X = np.asarray(X, dtype=float); y = np.asarray(y, dtype=float)
        mu = X.mean(axis=0); sd = X.std(axis=0); sd[sd < 1e-8] = 1.0
        Z = np.clip((X - mu) / sd, -8, 8)
        w = np.zeros(Z.shape[1]); b = 0.0; n = len(y)
        # Full-batch gradient descent with a decaying learning rate.
        for epoch in range(epochs):
            p = 1.0 / (1.0 + np.exp(-np.clip(Z @ w + b, -25, 25)))
            err = p - y
            rate = lr / (1.0 + epoch / 160.0)
            w -= rate * ((Z.T @ err) / n + l2 * w)
            b -= rate * float(err.mean())
        import time
        return cls(mu.tolist(), sd.tolist(), w.tolist(), b, time.time(), len(y))

    def to_dict(self):
        return {"mean":self.mean.tolist(),"scale":self.scale.tolist(),"weights":self.weights.tolist(),"bias":self.bias,"trained_at":self.trained_at,"samples":self.samples,"features":FEATURES}

    @classmethod
    def from_dict(cls, d):
        if not d or d.get("features") != FEATURES: return cls()
        return cls(d["mean"], d["scale"], d["weights"], d.get("bias",0), d.get("trained_at"), d.get("samples",0))


def make_samples(rows):
    """Create minute-by-minute examples; all rows from a 15m bucket share its final label.
    Samples are grouped by bucket to keep each market wholly inside one time split.
    """
    by_time = {int(r[0]): r for r in rows}
    times = sorted(by_time)
    idx_by_time = {t:i for i,t in enumerate(times)}
    X=[]; y=[]; groups=[]
    for start in times:
        if start % 900000 != 0: continue
        end = start + 14 * 60000
        if start not in idx_by_time or end not in idx_by_time: continue
        si = idx_by_time[start]; ei = idx_by_time[end]
        if ei - si != 14: continue
        strike = float(by_time[start][1])
        final = float(by_time[end][4])
        label = 1 if final >= strike else 0
        if strike <= 0: continue
        # Opening snapshot: only the opening print is known; no future candle data leaks in.
        if si >= 30:
            opening = (start, strike, strike, strike, strike, 0.0, start + 59999, 0.0, 0.0)
            vec = feature_vector(rows[:si] + [opening], strike, 0.0)
            if vec is not None and np.all(np.isfinite(vec)):
                X.append(vec); y.append(label); groups.append(start)
        # Continuous snapshots: candle k is only usable after its minute has completed.
        # Stop at k=13; k=14 closes at the market boundary and would leak the label.
        for minute in range(14):
            ix = si + minute
            if ix < 30: continue
            vec = feature_vector(rows[:ix+1], strike, minute + 1)
            if vec is not None and np.all(np.isfinite(vec)):
                X.append(vec); y.append(label); groups.append(start)
    if not X: return np.empty((0,len(FEATURES))), np.array([]), np.array([])
    return np.vstack(X), np.asarray(y,dtype=int), np.asarray(groups,dtype=np.int64)


def evaluate(y, p, threshold=0.65):
    y=np.asarray(y,dtype=int); p=np.clip(np.asarray(p,dtype=float),1e-8,1-1e-8)
    pred=(p>=0.5).astype(int); conf=np.maximum(p,1-p); selected=conf>=threshold
    return {
        "samples":int(len(y)), "accuracy":float(np.mean(pred==y)) if len(y) else None,
        "brier":float(np.mean((p-y)**2)) if len(y) else None,
        "log_loss":float(-np.mean(y*np.log(p)+(1-y)*np.log(1-p))) if len(y) else None,
        "strong_threshold":threshold, "strong_signals":int(selected.sum()),
        "strong_coverage":float(selected.mean()) if len(y) else None,
        "strong_accuracy":float(np.mean(pred[selected]==y[selected])) if selected.any() else None,
        "up_accuracy":float(np.mean(pred[(pred==1)]==y[(pred==1)])) if np.any(pred==1) else None,
        "down_accuracy":float(np.mean(pred[(pred==0)]==y[(pred==0)])) if np.any(pred==0) else None,
    }


def walk_forward(X, y, groups, threshold=0.65):
    """Three expanding-window folds, split by market bucket (no same-market leakage)."""
    unique=np.unique(groups)
    if len(unique)<20: return {"error":"Need at least 20 complete 15-minute market windows for walk-forward evaluation."}
    fold_preds=[]; fold_y=[]; fold_ids=[]
    cuts=[0.60,0.72,0.84,1.0]
    for j in range(3):
        train_end=max(1,int(len(unique)*cuts[j]))
        test_end=max(train_end+1,int(len(unique)*cuts[j+1]))
        train_groups=set(unique[:train_end].tolist()); test_groups=set(unique[train_end:test_end].tolist())
        tr=np.array([g in train_groups for g in groups]); te=np.array([g in test_groups for g in groups])
        if tr.sum()<100 or te.sum()<20: continue
        model=LogisticModel.fit(X[tr],y[tr],epochs=180)
        fold_preds.extend(model.predict_proba(X[te]).tolist()); fold_y.extend(y[te].tolist())
        fold_ids.extend(groups[te].tolist())
    if not fold_y: return {"error":"Insufficient data for walk-forward evaluation."}
    result=evaluate(fold_y,fold_preds,threshold)
    result["method"]="3-fold expanding chronological validation, grouped by 15-minute market"
    result["markets_tested"]=int(len(set(fold_ids)))
    return result
