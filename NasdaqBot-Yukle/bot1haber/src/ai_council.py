"""
NasdaqBot 2027 v8 — AI Ajan Konseyi & Öz-Öğrenen 3-Başlı Mum ML Beyni
- FreqAI + Qlib tarzı 16 yapısal fiyat hareketi / hacim / uzama / volatilite / QQQ-rejimi özelliği üzerinde
  gerçek kronolojik Walk-Forward (3 yıllık genişleyen doğrulama + %70/%30 görülmemiş OOS test)
  3-Başlı L2-regularize Logistic Regression eğitir:
    1) bull_model  : 10g yön yukarı (class-balanced, fwd10 > 0)
    2) bear_model  : 10g yön aşağı (class-balanced, fwd10 < 0)
    3) move_model  : 10g büyük hareket enerjisi (|move| >= %12, opsiyon theta-katili filtresi)
- TradingAgents tarzı Boğa vs Ayı münazarası + Baş Hakem (Groq LLM) ve kalıcı yansıtma hafızası (lessons + pattern_stats + online SGD).
- Sıfır ek bağımlılık (yalnızca numpy, pandas, yfinance, chart_ai._groq_chat).
"""
import os
import re
import json
import math
import time
from datetime import datetime, timezone, timedelta

import numpy as np

TR_TZ = timezone(timedelta(hours=3))

FEATURE_NAMES = [
    "ibs",
    "body_r",
    "u_wick",
    "l_wick",
    "vol_r",
    "dist_e20",
    "dist_e50",
    "dist_e100",
    "high20_d",
    "high100_d",
    "atr_pct",
    "atr_sq",
    "hv20",
    "rsi14",
    "qqq_t100",
    "qqq_vol20",
]

FEATURE_LABELS_TR = {
    "ibs": "Kapanış Gücü (IBS)",
    "body_r": "Mum Gövde Oranı",
    "u_wick": "Üst Fitil Reddi",
    "l_wick": "Alt Fitil Desteği",
    "vol_r": "Hacim Patlaması (Log)",
    "dist_e20": "EMA20 Mesafesi",
    "dist_e50": "EMA50 Mesafesi",
    "dist_e100": "EMA100 Mesafesi",
    "high20_d": "20g Zirve Mesafesi",
    "high100_d": "100g Zirve Mesafesi",
    "atr_pct": "ATR % Oynaklık",
    "atr_sq": "ATR Sıkışma (14/50)",
    "hv20": "20g Volatilite",
    "rsi14": "RSI14 Dengesi",
    "qqq_t100": "QQQ EMA100 Rejimi",
    "qqq_vol20": "QQQ 20g Volatilite",
}

DEFAULT_TRAIN_UNIVERSE = (
    "NVDA", "AAPL", "MSFT", "META", "AMZN", "GOOGL", "TSLA", "AVGO", "PLTR", "AMD",
    "NFLX", "CRWD", "PANW", "APP", "MU", "QCOM", "COST", "ISRG", "INTU", "SNPS",
    "CDNS", "KLAC", "LRCX", "AMAT", "MELI", "DDOG", "ZS", "FTNT", "AXON", "COIN",
    "HOOD", "ARM", "MRVL", "ORCL", "ANET", "LLY", "NOW", "UBER", "SHOP", "SNOW",
    "NET", "SOFI",
)

RETRAIN_INTERVAL_SEC = 7 * 86400  # Haftalık otomatik Walk-Forward yeniden eğitim
TRAIN_RETRY_SEC = 6 * 3600        # Başarısız/kalitesiz eğitimden sonra 6 saat bekle (Yahoo eğitim fırtınasını önler)
QUALITY_MIN_WF_BULL_AUC = 0.52    # Canlıya alınacak yeni modelin minimum 3Y Walk-Forward yön AUC'si
QUALITY_MIN_MOVE_AUC = 0.70       # Canlıya alınacak yeni modelin minimum opsiyon enerji OOS AUC'si
LIVE_PRED_MAX = 200               # Canlı ML karnesinde saklanan son tahmin sayısı

_QQQ_CTX_CACHE = {"ts": 0.0, "t100": 0.03, "vol20": 0.012}


def _sigmoid(z):
    z_c = np.clip(z, -20.0, 20.0)
    return 1.0 / (1.0 + np.exp(-z_c))


def get_live_qqq_context(force=False):
    """QQQ EMA100 rejim uzaklığı ve 20g volatilitesini 30 dk önbellekli döndürür."""
    now = time.time()
    if (not force) and (now - _QQQ_CTX_CACHE["ts"] < 1800.0) and _QQQ_CTX_CACHE["ts"] > 0:
        return {"t100": _QQQ_CTX_CACHE["t100"], "vol20": _QQQ_CTX_CACHE["vol20"]}
    try:
        import yfinance as yf
        raw = yf.download("QQQ", period="6mo", interval="1d", auto_adjust=True, progress=False)
        if raw is not None and not raw.empty:
            if hasattr(raw.columns, "levels"):
                raw.columns = [c[0] if isinstance(c, tuple) else c for c in raw.columns]
            c = raw["Close"].dropna().astype(float)
            if len(c) >= 30:
                ema100 = c.ewm(span=100, adjust=False).mean()
                t100 = float(c.iloc[-1] / max(float(ema100.iloc[-1]), 1e-6) - 1.0)
                vol20 = float(c.pct_change().rolling(20, min_periods=5).std().iloc[-1])
                if not math.isnan(t100) and not math.isinf(t100):
                    _QQQ_CTX_CACHE["t100"] = max(-0.35, min(0.35, t100))
                if not math.isnan(vol20) and not math.isinf(vol20) and vol20 > 0:
                    _QQQ_CTX_CACHE["vol20"] = max(0.003, min(0.08, vol20))
                _QQQ_CTX_CACHE["ts"] = now
    except Exception:
        pass
    return {"t100": _QQQ_CTX_CACHE["t100"], "vol20": _QQQ_CTX_CACHE["vol20"]}


def default_brain():
    return {
        "version": 8,
        "trained_ts": 0,
        "trained_tr": "",
        "n_samples": 0,
        "n_oos": 0,
        "bull_model": None,
        "bear_model": None,
        "move_model": None,
        "wf_bull_auc": None,
        "wf_bear_auc": None,
        "wf_move_auc": None,
        "bull_oos_auc": None,
        "bear_oos_auc": None,
        "move_oos_auc": None,
        "bull_base_wr": None,
        "bull_top_wr": None,
        "bull_base_ret": None,
        "bull_top_ret": None,
        "bear_base_wr": None,
        "bear_top_wr": None,
        "move_base_wr": None,
        "move_top_wr": None,
        "top_pos_features": [],
        "top_neg_features": [],
        "pattern_stats": {},
        "lessons": [],
        "live_trades_learned": 0,
        "recent_debates": [],
        "live_preds": [],
        "last_train_attempt_ts": 0,
        "last_train_status": "",
    }


def brain_is_ready(brain):
    """Yön (bull/bear) ve enerji (move) modellerinin tamamı doğru boyutta mı? Değilse sistem güvenli moda geçer."""
    if not isinstance(brain, dict):
        return False
    for key in ("bull_model", "bear_model", "move_model"):
        m = brain.get(key)
        if not (isinstance(m, dict) and isinstance(m.get("w"), list) and len(m["w"]) == len(FEATURE_NAMES)
                and isinstance(m.get("mean"), list) and len(m["mean"]) == len(FEATURE_NAMES)
                and isinstance(m.get("std"), list) and len(m["std"]) == len(FEATURE_NAMES)):
            return False
    return True


def _passes_quality_gate(b):
    try:
        return (
            float(b.get("wf_bull_auc") or 0) >= QUALITY_MIN_WF_BULL_AUC
            and float(b.get("move_oos_auc") or 0) >= QUALITY_MIN_MOVE_AUC
        )
    except Exception:
        return False


def _ensure_brain_keys(brain):
    base = default_brain()
    if not isinstance(brain, dict):
        return base
    for k, v in base.items():
        brain.setdefault(k, v)
    return brain


def _normalize_ohlcv(df):
    if df is None or len(df) == 0:
        return None
    work = df.copy()
    if hasattr(work.columns, "levels"):
        work.columns = [c[0] if isinstance(c, tuple) else c for c in work.columns]
    cols = {str(c).lower(): c for c in work.columns}
    req = ("open", "high", "low", "close", "volume")
    if not all(k in cols for k in req):
        return None
    out = work[[cols[k] for k in req]].copy()
    out.columns = list(req)
    for k in req:
        out[k] = out[k].astype(float)
    out = out.dropna(subset=["open", "high", "low", "close"])
    out["volume"] = out["volume"].fillna(0.0)
    return out


def _compute_feature_frame(ohlcv, qqq_series=None, qqq_ctx=None):
    """Tüm barlar için tamamen nedensel (lookahead-free) 16 yapısal mum + volatilite + QQQ rejimi özelliği."""
    import pandas as pd

    o = ohlcv["open"].to_numpy(dtype=np.float64)
    h = ohlcv["high"].to_numpy(dtype=np.float64)
    l = ohlcv["low"].to_numpy(dtype=np.float64)
    c = ohlcv["close"].to_numpy(dtype=np.float64)
    v = ohlcv["volume"].to_numpy(dtype=np.float64)
    n = len(c)
    if n < 55:
        return None, None

    prev_c = np.roll(c, 1)
    prev_c[0] = c[0]
    prev_o = np.roll(o, 1)
    prev_o[0] = o[0]
    prev_h = np.roll(h, 1)
    prev_h[0] = h[0]
    prev_l = np.roll(l, 1)
    prev_l[0] = l[0]

    # True Range & ATR
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    s_c = pd.Series(c)
    s_tr = pd.Series(tr)
    s_v = pd.Series(v)
    s_h = pd.Series(h)

    atr14 = s_tr.rolling(14, min_periods=5).mean().to_numpy()
    atr50 = s_tr.rolling(50, min_periods=20).mean().to_numpy()
    ema20 = s_c.ewm(span=20, adjust=False).mean().to_numpy()
    ema50 = s_c.ewm(span=50, adjust=False).mean().to_numpy()
    ema100 = s_c.ewm(span=100, adjust=False).mean().to_numpy()
    vol20 = s_v.rolling(20, min_periods=5).mean().to_numpy()
    high20_prev = s_h.shift(1).rolling(20, min_periods=10).max().to_numpy()
    high100_prev = s_h.shift(1).rolling(100, min_periods=20).max().to_numpy()

    # RSI14
    delta = s_c.diff().fillna(0.0)
    gain = delta.clip(lower=0.0).rolling(14, min_periods=5).mean()
    loss = (-delta.clip(upper=0.0)).rolling(14, min_periods=5).mean()
    rs = gain / (loss + 1e-9)
    rsi14 = np.nan_to_num((100.0 - (100.0 / (1.0 + rs))).to_numpy(), nan=50.0)

    rng = np.maximum(h - l, c * 1e-4)
    body = c - o
    ibs = np.clip((c - l) / rng, 0.0, 1.0)
    body_r = np.clip(body / rng, -1.0, 1.0)
    upper_wick = np.maximum(0.0, h - np.maximum(o, c))
    lower_wick = np.maximum(0.0, np.minimum(o, c) - l)
    u_wick = np.clip(upper_wick / rng, 0.0, 1.0)
    l_wick = np.clip(lower_wick / rng, 0.0, 1.0)

    vol_ratio = np.clip(v / np.maximum(vol20, 1.0), 0.1, 10.0)
    vol_r = np.log1p(vol_ratio)

    safe_atr = np.maximum(atr14, c * 0.005)
    safe_atr50 = np.maximum(np.nan_to_num(atr50, nan=safe_atr), 1e-6)
    atr_pct = np.clip(safe_atr / np.maximum(c, 1e-6), 0.002, 0.25)
    atr_sq = np.clip(1.0 - (safe_atr / safe_atr50), -1.0, 0.8)

    hv20 = np.clip(s_c.pct_change().rolling(20, min_periods=5).std().fillna(0.02).to_numpy(), 0.002, 0.15)
    rsi14_norm = np.clip((rsi14 - 50.0) / 25.0, -2.0, 2.0)

    dist_e20 = np.clip((c / np.maximum(ema20, 1e-6)) - 1.0, -0.40, 0.40)
    dist_e50 = np.clip((c / np.maximum(ema50, 1e-6)) - 1.0, -0.50, 0.60)
    dist_e100 = np.clip((c / np.maximum(ema100, 1e-6)) - 1.0, -0.60, 0.80)
    high20_d = np.clip((c / np.maximum(np.nan_to_num(high20_prev, nan=c), 1e-6)) - 1.0, -0.45, 0.25)
    high100_d = np.clip((c / np.maximum(np.nan_to_num(high100_prev, nan=c), 1e-6)) - 1.0, -0.60, 0.25)

    # QQQ rejim özellikleri
    if isinstance(qqq_series, tuple) and len(qqq_series) == 2:
        s_t100, s_vol20 = qqq_series
        qqq_t100 = s_t100.reindex(ohlcv.index).ffill().bfill().fillna(0.03).to_numpy(dtype=np.float64)
        qqq_vol20 = s_vol20.reindex(ohlcv.index).ffill().bfill().fillna(0.012).to_numpy(dtype=np.float64)
    else:
        ctx = qqq_ctx if isinstance(qqq_ctx, dict) else get_live_qqq_context()
        qqq_t100 = np.full(n, float(ctx.get("t100", 0.03)), dtype=np.float64)
        qqq_vol20 = np.full(n, float(ctx.get("vol20", 0.012)), dtype=np.float64)

    X = np.column_stack([
        ibs, body_r, u_wick, l_wick, vol_r,
        dist_e20, dist_e50, dist_e100, high20_d, high100_d,
        atr_pct, atr_sq, hv20, rsi14_norm, qqq_t100, qqq_vol20,
    ])
    X = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)

    # Türkçe mum formasyon rozetleri için son bar meta
    bull_engulf = bool(
        (c[-1] > o[-1]) and (prev_c[-1] < prev_o[-1])
        and (c[-1] >= prev_o[-1]) and (o[-1] <= prev_c[-1])
        and (abs(body[-1]) >= abs(prev_c[-1] - prev_o[-1]) * 0.85)
    )
    pinbar_hammer = bool((l_wick[-1] >= 0.55) and (abs(body_r[-1]) <= 0.35) and (u_wick[-1] <= 0.25))
    prev2_h = h[-3] if n >= 3 else h[-1]
    prev2_l = l[-3] if n >= 3 else l[-1]
    inside_prev = (prev_h[-1] <= prev2_h * 1.001) and (prev_l[-1] >= prev2_l * 0.999)
    inside_breakout = bool(inside_prev and (c[-1] > prev_h[-1]) and (c[-1] > o[-1]))

    meta_last = {
        "vol_ratio": float(vol_ratio[-1]),
        "atr_squeeze": float(atr_sq[-1]),
        "dist_ema20_pct": float(((c[-1] / max(ema20[-1], 1e-6)) - 1.0) * 100.0),
        "upper_wick_ratio": float(u_wick[-1]),
        "body_ratio": float(body_r[-1]),
        "bull_engulf": bull_engulf,
        "pinbar_hammer": pinbar_hammer,
        "inside_breakout": inside_breakout,
    }
    return X, meta_last


def extract_candle_features(df, qqq_ctx=None):
    """Tek hisse OHLCV DataFrame'inden son mum için 16 özellik vektörü ve Türkçe mum formasyon rozetleri döndürür."""
    ohlcv = _normalize_ohlcv(df)
    if ohlcv is None or len(ohlcv) < 55:
        return None, [], {}
    X, meta = _compute_feature_frame(ohlcv, qqq_ctx=qqq_ctx)
    if X is None:
        return None, [], {}
    feat_vec = [round(float(x), 5) for x in X[-1].tolist()]
    badges = []
    if meta["bull_engulf"]:
        badges.append("🕯️Yutan Boğa")
    if meta["pinbar_hammer"]:
        badges.append("🔨Çekiç/Pinbar")
    if meta["inside_breakout"]:
        badges.append("📦Inside-Bar Kırılım")
    if meta["body_ratio"] >= 0.60 and meta["vol_ratio"] >= 1.5:
        badges.append("💥Hacimli Gövde")
    if meta["atr_squeeze"] >= 0.18 and meta["body_ratio"] >= 0.25:
        badges.append("🗜️Sıkışma Patlaması")
    if meta["upper_wick_ratio"] >= 0.50:
        badges.append("⚠️Üst Fitil Reddi")
    if meta["dist_ema20_pct"] >= 14.0:
        badges.append("⚠️Aşırı Uzamış")
    return feat_vec, badges, meta


def _compute_auc(y_true, y_score):
    y_true = np.asarray(y_true, dtype=np.float64)
    y_score = np.asarray(y_score, dtype=np.float64)
    n_pos = int(np.sum(y_true == 1))
    n_neg = int(np.sum(y_true == 0))
    if n_pos == 0 or n_neg == 0:
        return 0.5
    order = np.argsort(y_score)
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(1, len(y_score) + 1, dtype=np.float64)
    sorted_s = y_score[order]
    i = 0
    while i < len(sorted_s):
        j = i + 1
        while j < len(sorted_s) and sorted_s[j] == sorted_s[i]:
            j += 1
        if j - i > 1:
            ranks[order[i:j]] = 0.5 * (i + 1 + j)
        i = j
    sum_pos_ranks = float(np.sum(ranks[y_true == 1]))
    auc = (sum_pos_ranks - n_pos * (n_pos + 1) / 2.0) / float(n_pos * n_neg)
    return round(float(auc), 4)


def _fit_logreg(X_train, y_train, X_val=None, y_val=None, fwd_val=None, l2=80.0, steps=450, lr=0.15, balanced=True):
    """Saf NumPy L2-regularize Logistic Regression (opsiyonel class-balance + kronolojik OOS doğrulama)."""
    mean = X_train.mean(axis=0)
    std = np.maximum(X_train.std(axis=0), 1e-4)
    Xt = np.clip((X_train - mean) / std, -3.5, 3.5)

    n_tr, d = Xt.shape
    w = np.zeros(d, dtype=np.float64)
    pos_rate = float(np.clip(y_train.mean(), 0.05, 0.95))

    if balanced:
        sw = np.where(y_train == 1.0, 0.5 / pos_rate, 0.5 / (1.0 - pos_rate))
        b = 0.0
    else:
        sw = np.ones(n_tr, dtype=np.float64)
        b = math.log(pos_rate / (1.0 - pos_rate))

    for _ in range(steps):
        p = _sigmoid(Xt @ w + b)
        wdiff = sw * (p - y_train)
        grad_w = (Xt.T @ wdiff) / n_tr + (l2 / n_tr) * w
        grad_b = float(np.mean(wdiff))
        w -= lr * grad_w
        b -= lr * grad_b

    model = {
        "w": [round(float(x), 5) for x in w.tolist()],
        "b": round(float(b), 5),
        "mean": [round(float(x), 5) for x in mean.tolist()],
        "std": [round(float(x), 5) for x in std.tolist()],
    }

    metrics = {"n_train": int(n_tr)}
    if X_val is not None and y_val is not None and len(y_val) > 0:
        Xv = np.clip((X_val - mean) / std, -3.5, 3.5)
        p_val = _sigmoid(Xv @ w + b)
        oos_auc = _compute_auc(y_val, p_val)
        base_wr = round(float(y_val.mean()) * 100.0, 1)
        thr = float(np.quantile(p_val, 0.80))
        top_mask = p_val >= thr
        top_wr = round(float(y_val[top_mask].mean()) * 100.0, 1) if np.any(top_mask) else base_wr
        metrics.update({
            "oos_auc": oos_auc,
            "base_wr": base_wr,
            "top_wr": top_wr,
            "n_oos": int(len(y_val)),
        })
        if fwd_val is not None and len(fwd_val) == len(y_val):
            metrics["base_ret"] = round(float(np.mean(fwd_val)) * 100.0, 2)
            metrics["top_ret"] = round(float(np.mean(fwd_val[top_mask])) * 100.0, 2) if np.any(top_mask) else metrics["base_ret"]
    return model, metrics


def _build_training_matrix(df_map, qqq_df=None, horizon=10):
    """10g ileri yön (bull/bear) ve 10g büyük hareket enerjisi (|move| >= %12) kronolojik eğitim matrisi."""
    import pandas as pd

    qqq_series = None
    if qqq_df is None and isinstance(df_map, dict) and "QQQ" in df_map:
        qqq_df = df_map.get("QQQ")
    q_norm = _normalize_ohlcv(qqq_df)
    if q_norm is not None and len(q_norm) >= 30:
        qc = q_norm["close"].astype(float)
        q_t100 = (qc / qc.ewm(span=100, adjust=False).mean() - 1.0).clip(-0.35, 0.35)
        q_vol20 = qc.pct_change().rolling(20, min_periods=5).std().clip(0.003, 0.08)
        qqq_series = (q_t100, q_vol20)

    X_list, yb_list, yr_list, ym_list, fwd_list, dt_list, yr_col = [], [], [], [], [], [], []
    for sym, raw_df in (df_map or {}).items():
        if str(sym).upper() == "QQQ":
            continue
        ohlcv = _normalize_ohlcv(raw_df)
        if ohlcv is None or len(ohlcv) < 120:
            continue
        X, _ = _compute_feature_frame(ohlcv, qqq_series=qqq_series)
        if X is None:
            continue
        h = ohlcv["high"].to_numpy(dtype=np.float64)
        l = ohlcv["low"].to_numpy(dtype=np.float64)
        c = ohlcv["close"].to_numpy(dtype=np.float64)
        idx = ohlcv.index

        start_i = 105
        end_i = len(c) - horizon - 1
        if end_i <= start_i:
            continue
        for t in range(start_i, end_i):
            entry = c[t]
            if entry <= 0:
                continue
            fwd = (c[t + horizon] / entry) - 1.0
            fut_max = (float(np.max(h[t + 1:t + horizon + 1])) / entry) - 1.0
            fut_min = (float(np.min(l[t + 1:t + horizon + 1])) / entry) - 1.0
            fut_abs = max(abs(fut_max), abs(fut_min))

            X_list.append(X[t])
            yb_list.append(1.0 if fwd > 0.0 else 0.0)
            yr_list.append(1.0 if fwd < 0.0 else 0.0)
            ym_list.append(1.0 if fut_abs >= 0.12 else 0.0)
            fwd_list.append(fwd)
            dt_list.append(int(idx[t].timestamp()) if hasattr(idx[t], "timestamp") else t)
            yr_col.append(int(idx[t].year) if hasattr(idx[t], "year") else 2026)

    if not X_list:
        return None, None, None, None, None, None, None

    order = np.argsort(np.array(dt_list, dtype=np.int64))
    return (
        np.vstack(X_list)[order],
        np.array(yb_list, dtype=np.float64)[order],
        np.array(yr_list, dtype=np.float64)[order],
        np.array(ym_list, dtype=np.float64)[order],
        np.array(fwd_list, dtype=np.float64)[order],
        np.array(dt_list, dtype=np.int64)[order],
        np.array(yr_col, dtype=np.int64)[order],
    )


def train_brain_from_history(df_map=None, symbols=None, period="4y", existing_brain=None, horizon=10):
    """Gerçek 4 yıllık geçmiş verilerle 3-Başlı Walk-Forward (Yıllık + 70/30 OOS) modeli eğitir."""
    brain = _ensure_brain_keys(dict(existing_brain) if isinstance(existing_brain, dict) else default_brain())

    if df_map is None:
        import yfinance as yf
        base_syms = list(symbols or DEFAULT_TRAIN_UNIVERSE)
        dl_syms = list(dict.fromkeys(base_syms + ["QQQ"]))
        raw = yf.download(
            dl_syms, period=period, interval="1d", group_by="ticker",
            progress=False, auto_adjust=True, threads=True,
        )
        df_map = {}
        if raw is not None and not raw.empty:
            for sym in dl_syms:
                try:
                    if hasattr(raw.columns, "levels") and sym in raw.columns.get_level_values(0):
                        sub = raw[sym].dropna(how="all")
                        if len(sub) >= (30 if sym == "QQQ" else 120):
                            df_map[sym] = sub
                    elif len(dl_syms) == 1:
                        df_map[sym] = raw.dropna(how="all")
                except Exception:
                    continue

    X, yb, yr, ym, fwd, dts, years = _build_training_matrix(df_map, horizon=horizon)
    if X is None or len(X) < 1000:
        return brain, False

    # 1) Genişleyen yıllık Walk-Forward OOS doğrulama (son 3 görülmemiş yıl)
    uniq_yrs = sorted(set(int(y) for y in years.tolist()))
    wf_bull_aucs, wf_bear_aucs, wf_move_aucs = [], [], []
    for test_yr in uniq_yrs[-3:]:
        tr_m = years < test_yr
        va_m = years == test_yr
        if int(np.sum(tr_m)) < 500 or int(np.sum(va_m)) < 200:
            continue
        _, bm_y = _fit_logreg(X[tr_m], yb[tr_m], X[va_m], yb[va_m], l2=80.0, steps=450, lr=0.15, balanced=True)
        _, rm_y = _fit_logreg(X[tr_m], yr[tr_m], X[va_m], yr[va_m], l2=80.0, steps=450, lr=0.15, balanced=True)
        _, mm_y = _fit_logreg(X[tr_m], ym[tr_m], X[va_m], ym[va_m], l2=80.0, steps=450, lr=0.15, balanced=False)
        wf_bull_aucs.append(bm_y["oos_auc"])
        wf_bear_aucs.append(rm_y["oos_auc"])
        wf_move_aucs.append(mm_y["oos_auc"])

    # 2) Standart kronolojik %70 eğitim / %30 görülmemiş OOS test
    split = int(len(X) * 0.70)
    X_tr, X_va = X[:split], X[split:]
    _, bull_m = _fit_logreg(X_tr, yb[:split], X_va, yb[split:], fwd_val=fwd[split:], l2=80.0, steps=450, lr=0.15, balanced=True)
    _, bear_m = _fit_logreg(X_tr, yr[:split], X_va, yr[split:], l2=80.0, steps=450, lr=0.15, balanced=True)
    _, move_m = _fit_logreg(X_tr, ym[:split], X_va, ym[split:], l2=80.0, steps=450, lr=0.15, balanced=False)

    # 3) Üretim için tüm geçmiş üzerinde son refit (OOS metriklerine dokunmadan)
    bull_model, _ = _fit_logreg(X, yb, l2=80.0, steps=450, lr=0.15, balanced=True)
    bear_model, _ = _fit_logreg(X, yr, l2=80.0, steps=450, lr=0.15, balanced=True)
    move_model, _ = _fit_logreg(X, ym, l2=80.0, steps=450, lr=0.15, balanced=False)

    w_b = np.array(bull_model["w"])
    pos_idx = np.argsort(-w_b)[:4]
    neg_idx = np.argsort(w_b)[:3]
    top_pos = [[FEATURE_LABELS_TR.get(FEATURE_NAMES[i], FEATURE_NAMES[i]), round(float(w_b[i]), 3)] for i in pos_idx if w_b[i] > 0]
    top_neg = [[FEATURE_LABELS_TR.get(FEATURE_NAMES[i], FEATURE_NAMES[i]), round(float(w_b[i]), 3)] for i in neg_idx if w_b[i] < 0]

    wf_b = round(float(np.mean(wf_bull_aucs)), 4) if wf_bull_aucs else bull_m["oos_auc"]
    wf_r = round(float(np.mean(wf_bear_aucs)), 4) if wf_bear_aucs else bear_m["oos_auc"]
    wf_m = round(float(np.mean(wf_move_aucs)), 4) if wf_move_aucs else move_m["oos_auc"]

    now_ts = int(time.time())
    brain.update({
        "version": 8,
        "trained_ts": now_ts,
        "trained_tr": datetime.fromtimestamp(now_ts, tz=TR_TZ).strftime("%d.%m.%Y %H:%M"),
        "n_samples": int(len(X)),
        "n_oos": int(bull_m["n_oos"]),
        "bull_model": bull_model,
        "bear_model": bear_model,
        "move_model": move_model,
        "wf_bull_auc": wf_b,
        "wf_bear_auc": wf_r,
        "wf_move_auc": wf_m,
        "bull_oos_auc": bull_m["oos_auc"],
        "bear_oos_auc": bear_m["oos_auc"],
        "move_oos_auc": move_m["oos_auc"],
        "bull_base_wr": bull_m["base_wr"],
        "bull_top_wr": bull_m["top_wr"],
        "bull_base_ret": bull_m.get("base_ret"),
        "bull_top_ret": bull_m.get("top_ret"),
        "bear_base_wr": bear_m["base_wr"],
        "bear_top_wr": bear_m["top_wr"],
        "move_base_wr": move_m["base_wr"],
        "move_top_wr": move_m["top_wr"],
        "top_pos_features": top_pos,
        "top_neg_features": top_neg,
    })
    return brain, True


def ensure_brain_trained(brain, force=False, now=None, period="4y", trainer=None):
    """
    Haftalık yeniden eğitim + KALİTE KAPISI + 6 saat geri çekilme:
    - Yeni model kalite eşiğini (WF yön AUC >= 0.52, enerji AUC >= 0.70) geçemezse canlıya ALINMAZ; son sağlam model korunur.
    - Eğitim hata verirse 6 saat boyunca tekrar denenmez (her 3 dk'da 4 yıllık veri indirme fırtınası engellenir).
    Dönüş: (brain, changed) — changed=True ise durum dosyasına kaydedilmelidir.
    """
    brain = _ensure_brain_keys(brain)
    now_ts = int(now or time.time())
    ready = brain_is_ready(brain)
    stale = (now_ts - int(brain.get("trained_ts") or 0)) > RETRAIN_INTERVAL_SEC
    recently_tried = (now_ts - int(brain.get("last_train_attempt_ts") or 0)) < TRAIN_RETRY_SEC
    if not (force or (not ready) or stale):
        return brain, False
    if recently_tried and not force:
        return brain, False

    train_fn = trainer or train_brain_from_history
    brain["last_train_attempt_ts"] = now_ts
    try:
        candidate, ok = train_fn(period=period, existing_brain=dict(brain))
    except Exception as e:
        print(f"AI Brain eğitim uyarısı: {e}")
        brain["last_train_status"] = f"HATA: {str(e)[:80]}"
        return brain, True

    if not ok or not brain_is_ready(candidate):
        brain["last_train_status"] = "HATA: yetersiz veri (eski model korundu)" if ready else "HATA: yetersiz veri (güvenli mod)"
        return brain, True
    if not _passes_quality_gate(candidate):
        msg = (
            f"RED: kalite kapısı (WF AUC {candidate.get('wf_bull_auc')}, Enerji AUC {candidate.get('move_oos_auc')})"
            + (" — eski sağlam model korundu" if ready else " — güvenli mod")
        )
        brain["last_train_status"] = msg
        return brain, True

    # Canlı hafızayı (dersler, formasyon istatistikleri, canlı karne, münazaralar) yeni modele taşı
    for k in ("pattern_stats", "lessons", "live_trades_learned", "recent_debates", "live_preds"):
        candidate[k] = brain.get(k, candidate.get(k))
    candidate["last_train_attempt_ts"] = now_ts
    candidate["last_train_status"] = "OK: kalite kapısı geçildi"
    return candidate, True


def _score_linear_model(model, feat_vec):
    w = np.array(model["w"], dtype=np.float64)
    b = float(model.get("b") or 0.0)
    mean = np.array(model["mean"], dtype=np.float64)
    std = np.maximum(np.array(model["std"], dtype=np.float64), 1e-4)
    x = np.clip((np.array(feat_vec, dtype=np.float64) - mean) / std, -3.5, 3.5)
    return float(_sigmoid(float(x @ w + b)))


def score_setup_with_brain(brain, feat_vec, patterns=None, side="BULL"):
    """3-Başlı modelden yön olasılığı + 10g büyük hareket enerjisi + Bayesçi formasyon ayarı üretir."""
    brain = _ensure_brain_keys(brain)
    model_key = "bull_model" if str(side).upper() == "BULL" else "bear_model"
    model = brain.get(model_key)
    move_model = brain.get("move_model")
    pats = list(patterns or [])
    if (
        not isinstance(model, dict)
        or not model.get("w")
        or len(model["w"]) != len(FEATURE_NAMES)
        or not feat_vec
        or len(feat_vec) != len(FEATURE_NAMES)
    ):
        return {
            "prob": 0.50, "prob_pct": 50.0,
            "move_prob": 0.50, "move_prob_pct": 50.0,
            "pattern_adj": 0.0, "patterns": pats, "model_ready": False,
        }

    base_p = _score_linear_model(model, feat_vec)
    move_p = (
        _score_linear_model(move_model, feat_vec)
        if (isinstance(move_model, dict) and isinstance(move_model.get("w"), list) and len(move_model["w"]) == len(FEATURE_NAMES))
        else 0.50
    )

    # Canlı işlem hafızasından sınırlı Bayesçi formasyon ayarı (maks ±0.06)
    pstats = brain.get("pattern_stats") or {}
    adj = 0.0
    hits = 0
    for pat in pats:
        st_p = pstats.get(pat)
        if not isinstance(st_p, dict):
            continue
        wins = int(st_p.get("wins") or 0)
        losses = int(st_p.get("losses") or 0)
        if wins + losses >= 2:
            rate = (wins + 2.0) / (wins + losses + 4.0)
            adj += (rate - 0.50) * 0.20
            hits += 1
    if hits > 0:
        adj = max(-0.06, min(0.06, adj / hits))

    final_p = max(0.05, min(0.95, base_p + adj))
    return {
        "prob": round(final_p, 4),
        "prob_pct": round(final_p * 100.0, 1),
        "move_prob": round(max(0.05, min(0.95, move_p)), 4),
        "move_prob_pct": round(max(0.05, min(0.95, move_p)) * 100.0, 1),
        "pattern_adj": round(adj * 100.0, 1),
        "patterns": pats,
        "model_ready": True,
    }


def record_trade_reflection(brain, closed_trade, pos):
    """Kapanan her işlemden canlı ders çıkarır, formasyon istatistiğini ve model ağırlıklarını (Online SGD) günceller."""
    brain = _ensure_brain_keys(brain)
    if not isinstance(closed_trade, dict) or not isinstance(pos, dict):
        return brain
    if pos.get("is_core_etf"):
        return brain

    pnl = float(closed_trade.get("pnl_usd") or 0.0)
    pnl_pct = float(closed_trade.get("pnl_pct") or 0.0)
    r_mult = float(closed_trade.get("r") or 0.0)
    sym = str(closed_trade.get("short") or closed_trade.get("symbol") or "?")
    side = "PUT" if pos.get("side") == "PUT" else ("CALL" if pos.get("is_option") else "HISSE")
    reason = str(closed_trade.get("reason") or "")
    y = 1.0 if pnl > 0 else 0.0

    # 1) Formasyon başarı hafızası
    pats = list(pos.get("entry_patterns") or [])
    pstats = brain.setdefault("pattern_stats", {})
    for pat in pats:
        d = pstats.setdefault(pat, {"wins": 0, "losses": 0, "r_sum": 0.0, "avg_r": 0.0})
        if pnl > 0:
            d["wins"] = int(d.get("wins") or 0) + 1
        else:
            d["losses"] = int(d.get("losses") or 0) + 1
        d["r_sum"] = round(float(d.get("r_sum") or 0.0) + r_mult, 3)
        tot = d["wins"] + d["losses"]
        d["avg_r"] = round(d["r_sum"] / max(tot, 1), 2)

    # 2) Hafif düzenlileştirilmiş Online SGD ağırlık güncellemesi
    feats = pos.get("entry_candle_feats")
    model_key = "bear_model" if pos.get("side") == "PUT" else "bull_model"
    model = brain.get(model_key)
    if isinstance(model, dict) and model.get("w") and isinstance(feats, list) and len(feats) == len(FEATURE_NAMES):
        w = np.array(model["w"], dtype=np.float64)
        b = float(model.get("b") or 0.0)
        mean = np.array(model["mean"], dtype=np.float64)
        std = np.maximum(np.array(model["std"], dtype=np.float64), 1e-4)
        x = np.clip((np.array(feats, dtype=np.float64) - mean) / std, -3.5, 3.5)
        p = float(_sigmoid(float(x @ w + b)))
        lr = 0.015
        grad_w = np.clip((p - y) * x + 0.05 * w, -2.0, 2.0)
        w = w - lr * grad_w
        b = b - lr * max(-1.0, min(1.0, p - y))
        model["w"] = [round(float(v), 5) for v in w.tolist()]
        model["b"] = round(float(b), 5)

    # 2b) Canlı ML karnesi: giriş anındaki tahmin olasılığı vs gerçek sonuç
    try:
        p_entry = pos.get("ml_prob_pct")
        if p_entry is not None:
            preds = list(brain.get("live_preds") or [])
            preds.append([round(float(p_entry) / 100.0, 4), int(y), side])
            brain["live_preds"] = preds[-LIVE_PRED_MAX:]
    except Exception:
        pass

    # 3) Öz-yansıtma dersi (son 15 dersi sakla)
    pat_str = ", ".join(pats[:2]) if pats else "Standart mum"
    if pnl > 0:
        lesson = f"{sym} ({side}): {pat_str} ile {pnl_pct:+.1f}% kâr ({reason[:32]}) — bu yapı korunmalı."
    else:
        lesson = f"{sym} ({side}): {pat_str} ile {pnl_pct:+.1f}% kayıp ({reason[:32]}) — benzer zayıf kırılımda daha seçici ol."
    lessons = list(brain.get("lessons") or [])
    lessons.append(lesson)
    brain["lessons"] = lessons[-15:]
    brain["live_trades_learned"] = int(brain.get("live_trades_learned") or 0) + 1
    return brain


def _deterministic_council(setup, brain, regime, side="CALL"):
    side_u = str(side or "CALL").upper()
    is_bear = (side_u == "PUT")
    ml_key = "ml_bear_prob" if is_bear else "ml_prob"
    ml_p = float(setup.get(ml_key) if setup.get(ml_key) is not None else 0.50)
    ml_pct = round(ml_p * 100.0, 1)
    mv_raw = setup.get("ml_move_prob")
    mv_p = float(mv_raw) if mv_raw is not None else 0.0
    mv_pct = round(mv_p * 100.0, 1)
    sc = int(setup.get("bear_score") if is_bear else setup.get("score") or 0)
    verdict_n = str(setup.get("news_verdict") or "BEKLE").upper()
    veto = bool(setup.get("news_veto"))
    rvol = float(setup.get("vol_ratio") or 1.0)
    pats = ", ".join((setup.get("candle_patterns") or [])[:2]) or "Nötr mum"
    reg_lbl = str((regime or {}).get("label") or "NÖTR")
    vix = (regime or {}).get("vix")

    if is_bear:
        bull_case = f"Tepki/short squeeze riski; VIX={vix or '-'}, rejim {reg_lbl}."
        bear_case = f"Negatif haber ({verdict_n}), {pats}, düşüş skoru {sc}/100, ML yön %{ml_pct}, enerji %{mv_pct}."
        ok_news = (verdict_n == "UZAK_DUR" or veto)
        conf = int(max(20, min(95, (sc * 0.45) + (ml_pct * 0.45) + (15 if ok_news else -20))))
        approved = ok_news and sc >= 68 and ml_p >= 0.52
        opt_ok = ok_news and sc >= 68 and ml_p >= 0.54 and mv_p >= 0.48 and conf >= 75
    else:
        bull_case = f"{pats} + skor {sc}/100 + hacim {rvol:.1f}x + ML %{ml_pct} (enerji %{mv_pct}) + haber {verdict_n}."
        bear_case = f"Piyasa rejimi {reg_lbl} (VIX {vix or '-'}), fitil/kâr satışı riski izlenmeli."
        ok_news = (verdict_n == "AL" or bool(setup.get("pead_breakout")))
        conf = int(max(15, min(95, (sc * 0.45) + (ml_pct * 0.45) + (12 if ok_news else -10) - (35 if veto else 0))))
        approved = (not veto) and verdict_n != "UZAK_DUR" and ml_p >= 0.52 and sc >= 80
        opt_ok = approved and ok_news and ml_p >= 0.54 and mv_p >= 0.48 and sc >= 88 and conf >= 75

    return {
        "verdict": "ONAY" if approved else "RED",
        "confidence": conf,
        "option_approved": bool(opt_ok),
        "bull_case": bull_case[:140],
        "bear_case": bear_case[:140],
        "summary_tr": f"Kural Konsey {'ONAY' if approved else 'RED'} (Güven %{conf}, ML %{ml_pct}, Enerji %{mv_pct})",
        "source": "KURAL-KONSEY",
        "side": side_u,
    }


def evaluate_council_decision(setup, brain, regime, side="CALL", use_ai=True):
    """
    TradingAgents tarzı Boğa vs Ayı münazarası + Baş Hakem (Groq AI) + deterministik güvenlik kalkanları.
    """
    brain = _ensure_brain_keys(brain)
    side_u = str(side or "CALL").upper()
    is_bear = (side_u == "PUT")
    base = _deterministic_council(setup, brain, regime, side=side_u)
    sym = str(setup.get("short") or setup.get("symbol") or "?")
    verdict_n = str(setup.get("news_verdict") or "BEKLE").upper()
    veto = bool(setup.get("news_veto"))
    ml_key = "ml_bear_prob" if is_bear else "ml_prob"
    ml_p = float(setup.get(ml_key) if setup.get(ml_key) is not None else 0.50)
    mv_raw = setup.get("ml_move_prob")
    mv_pct = round(float(mv_raw) * 100.0, 1) if mv_raw is not None else 50.0
    model_ready = brain_is_ready(brain) and bool(setup.get("ml_model_ready", True))

    # LLM çağrısından önce sert veto koruması
    if (not is_bear) and (veto or verdict_n == "UZAK_DUR"):
        base["verdict"] = "RED"
        base["option_approved"] = False
        base["confidence"] = min(base["confidence"], 25)
        base["summary_tr"] = "Sert haber vetosu (UZAK_DUR) — konsey otomatik RED verdi."
        return base
    if is_bear and verdict_n == "AL":
        base["verdict"] = "RED"
        base["option_approved"] = False
        base["confidence"] = min(base["confidence"], 25)
        base["summary_tr"] = "Pozitif AL haberi varken PUT açılamaz — konsey otomatik RED."
        return base

    if use_ai and os.getenv("GROQ_API_KEY", "").strip():
        try:
            try:
                import chart_ai
            except ImportError:
                from src import chart_ai

            lessons_txt = "\n".join(f"- {x}" for x in (brain.get("lessons") or [])[-5:]) or "- Henüz canlı ders yok."
            pats_txt = ", ".join(setup.get("candle_patterns") or []) or "Standart mum"
            sc_val = int(setup.get("bear_score") if is_bear else setup.get("score") or 0)
            stop_v = setup.get("bear_stop_loss") if is_bear else setup.get("stop_loss")
            tp1_v = setup.get("bear_tp1") if is_bear else setup.get("tp1")
            prompt = (
                f"Sen Wall Street 3-Ajanlı İşlem Konseyisin (Boğa Araştırmacısı, Ayı Araştırmacısı, Baş Hakem).\n"
                f"Aşağıdaki {sym} ({side_u}) adayını objektif olarak tartıştırıp SADECE JSON döndür:\n"
                f"- Fiyat: ${setup.get('price')} ({float(setup.get('change') or 0):+.2f}%) | Hacim: {setup.get('vol_ratio', 1.0)}x | RS(NDX): {float(setup.get('rs_vs_ndx') or 0):+.1f}%\n"
                f"- Teknik Skor: {sc_val}/100 | Stop: ${stop_v} | TP1: ${tp1_v} | CLV: {setup.get('clv', '-')}\n"
                f"- Mum ML Yön: %{ml_p * 100:.1f} | 10g >=%12 Patlama Enerjisi: %{mv_pct:.1f} | Formasyonlar: {pats_txt}\n"
                f"- Haber Ajanı: {verdict_n} ({setup.get('news_reason', '')[:120]})\n"
                f"- Piyasa Rejimi: {(regime or {}).get('label', 'NÖTR')} | VIX: {(regime or {}).get('vix', '-')}\n"
                f"- Geçmiş Derslerimiz:\n{lessons_txt}\n\n"
                f"JSON şeması (açıklama yazma, sadece geçerli JSON):\n"
                f'{{"verdict":"ONAY|RED","confidence":0-100,"option_approved":true|false,'
                f'"bull_case":"1 kısa Türkçe cümle","bear_case":"1 kısa Türkçe cümle","summary_tr":"1 kısa Türkçe karar cümlesi"}}'
            )
            raw = chart_ai._groq_chat(prompt, fast=False, max_tokens=320, temperature=0.15, timeout=14, label=f"COUNCIL-{sym}")
            if raw:
                m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    v_out = str(parsed.get("verdict") or base["verdict"]).strip().upper()
                    if v_out not in ("ONAY", "RED"):
                        v_out = base["verdict"]
                    conf = int(max(0, min(100, float(parsed.get("confidence", base["confidence"])))))
                    opt_ok = bool(parsed.get("option_approved", False))
                    base = {
                        "verdict": v_out,
                        "confidence": conf,
                        "option_approved": opt_ok,
                        "bull_case": str(parsed.get("bull_case") or base["bull_case"])[:150],
                        "bear_case": str(parsed.get("bear_case") or base["bear_case"])[:150],
                        "summary_tr": str(parsed.get("summary_tr") or base["summary_tr"])[:150],
                        "source": "AI-KONSEY",
                        "side": side_u,
                    }
        except Exception as e:
            print(f"Council AI fallback ({sym}): {e}")

    # Deterministik son güvenlik kilidi (LLM hiçbir zaman delemez!)
    if (not is_bear) and (veto or verdict_n == "UZAK_DUR"):
        base["verdict"] = "RED"
        base["option_approved"] = False
    if is_bear and verdict_n == "AL":
        base["verdict"] = "RED"
        base["option_approved"] = False
    if model_ready and ml_p < 0.45:
        base["option_approved"] = False
        base["confidence"] = min(base["confidence"], 60)
    if base["verdict"] != "ONAY" or base["confidence"] < 75:
        base["option_approved"] = False
    if model_ready and ml_p < 0.54:
        base["option_approved"] = False
    if model_ready and (mv_raw is not None) and float(mv_raw) < 0.48:
        base["option_approved"] = False
    # GÜVENLİ VARSAYILAN: ML beyni hazır değilse veya enerji skoru yoksa opsiyon ASLA onaylanmaz (Groq tek başına onaylayamaz)
    if (not model_ready) or mv_raw is None:
        base["option_approved"] = False
        if not model_ready:
            base["summary_tr"] = (str(base.get("summary_tr") or "")[:110] + " · ML hazır değil: opsiyon kapalı").strip(" ·")

    return base


def compute_live_scorecard(brain):
    """Canlı işlemlerde giriş anındaki ML tahmini ile gerçek sonucu karşılaştırır (model canlıda da çalışıyor mu?)."""
    preds = [p for p in (_ensure_brain_keys(brain).get("live_preds") or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
    n = len(preds)
    out = {"n": n, "win_rate": None, "hi_conf_n": 0, "hi_conf_wr": None, "lo_conf_wr": None, "live_auc": None, "status": "VERİ BEKLENİYOR"}
    if n == 0:
        return out
    probs = np.array([float(p[0]) for p in preds], dtype=np.float64)
    ys = np.array([float(p[1]) for p in preds], dtype=np.float64)
    out["win_rate"] = round(float(ys.mean()) * 100.0, 1)
    hi = probs >= 0.58
    lo = ~hi
    out["hi_conf_n"] = int(hi.sum())
    if hi.any():
        out["hi_conf_wr"] = round(float(ys[hi].mean()) * 100.0, 1)
    if lo.any():
        out["lo_conf_wr"] = round(float(ys[lo].mean()) * 100.0, 1)
    if n >= 12 and 0 < ys.sum() < n:
        out["live_auc"] = _compute_auc(ys, probs)
    if n < 12:
        out["status"] = f"ISINIYOR ({n}/12 işlem)"
    elif out["live_auc"] is not None and out["live_auc"] >= 0.52:
        out["status"] = "SAĞLAM ✅"
    elif out["live_auc"] is not None and out["live_auc"] < 0.47:
        out["status"] = "ZAYIF ⚠️"
    else:
        out["status"] = "NÖTR 🟡"
    return out


def summarize_brain(brain):
    """Dashboard JSON ve Telegram raporu için kompakt AI Beyin özeti döndürür."""
    b = _ensure_brain_keys(brain)
    ready = brain_is_ready(b)
    w_b = (b.get("bull_model") or {}).get("w") if ready else None
    factor_weights = []
    if w_b:
        factor_weights = sorted(
            [[FEATURE_LABELS_TR.get(FEATURE_NAMES[i], FEATURE_NAMES[i]), round(float(w_b[i]), 3)] for i in range(len(FEATURE_NAMES))],
            key=lambda x: -abs(x[1]),
        )[:8]
    return {
        "version": b.get("version", 8),
        "ready": ready,
        "trained_tr": b.get("trained_tr", ""),
        "n_samples": int(b.get("n_samples") or 0),
        "n_oos": int(b.get("n_oos") or 0),
        "wf_bull_auc": b.get("wf_bull_auc"),
        "wf_bear_auc": b.get("wf_bear_auc"),
        "wf_move_auc": b.get("wf_move_auc"),
        "bull_oos_auc": b.get("bull_oos_auc"),
        "bear_oos_auc": b.get("bear_oos_auc"),
        "move_oos_auc": b.get("move_oos_auc"),
        "bull_base_wr": b.get("bull_base_wr"),
        "bull_top_wr": b.get("bull_top_wr"),
        "bull_base_ret": b.get("bull_base_ret"),
        "bull_top_ret": b.get("bull_top_ret"),
        "move_base_wr": b.get("move_base_wr"),
        "move_top_wr": b.get("move_top_wr"),
        "top_pos_features": list(b.get("top_pos_features") or [])[:4],
        "top_neg_features": list(b.get("top_neg_features") or [])[:3],
        "live_trades_learned": int(b.get("live_trades_learned") or 0),
        "pattern_stats": dict(b.get("pattern_stats") or {}),
        "lessons": list(b.get("lessons") or [])[-8:],
        "recent_debates": list(b.get("recent_debates") or [])[:6],
        "factor_weights": factor_weights,
        "live_scorecard": compute_live_scorecard(b),
        "last_train_status": b.get("last_train_status", ""),
        "trained_ts": int(b.get("trained_ts") or 0),
    }


def build_brain_report(brain):
    s = summarize_brain(brain)
    if not s["ready"]:
        return "🧠 *2027 AI MUM ML BEYNİ*\nHenüz eğitim verisi oluşmadı — bir sonraki taramada otomatik eğitilecek."
    pos_txt = ", ".join(f"{n} (`{w:+.2f}`)" for n, w in s["top_pos_features"]) or "-"
    neg_txt = ", ".join(f"{n} (`{w:+.2f}`)" for n, w in s["top_neg_features"]) or "-"
    ret_line = ""
    if s.get("bull_base_ret") is not None and s.get("bull_top_ret") is not None:
        ret_line = f" | 10g Getiri: `{s['bull_base_ret']:+.2f}%` → `{s['bull_top_ret']:+.2f}%`"
    lines = [
        "🧠 *2027 AI ÖZ-ÖĞRENEN 3-BAŞLI MUM ML BEYNİ (v8)*",
        f"📅 Son Eğitim: `{s['trained_tr']}` (Haftalık otomatik · 4Y geçmiş)",
        f"📊 Örnek: `{s['n_samples']:,}` mum | Görülmemiş Test (OOS): `{s['n_oos']:,}`",
        f"🎯 Yön (Boğa) 3Y WF AUC: `{s['wf_bull_auc']}` | 70/30 OOS AUC: `{s['bull_oos_auc']}`",
        f"📈 Kazanma: Baz `%{s['bull_base_wr']}` → Üst %20 `%{s['bull_top_wr']}`{ret_line}",
        f"⚡ Opsiyon Patlama Enerjisi (≥%12): 3Y WF AUC `{s['wf_move_auc']}` | 70/30 OOS AUC `{s['move_oos_auc']}` (`%{s['move_base_wr']}` → `%{s['move_top_wr']}`)",
        f"🐻 Ayı 3Y WF AUC: `{s['wf_bear_auc']}` | Canlı Ders: `{s['live_trades_learned']}` işlem",
        f"🟢 En Güçlü Faktörler: {pos_txt}",
        f"🔴 En Riskli Faktörler: {neg_txt}",
    ]
    lc = s.get("live_scorecard") or {}
    if lc.get("n"):
        lines.append(
            f"🧪 *Canlı ML Karnesi:* `{lc['status']}` | İşlem: `{lc['n']}` | Kazanma: `%{lc.get('win_rate')}`"
            + (f" | Yüksek Güven (≥%58): `%{lc['hi_conf_wr']}` ({lc['hi_conf_n']})" if lc.get("hi_conf_wr") is not None else "")
            + (f" | Canlı AUC: `{lc['live_auc']}`" if lc.get("live_auc") is not None else "")
        )
    else:
        lines.append("🧪 *Canlı ML Karnesi:* `VERİ BEKLENİYOR` (ilk kapanan işlemlerle dolacak)")
    if s.get("last_train_status"):
        lines.append(f"🛡️ Son Eğitim Durumu: `{s['last_train_status']}`")
    if s["lessons"]:
        lines.append("\n📚 *Son Öğrenilen Dersler:*")
        for ls in s["lessons"][-4:]:
            lines.append(f"• {ls}")
    return "\n".join(lines)


def build_council_report(debates):
    if not debates:
        return "👑 *AI AJAN KONSEYİ*\nHenüz güncel münazara kaydı yok — aktif taramada otomatik oluşur."
    lines = ["👑 *SON AI AJAN KONSEYİ MÜNAZARALARI (Boğa vs Ayı)*\n"]
    for d in debates[:6]:
        ic = "✅" if d.get("verdict") == "ONAY" else "⛔"
        opt_s = " · ⚡OPS-OK" if d.get("option_approved") else ""
        mv_s = f" · Enerji `%{d['ml_move_prob_pct']}`" if d.get("ml_move_prob_pct") is not None else ""
        lines.append(
            f"{ic} *{d.get('symbol')}* (`{d.get('side', 'CALL')}`) — *{d.get('verdict')}* "
            f"(Güven `%{d.get('confidence', '-')}` · ML `%{d.get('ml_prob_pct', '-')}`{mv_s}{opt_s})\n"
            f"   🐂 {d.get('bull_case', '')}\n"
            f"   🐻 {d.get('bear_case', '')}\n"
            f"   👑 _{d.get('summary_tr', '')}_"
        )
    return "\n".join(lines)


def evaluate_system_health(brain, paper_dash=None, scan_meta=None, now=None):
    """6 alt sistemi denetleyen Sağlık Bekçisi ajanı (Yahoo, Groq, ML Beyin, Portföy, Devre Kesici, Canlı Karne)."""
    now_ts = int(now or time.time())
    b = _ensure_brain_keys(brain)
    sm = scan_meta if isinstance(scan_meta, dict) else {}
    pdash = paper_dash if isinstance(paper_dash, dict) else None
    guards = (pdash or {}).get("guards") if isinstance((pdash or {}).get("guards"), dict) else {}

    checks = []
    alerts = []

    def _add(name, level, detail, alert_msg=None):
        checks.append({"name": name, "level": level, "detail": detail})
        if level == "KRİTİK" and alert_msg:
            alerts.append(alert_msg)

    # 1) Veri Akışı (Yahoo/NASDAQ)
    sc_cnt = int(sm.get("scanned_count") or 0)
    if sc_cnt >= 50:
        _add("Veri Akışı (Yahoo)", "OK", f"{sc_cnt} hisse tarandı")
    elif sc_cnt > 0:
        _add("Veri Akışı (Yahoo)", "UYARI", f"Düşük kapsam: {sc_cnt} hisse")
    else:
        _add("Veri Akışı (Yahoo)", "KRİTİK", "0 hisse tarandı (veri kaynağı yanıt vermiyor)", "Yahoo/NASDAQ taraması 0 hisse döndürdü!")

    # 2) Groq AI Ajanları
    groq_key_ok = bool(os.getenv("GROQ_API_KEY", "").strip())
    groq_auth_failed = False
    try:
        try:
            import chart_ai as _ca_h
        except ImportError:
            from src import chart_ai as _ca_h
        groq_auth_failed = bool(getattr(_ca_h, "_GROQ_AUTH_FAILED", False))
    except Exception:
        pass
    ai_news_cnt = int(sm.get("ai_news_cnt") or 0)
    council_ai_cnt = int(sm.get("council_ai_cnt") or 0)
    if groq_auth_failed:
        _add("Groq AI Ajanları", "KRİTİK", "API anahtarı reddedildi (401/403)", "Groq API kimlik doğrulama hatası (401/403)!")
    elif not groq_key_ok:
        _add("Groq AI Ajanları", "UYARI", "GROQ_API_KEY tanımlı değil (kural tabanlı yedek aktif)")
    else:
        _add("Groq AI Ajanları", "OK", f"Aktif (Haber AI: {ai_news_cnt}, Konsey AI: {council_ai_cnt})")

    # 3) 3-Başlı ML Beyin
    ready = brain_is_ready(b)
    tr_ts = int(b.get("trained_ts") or 0)
    age_days = round((now_ts - tr_ts) / 86400.0, 1) if tr_ts > 0 else 999.0
    wf_b = float(b.get("wf_bull_auc") or 0.0)
    mv_a = float(b.get("move_oos_auc") or 0.0)
    last_st = str(b.get("last_train_status") or "").strip()
    if not ready:
        _add(
            "3-Başlı ML Beyin", "KRİTİK",
            "Hazır değil — Güvenli Mod aktif (opsiyon kapalı, hisse yarı boyut)" + (f" [{last_st}]" if last_st else ""),
            "3-Başlı ML Beyin hazır değil! Güvenli Mod devrede: opsiyonlar kapalı.",
        )
    elif wf_b < QUALITY_MIN_WF_BULL_AUC or mv_a < QUALITY_MIN_MOVE_AUC:
        _add("3-Başlı ML Beyin", "UYARI", f"Eşik altı metrik (WF {wf_b:.3f}, Enerji {mv_a:.3f})")
    elif age_days > 14.0:
        _add("3-Başlı ML Beyin", "UYARI", f"Model yaşı {age_days:.1f} gün (yeniden eğitim bekleniyor)")
    else:
        st_note = f" · {last_st}" if last_st.startswith("RED") or last_st.startswith("HATA") else ""
        _add("3-Başlı ML Beyin", "OK", f"WF {wf_b:.3f} · Enerji {mv_a:.3f} · Yaş {age_days:.1f}g{st_note}")

    # 4) Portföy & Durum Kaydı
    if pdash is None:
        _add("Portföy Durumu", "UYARI", "Portföy verisi aktarılmadı")
    elif float(pdash.get("equity") or 0) <= 0:
        _add("Portföy Durumu", "KRİTİK", "Geçersiz net varlık ($0)", "Portföy net varlığı 0$ veya bozuk!")
    else:
        ls = float(pdash.get("last_scan") or 0)
        ls_note = f", son işlem {(now_ts - ls) / 3600.0:.1f}s önce" if ls > 0 else ""
        _add("Portföy Durumu", "OK", f"${float(pdash['equity']):.2f} net ({len(pdash.get('positions') or [])} açık{ls_note})")

    # 5) Devre Kesiciler & Kalkanlar
    active_guards = []
    if guards.get("daily_cb_active"):
        active_guards.append("Günlük -%8 kilit")
    if guards.get("pause_until") and float(guards["pause_until"]) > now_ts:
        active_guards.append("3-Stop 24s soğuma")
    if guards.get("option_pause_until") and float(guards["option_pause_until"]) > now_ts:
        active_guards.append("Opsiyon 3g kilit")
    if guards.get("weekly_half_active"):
        active_guards.append("Haftalık -%10 yarı boyut")
    if active_guards:
        _add("Devre Kesiciler", "UYARI", "Koruma aktif: " + ", ".join(active_guards))
    else:
        consec_o = int(guards.get("consec_opt_losses") or 0)
        _add("Devre Kesiciler", "OK", f"Tüm kalkanlar hazır (ardışık ops. kayıp: {consec_o}/3)")

    # 6) Canlı ML Karnesi
    lc = compute_live_scorecard(b)
    if lc["n"] >= 12 and lc.get("live_auc") is not None and lc["live_auc"] < 0.47:
        _add("Canlı ML Karnesi", "UYARI", f"Düşük canlı isabet (AUC {lc['live_auc']}, {lc['n']} işlem)")
    else:
        wr_s = f", WR %{lc['win_rate']}" if lc.get("win_rate") is not None else ""
        _add("Canlı ML Karnesi", "OK", f"{lc['status']}{wr_s}")

    levels = [c["level"] for c in checks]
    if "KRİTİK" in levels:
        overall = "KRİTİK"
    elif "UYARI" in levels:
        overall = "UYARI"
    else:
        overall = "SAĞLAM"

    score = 100
    for c in checks:
        if c["level"] == "KRİTİK":
            score -= 28
        elif c["level"] == "UYARI":
            score -= 10
    score = max(0, min(100, score))

    return {
        "status": overall,
        "score": score,
        "checked_tr": datetime.fromtimestamp(now_ts, tz=TR_TZ).strftime("%d.%m.%Y %H:%M"),
        "checked_ts": now_ts,
        "checks": checks,
        "alerts": alerts,
    }


def build_health_report(health):
    if not isinstance(health, dict) or not health.get("checks"):
        return "🩺 *SİSTEM SAĞLIK BEKÇİSİ*\nHenüz güncel sağlık raporu oluşmadı — bir sonraki taramada doldurulur."
    st = health.get("status", "UYARI")
    st_ic = "🟢" if st == "SAĞLAM" else ("🔴" if st == "KRİTİK" else "🟡")
    lines = [
        f"🩺 *SİSTEM SAĞLIK BEKÇİSİ — {st_ic} {st} ({health.get('score', 0)}/100)*",
        f"🕒 Kontrol: `{health.get('checked_tr', '-')}`\n",
    ]
    for c in health.get("checks", []):
        lvl = c.get("level", "OK")
        ic = "✅" if lvl == "OK" else ("🚨" if lvl == "KRİTİK" else "⚠️")
        lines.append(f"{ic} *{c.get('name')}* — `{c.get('detail', '')}`")
    if health.get("alerts"):
        lines.append("\n🚨 *Aktif Kritik Uyarılar:*")
        for a in health["alerts"]:
            lines.append(f"• {a}")
    return "\n".join(lines)
