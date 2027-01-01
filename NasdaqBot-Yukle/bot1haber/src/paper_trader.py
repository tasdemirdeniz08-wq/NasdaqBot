"""
Sanal (Paper) Portföy Motoru
- Gerçek para kullanmaz. 1000$ sanal sermaye ile tarama sonuçlarına göre otomatik al-sat simülasyonu yapar.
- Giriş: Tek temiz emir (%100). Çıkış: Sıkı stop-loss, komisyon üstü kâr kilidi, TP1 + izleyen stop, zaman stopu.
- Gerçekçilik: komisyon ($1.50/emir) + kayma (slippage), BIST için USD/TRY çevrimi, sadece anlık fiyatla dolum (ileriye bakma yok).
- Durum bir JSON dosyasında tutulur, bilgisayar/bulut yeniden başlasa da kaldığı yerden devam eder.
"""
import os
import json
import time
import threading
from datetime import datetime, timezone

# ---------------- AYARLAR (2027 v8 AI AJAN KONSEYİ + ÖZ-ÖĞRENEN MUM ML BEYNİ) ----------------
INITIAL_CAPITAL = float(os.getenv("PAPER_CAPITAL", "1000"))
RESET_KEY = os.getenv("PAPER_RESET_KEY", "2027-01-01-1000-v8-ai-council")
PAPER_STRATEGY = os.getenv("PAPER_STRATEGY", "hybrid").strip().lower()
HYBRID_CORE_FRAC = float(os.getenv("HYBRID_CORE_FRAC", "0.50"))  # %50 5Y kanıtlı Core ETF + %50 Trend Lider Hisseler & Konsey Opsiyon
CORE_TOP_K = int(os.getenv("CORE_TOP_K", "2"))
CORE_REBALANCE_DAYS = int(os.getenv("CORE_REBALANCE_DAYS", "30"))
CORE_WEEKLY_CHECK_DAYS = int(os.getenv("CORE_WEEKLY_CHECK_DAYS", "7"))
ALLOW_OPTIONS = os.getenv("PAPER_ALLOW_OPTIONS", "1") == "1"  # Derin Konsey (ONAY + Güven>=75) + Mum ML (>=%56) + AL/VETO haberli opsiyon
ALLOW_PUT_OPTIONS = os.getenv("PAPER_ALLOW_PUTS", "1") == "1"  # ALLOW_OPTIONS=1 olduğunda Konsey onaylı haber/kırılım PUT aktif
NEWS_GATE_ENABLED = os.getenv("PAPER_NEWS_GATE", "1") == "1"
NEWS_STRICT_OPTIONS = os.getenv("PAPER_NEWS_STRICT_OPTIONS", "1") == "1"
NEWS_STRICT_STOCKS = os.getenv("PAPER_NEWS_STRICT_STOCKS", "1") == "1"
OPTION_CALL_MAX_CHG_PCT = float(os.getenv("PAPER_CALL_MAX_CHG_PCT", "14.0"))
POST_ENTRY_VETO_EXIT = os.getenv("PAPER_POST_ENTRY_VETO_EXIT", "1") == "1"
MIN_SCORE = int(os.getenv("PAPER_MIN_SCORE", "82"))          # A/A+ kaliteli (82+) ve Konsey/ML destekli sinyaller
MAX_OPEN = int(os.getenv("PAPER_MAX_POSITIONS", "5"))        # 3 odaklı swing hisse + max 2 derin konsey opsiyon
MAX_STOCK_SLOTS = int(os.getenv("PAPER_MAX_STOCK_SLOTS", "3"))  # 3Y backtest onaylı: 3 odaklı slot (düşük komisyon + güçlü getiri)
MAX_OPTION_SLOTS = int(os.getenv("PAPER_MAX_OPTION_SLOTS", "2"))
MAX_PER_CATEGORY = int(os.getenv("PAPER_MAX_PER_CATEGORY", "5"))
MAX_PER_SECTOR = int(os.getenv("PAPER_MAX_PER_SECTOR", "2")) # Aynı sektörden en fazla 2 pozisyon
RISK_PER_TRADE = float(os.getenv("PAPER_RISK_PER_TRADE", "0.025"))  # İşlem başına %2.5 özsermaye riski
MAX_POSITION_FRAC = float(os.getenv("PAPER_MAX_POS_FRAC", "0.26"))  # Tek pozisyon en fazla sermayenin %26'sı
MAX_EXPOSURE_FRAC = float(os.getenv("PAPER_MAX_EXPOSURE", "1.00"))  # Rejim ölçeğiyle dinamik toplam maruziyet
COMMISSION_PER_ORDER = float(os.getenv("PAPER_COMMISSION_USD", "1.50"))  # Hisse alış/satış başına komisyon ($1.50)
OPTION_COMMISSION_PER_CONTRACT = float(os.getenv("PAPER_OPTION_COMM_USD", "1.00"))  # Opsiyon kontrat başı komisyon ($1.00)
OPTION_MAX_USD = float(os.getenv("PAPER_OPTION_MAX_USD", "190.0"))       # Tek opsiyon girişi üst sınırı (risk kontrollü)
OPTION_MAX_LOSS_FRAC = float(os.getenv("PAPER_OPTION_MAX_LOSS", "0.35")) # Opsiyon felaket tabanı (-%35)
OPT_OPEN_GRACE_NY_END = int(os.getenv("PAPER_OPT_OPEN_GRACE_MIN", "580")) # 09:40 ET (17:40 TR) öncesi bayat açılış kotasyonunda opsiyon çıkışı yapma
OPT_MIN_HOLD_HARD_FLOOR_SEC = int(os.getenv("PAPER_OPT_MIN_HOLD_FLOOR_SEC", "1800")) # İlk 30 dk spread gürültüsünde prim taban stopu tetikleme
OPTION_TP_FRAC = float(os.getenv("PAPER_OPTION_TP", "0.80"))             # Opsiyon ilk kâr kilidi/kısmi al eşiği (+%80; sonrası tavansız izleyen stop!)
OPTION_SLIP = float(os.getenv("PAPER_OPTION_SLIP", "0.015"))             # Canlı bid yoksa %1.5 opsiyon spread kesintisi
OPTION_MIN_DTE_EXIT = int(os.getenv("PAPER_OPTION_MIN_DTE", "2"))        # Son 2 günde theta/pin riskine girmeden kapat (7-21 DTE Turbo uyumlu)
FEE = float(os.getenv("PAPER_FEE_RATE", "0.0005"))           # %0.05 borsa/SEC kesintisi
SLIP = float(os.getenv("PAPER_SLIP_RATE", "0.0007"))         # %0.07 ana seans spread/kayma
SLIP_EXTENDED = float(os.getenv("PAPER_SLIP_EXTENDED", "0.0030"))  # %0.30 Pre/After-Hours gerçekçi spread
_active_slip = SLIP
# Kontrollü Haberli Erken Roket Slotu (varsayılan kapalı — $130 bilette $3 komisyon = %2.4 yük)
ROCKET_SLOT_ENABLED = os.getenv("PAPER_ROCKET_SLOT", "0") == "1"
ROCKET_MAX_SLOTS = int(os.getenv("PAPER_ROCKET_MAX_SLOTS", "1"))
ROCKET_MAX_USD = float(os.getenv("PAPER_ROCKET_MAX_USD", "130.0"))
ROCKET_MIN_USD = float(os.getenv("PAPER_ROCKET_MIN_USD", "95.0"))
# Pre-Market Gap & Scalp Slotu (15:00-17:15 TR, AL haberli veya $5M+ kurumsal akış +%10..+%55, -%6 stop, -%4 izleyen, 17:25 TR otomatik kapanış)
PREMARKET_SCALP_ENABLED = os.getenv("PAPER_PM_SCALP", "1") == "1"
PREMARKET_SCALP_MAX_SLOTS = int(os.getenv("PAPER_PM_SCALP_SLOTS", "1"))
PREMARKET_SCALP_MAX_USD = float(os.getenv("PAPER_PM_SCALP_MAX_USD", "180.0"))
PREMARKET_SCALP_MIN_USD = float(os.getenv("PAPER_PM_SCALP_MIN_USD", "120.0"))
PREMARKET_MIN_CHG_PCT = float(os.getenv("PAPER_PM_MIN_CHG", "10.0"))
PREMARKET_MAX_CHG_PCT = float(os.getenv("PAPER_PM_MAX_CHG", "55.0"))
PREMARKET_EXIT_NY_MIN = int(os.getenv("PAPER_PM_EXIT_NY_MIN", "565"))  # 09:25 ET = 17:25 TR
# Backtest onaylı swing stop (-%7.0 .. -%10.0) ve nefes alan izleyen stop (-%11.5)
MAX_STOP_FRAC = float(os.getenv("PAPER_MAX_STOP_FRAC", "0.105"))
TIER_SPLIT = (1.00,)             # Tek temiz anlık giriş (emir bölüp 3x komisyon ödememek için)
PEAK_TRAIL_PCT = float(os.getenv("PAPER_PEAK_TRAIL", "0.115"))  # +%12 kâr sonrası zirveden -%11.5 izleyen stop
PLAN_TTL_CRYPTO = 1 * 86400
PLAN_TTL_DEFAULT = 1 * 86400     # 24 saatte dolmayan bekleyen planlar iptal edilip nakit serbest kalır
MAX_HOLD = int(os.getenv("PAPER_MAX_HOLD_DAYS", "18")) * 86400  # 18 gün yürümeyen yatay hisseyi temizle
ROCKET_MAX_HOLD = int(os.getenv("PAPER_ROCKET_MAX_HOLD_HOURS", "48")) * 3600  # 48s içinde +%5 yapamayan roketi kapat
COOLDOWN_AFTER_CLOSE = 24 * 3600
DAILY_MAX_LOSS_FRAC = float(os.getenv("PAPER_DAILY_MAX_LOSS", "0.08"))  # Günlük -%8 zarar devre kesici
WEEKLY_DD_HALF_FRAC = float(os.getenv("PAPER_WEEKLY_DD_HALF", "0.10"))  # Haftalık -%10 düşüşte pozisyon boyutu yarıya iner
OPTION_CONSEC_LOSS_LIMIT = int(os.getenv("PAPER_OPT_CONSEC_LIMIT", "3"))  # 3 ardışık opsiyon zarar -> 3 gün opsiyon kilidi
OPTION_PAUSE_SEC = int(os.getenv("PAPER_OPT_PAUSE_DAYS", "3")) * 86400
TRAIL_TRIGGER_PCT = float(os.getenv("PAPER_TRAIL_TRIGGER", "0.080"))    # +%8.0 kârda komisyon üstü başabaş kilidi devreye girer
TRAIL_LOCK_PCT = float(os.getenv("PAPER_TRAIL_LOCK", "0.015"))          # Stop en az +%1.5 net artıya kilitlenir
ROTATE_ENABLED = os.getenv("PAPER_ROTATE_ENABLED", "0") == "1"  # Canlıda 0/6 zarar yazdığı için varsayılan kapalı
ROTATE_MIN_HOLD_SEC = 72 * 3600  # En az 3 gün (72s) yerinde sayan hisse sıcak fırsata yer açabilir
MAX_CURVE_POINTS = 4000
SUMMARY_HOUR_UTC = 18         # Günlük özet: 21:00 (TR saati)

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.getenv("PAPER_STATE_FILE", os.path.join(_BASE, "data", "paper_state.json"))
_lock = threading.RLock()

_fx_cache = {"v": None, "ts": 0}


# ---------------- DURUM ----------------
def _new_state():
    now = time.time()
    return {
        "version": 1,
        "reset_key": RESET_KEY,
        "strategy": PAPER_STRATEGY,
        "initial": INITIAL_CAPITAL,
        "cash": INITIAL_CAPITAL,
        "created": now,
        "last_scan": 0,
        "last_core_rebalance": 0,
        "last_core_weekly_check": 0,
        "fx": None,
        "plans": [],
        "positions": [],
        "closed": [],
        "cooldown": {},
        "equity_curve": [],
        "start_prices": {},
        "last_prices": {},
        "log": [],
        "last_summary_date": "",
        "last_weekly_key": "",
        "total_commissions_usd": 0.0,
        "day_start_date": "",
        "day_start_equity": INITIAL_CAPITAL,
        "circuit_breaker_date": "",
        "consec_stops": 0,
        "pause_until": 0,
        "consec_opt_losses": 0,
        "option_pause_until": 0,
        "week_start_key": "",
        "week_start_equity": INITIAL_CAPITAL,
        "weekly_half_size_key": "",
        "ai_brain": _default_ai_brain(),
        "seq": 0,
    }


def _default_ai_brain():
    try:
        try:
            import ai_council
        except ImportError:
            from src import ai_council
        return ai_council.default_brain()
    except Exception:
        return {"version": 8, "trained_ts": 0, "lessons": [], "pattern_stats": {}, "live_trades_learned": 0, "recent_debates": []}


def get_ai_brain():
    with _lock:
        st = load_state()
        b = st.get("ai_brain")
        return b if isinstance(b, dict) else _default_ai_brain()


def update_ai_brain(brain_dict):
    if not isinstance(brain_dict, dict):
        return
    with _lock:
        st = load_state()
        st["ai_brain"] = brain_dict
        save_state(st)


def load_state():
    with _lock:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
            if not isinstance(st, dict) or st.get("reset_key") != RESET_KEY:
                fresh = _new_state()
                _log(fresh, f"TEMİZ BAŞLANGIÇ ({RESET_KEY}): {INITIAL_CAPITAL:.0f}$ bakiye ile sıfırlandı")
                return fresh
            base = _new_state()
            for k, v in base.items():
                st.setdefault(k, v)
            return st
        except Exception:
            fresh = _new_state()
            _log(fresh, f"TEMİZ BAŞLANGIÇ ({RESET_KEY}): {INITIAL_CAPITAL:.0f}$ bakiye ile sıfırlandı")
            return fresh


def save_state(st):
    with _lock:
        d = os.path.dirname(STATE_FILE)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)


# ---------------- YARDIMCILAR ----------------
def _get_fx(st):
    """USD/TRY kuru (30 dk önbellek). Alınamazsa son bilinen değer kullanılır."""
    now = time.time()
    if _fx_cache["v"] and now - _fx_cache["ts"] < 1800:
        return _fx_cache["v"]
    try:
        import yfinance as yf
        df = yf.download("USDTRY=X", period="5d", interval="1d", progress=False, auto_adjust=False, threads=False)
        if df is not None and not df.empty:
            col = df["Close"]
            if hasattr(col, "columns"):
                col = col.iloc[:, 0]
            v = float(col.dropna().iloc[-1])
            if v > 1:
                _fx_cache["v"] = v
                _fx_cache["ts"] = now
                return v
    except Exception:
        pass
    return st.get("fx") or _fx_cache["v"]


def _to_local(usd, cur, fx):
    return usd * fx if cur == "₺" else usd


def _to_usd(local, cur, fx):
    return local / fx if cur == "₺" else local


def _log(st, text):
    st["log"].append([int(time.time()), text])
    st["log"] = st["log"][-300:]


def _pos_value_usd(pos, price, fx):
    mult = float(pos.get("multiplier", 1) or 1)
    return _to_usd(pos["qty"] * mult * price, pos["currency"], fx or 1)


def _equity(st, fx):
    total = st["cash"]
    for p in st["plans"]:
        total += p["reserved"]
    for pos in st["positions"]:
        price = st["last_prices"].get(pos["symbol"], pos.get("avg_entry", 0))
        total += _pos_value_usd(pos, price, fx)
    return total


def _fmt(v, cur):
    if v is None:
        return "-"
    n = float(v)
    s = f"{n:,.2f}" if n >= 100 else (f"{n:,.3f}" if n >= 1 else f"{n:.5f}")
    return f"{cur}{s}"


def _release_plan(st, plan):
    st["cash"] += plan["reserved"]
    plan["reserved"] = 0.0
    st["plans"] = [p for p in st["plans"] if p["id"] != plan["id"]]


def _cancel_plan_for_symbol(st, symbol):
    for p in list(st["plans"]):
        if p["symbol"] == symbol:
            _release_plan(st, p)


def _find_pos(st, symbol):
    for pos in st["positions"]:
        if pos["symbol"] == symbol:
            return pos
    return None


# ---------------- ALIŞ / SATIŞ ----------------
def _sell(st, pos, qty, price, fx, is_bid=False):
    qty = min(qty, pos["qty"])
    if qty <= 0:
        return 0.0
    mult = float(pos.get("multiplier", 1) or 1)
    if pos.get("is_option"):
        sell_price = price if is_bid else price * (1.0 - OPTION_SLIP)
        gross_usd = _to_usd(qty * mult * sell_price, pos["currency"], fx)
        fee_usd = gross_usd * FEE
        comm_usd = min(OPTION_COMMISSION_PER_CONTRACT * qty, gross_usd * 0.25)
    else:
        sell_price = price * (1 - _active_slip)
        gross_usd = _to_usd(qty * mult * sell_price, pos["currency"], fx)
        fee_usd = gross_usd * FEE
        comm_usd = min(COMMISSION_PER_ORDER, gross_usd * 0.25)
    net_usd = max(0.0, gross_usd - fee_usd - comm_usd)
    total_cost_fee = fee_usd + comm_usd
    pos["proceeds_usd"] += net_usd
    pos["commissions_usd"] = pos.get("commissions_usd", 0.0) + total_cost_fee
    st["total_commissions_usd"] = round(st.get("total_commissions_usd", 0.0) + total_cost_fee, 4)
    pos["qty"] -= qty
    st["cash"] += net_usd
    return net_usd


def _close_position(st, pos, price, fx, reason, now, events, is_bid=False):
    if pos["qty"] > 1e-12:
        _sell(st, pos, pos["qty"], price, fx, is_bid=is_bid)
    cur = pos["currency"]
    invested = pos["invested_usd"]
    pnl = pos["proceeds_usd"] - invested
    pnl_pct = (pnl / invested * 100.0) if invested > 0 else 0.0
    avg = pos["avg_entry"]
    if pos.get("is_option"):
        risk_usd = max(invested * 0.35, 1e-9)
    else:
        risk_frac = max((avg - pos["stop0"]) / avg, 1e-9) if avg > 0 else 1e-9
        risk_usd = invested * risk_frac
    r_mult = pnl / risk_usd if risk_usd > 0 else 0.0
    closed_entry = {
        "id": pos["id"], "symbol": pos["symbol"], "short": pos["short"],
        "category": pos["category"], "currency": cur, "score": pos["score"],
        "opened": pos["opened"], "closed": int(now),
        "hold_hours": round((now - pos["opened"]) / 3600.0, 1),
        "avg_entry": pos["avg_entry"], "exit_price": price,
        "invested_usd": round(invested, 2), "pnl_usd": round(pnl, 2),
        "pnl_pct": round(pnl_pct, 2), "r": round(r_mult, 2),
        "reason": reason, "tp_hit": pos["tp_hit"],
        "tags": pos.get("tags", []),
        "ml_prob_pct": pos.get("ml_prob_pct"),
        "council_confidence": pos.get("council_confidence"),
    }
    st["closed"].append(closed_entry)
    try:
        try:
            import ai_council
        except ImportError:
            from src import ai_council
        st["ai_brain"] = ai_council.record_trade_reflection(st.get("ai_brain"), closed_entry, pos)
    except Exception:
        pass
    st["positions"] = [p for p in st["positions"] if p["id"] != pos["id"]]
    _cancel_plan_for_symbol(st, pos["symbol"])
    st["cooldown"][pos["symbol"]] = now
    if pos.get("underlying"):
        st["cooldown"][pos["underlying"]] = now
    # 3 Üst Üste Stop-Loss = 24 Saat Soğuma Modu (yalnızca gerçek zarar stopları sayılır; kâr kilidi/izleyen stop hariç)
    r_up = str(reason).upper()
    is_real_stop = (
        ("STOP-LOSS" in r_up or "RİSK TABANI" in r_up)
        and ("KÂR KİLİDİ" not in r_up and "İZLEYEN" not in r_up and "BAŞABAŞ" not in r_up)
    )
    if pos.get("is_option"):
        if pnl < 0:
            st["consec_opt_losses"] = int(st.get("consec_opt_losses", 0)) + 1
            if st["consec_opt_losses"] >= OPTION_CONSEC_LOSS_LIMIT:
                st["option_pause_until"] = int(now + OPTION_PAUSE_SEC)
                st["consec_opt_losses"] = 0
                events.append(
                    f"🧊 *3 ARDIŞIK OPSİYON ZARARI — OPSİYONLAR {OPTION_PAUSE_SEC // 86400} GÜN KİLİTLENDİ*\n"
                    f"Koruma devrede: yeni CALL/PUT opsiyonu açılmayacak, hisse motoru çalışmaya devam eder."
                )
                _log(st, f"OPSİYON KİLİDİ (3 ardışık zarar, {OPTION_PAUSE_SEC // 86400}g)")
        elif pnl > 0:
            st["consec_opt_losses"] = 0
    if pnl < 0 and is_real_stop:
        st["consec_stops"] = int(st.get("consec_stops", 0)) + 1
        if st["consec_stops"] >= 3:
            st["pause_until"] = int(now + 86400)
            st["consec_stops"] = 0
            events.append("🧊 *3 ÜST ÜSTE STOP — 24 SAAT SOĞUMA MODU AKTİF*\nPiyasa testere modunda; yeni alımlar 24 saat durduruldu (mevcut stop/TP takibi sürer).")
            _log(st, "SOĞUMA MODU (3 üst üste stop, 24s)")
    elif pnl > 0:
        st["consec_stops"] = 0
    icon = "✅" if pnl >= 0 else "🔻"
    comm = pos.get("commissions_usd", 0.0)
    msg = (f"{icon} *SANAL KAPANIŞ — {pos['short']}* ({reason})\n"
           f"Çıkış: `{_fmt(price, cur)}` | Ort. giriş: `{_fmt(avg, cur)}`\n"
           f"Net K/Z: `{pnl:+.2f}$` ({pnl_pct:+.2f}%) | 💸 Komisyon: `-{comm:.2f}$` | {r_mult:+.2f}R")
    events.append(msg)
    _log(st, f"KAPANIŞ {pos['short']} {reason} {pnl:+.2f}$ (kom -{comm:.2f}$)")


# ---------------- ANA MANTIK ----------------
def _manage_option_position(st, pos, prices, fx, now, events, option_quotes=None):
    """Opsiyon pozisyonlarını dayanak hisse -%8/-%10 stopu, açılış kotasyon koruması, DTE koruma ve opsiyon izleyen kâr kilidiyle yönetir."""
    # 00) Açılışın ilk 10 dakikasında (09:30-09:40 ET / 17:30-17:40 TR) Yahoo opsiyon zinciri bayat bid (0.01) dönebilir; çıkışı beklet
    try:
        from zoneinfo import ZoneInfo
        _ny_now = datetime.fromtimestamp(now, tz=ZoneInfo("America/New_York"))
        _ny_mins = _ny_now.hour * 60 + _ny_now.minute
        if 570 <= _ny_mins < OPT_OPEN_GRACE_NY_END:
            return
    except Exception:
        pass

    u_sym = pos.get("underlying", "")
    u_s = prices.get(u_sym)
    u_px = u_s["price"] if u_s else st["last_prices"].get(u_sym)
    oq = (option_quotes or {}).get(pos["symbol"])
    avg_e_opt = float(pos.get("avg_entry") or 0)
    has_bid = bool(oq and oq.get("bid", 0) > 0)
    bid_v = float(oq.get("bid") or 0) if oq else 0.0
    ask_v = float(oq.get("ask") or 0) if oq else 0.0
    blown_spread = bool(has_bid and ask_v > 0 and ((ask_v - bid_v) / ask_v) > 0.35)
    stale_zero_bid = bool(has_bid and bid_v <= 0.02 and avg_e_opt >= 0.30)
    bad_quote = blown_spread or stale_zero_bid

    if oq and not bad_quote:
        mark_px = oq["mid"] if oq.get("mid", 0) > 0 else oq.get("last", 0)
        if mark_px > 0:
            st["last_prices"][pos["symbol"]] = mark_px
    mark_px = st["last_prices"].get(pos["symbol"], pos["avg_entry"])
    exit_px = float(bid_v) if (has_bid and not bad_quote) else float(mark_px)
    pos["peak_price"] = max(pos.get("peak_price", mark_px), mark_px)
    side = pos.get("side", "CALL")
    hold_sec = max(0.0, float(now) - float(pos.get("opened") or now))

    try:
        if oq and oq.get("dte") is not None:
            dte = int(oq["dte"])
        else:
            dte = (datetime.strptime(str(pos["expiry"])[:10], "%Y-%m-%d").date() - datetime.fromtimestamp(now, tz=timezone.utc).date()).days
    except Exception:
        dte = 30

    # 0) Pozisyon açıkken gelen kritik ters haberde erken çıkış (CALL -> veto; PUT -> güçlü pozitif katalizör)
    if POST_ENTRY_VETO_EXIT and side == "CALL" and u_s and bool(u_s.get("news_veto")) and int(u_s.get("news_strength") or 0) <= -9:
        n_rsn = str(u_s.get("news_reason") or "Kırmızı bayrak haber")[:45]
        _close_position(st, pos, exit_px, fx, f"🚨 ACİL HABER VETO ÇIKIŞI ({n_rsn})", now, events, is_bid=has_bid)
        return
    if POST_ENTRY_VETO_EXIT and side == "PUT" and u_s and str(u_s.get("news_verdict") or "").upper() == "AL" and int(u_s.get("news_strength") or 0) >= 8:
        n_rsn = str(u_s.get("news_reason") or "Pozitif haber dönüşü")[:45]
        _close_position(st, pos, exit_px, fx, f"🚨 ACİL POZİTİF HABER ÇIKIŞI (PUT: {n_rsn})", now, events, is_bid=has_bid)
        return

    # 1) Dayanak hisse -%8/-%10 stopu
    u_stop = float(pos.get("underlying_stop") or 0)
    if u_px and u_stop > 0:
        stopped = (side == "CALL" and u_px <= u_stop) or (side == "PUT" and u_px >= u_stop)
        if stopped:
            _close_position(st, pos, exit_px, fx, f"🛑 DAYANAK STOP-LOSS ({side})", now, events, is_bid=has_bid)
            return

    # 1b) Opsiyon sert risk tabanı (ilk 10 dk spread toleransı + bozuk/bayat bid koruması)
    if (
        avg_e_opt > 0
        and (not bad_quote)
        and hold_sec >= OPT_MIN_HOLD_HARD_FLOOR_SEC
        and exit_px <= avg_e_opt * (1.0 - OPTION_MAX_LOSS_FRAC)
    ):
        _close_position(st, pos, exit_px, fx, f"🛡️ OPSİYON RİSK TABANI (-%{int(OPTION_MAX_LOSS_FRAC*100)})", now, events, is_bid=has_bid)
        return

    # 2) Vade koruma (son 2 günde theta/pin riski) + yatay theta çürümesi koruması
    if dte <= OPTION_MIN_DTE_EXIT:
        _close_position(st, pos, exit_px, fx, f"⌛ OPSİYON VADE KORUMASI ({dte}g)", now, events, is_bid=has_bid)
        return
    if avg_e_opt > 0 and (not bad_quote) and hold_sec >= 5 * 86400 and dte <= 7 and exit_px <= avg_e_opt * 0.90:
        _close_position(st, pos, exit_px, fx, f"⌛ OPSİYON THETA KORUMASI ({dte}g)", now, events, is_bid=has_bid)
        return

    # 2b) Opsiyon Süper Hedef (+%350) & +%80 Kâr Kilidi (tavansız koşucu koruma)
    if avg_e_opt > 0 and exit_px >= avg_e_opt * 4.50:
        _close_position(st, pos, exit_px, fx, "🎯 OPSİYON SÜPER HEDEF (+%350)", now, events, is_bid=has_bid)
        return

    if avg_e_opt > 0 and pos.get("tp_hit", 0) == 0 and exit_px >= avg_e_opt * (1.0 + OPTION_TP_FRAC):
        pos["tp_hit"] = 1
        if pos["qty"] >= 2:
            half_q = float(int(pos["qty"] // 2))
            usd = _sell(st, pos, half_q, exit_px, fx, is_bid=has_bid)
            new_tr = max(float(pos.get("opt_trail_stop") or 0), avg_e_opt * 1.50, pos["peak_price"] * 0.84)
            pos["opt_trail_stop"] = round(new_tr, 4)
            pos["underlying_stop"] = float(pos.get("underlying_entry") or u_stop)
            events.append(
                f"🎯 *OPSİYON KISMİ KÂR AL (+%{int(OPTION_TP_FRAC*100)}, {int(half_q)}x) — {pos['short']}*\n"
                f"Fiyat: `${exit_px:.2f}` | Satılan: `{usd:.2f}$` | Kalan kontrat tavansız izleyen stop: `${pos['opt_trail_stop']:.2f}`"
            )
            _log(st, f"OPSİYON KISMİ +{int(OPTION_TP_FRAC*100)}% {pos['short']} {int(half_q)}x @ {exit_px:.2f}")
            if pos["qty"] <= 1e-12:
                _close_position(st, pos, exit_px, fx, "🎯 OPSİYON HEDEF KÂR AL", now, events, is_bid=has_bid)
                return
        else:
            new_tr = max(float(pos.get("opt_trail_stop") or 0), avg_e_opt * 1.55, pos["peak_price"] * 0.84)
            pos["opt_trail_stop"] = round(new_tr, 4)
            events.append(
                f"🔒 *OPSİYON KÂR KİLİDİ (+%{int(OPTION_TP_FRAC*100)} → +%55 KİLİTLİ) — {pos['short']}*\n"
                f"Anlık: `${exit_px:.2f}` | Tavansız İzleyen Stop: `${pos['opt_trail_stop']:.2f}`"
            )
            _log(st, f"OPSİYON KİLİDİ (+55%) {pos['short']} trail -> {pos['opt_trail_stop']:.2f}")

    # 3) Opsiyon dinamik izleyen kâr kilidi (+%35 -> +%80 -> +%150+ tavansız takip; bozuk bid'de tetikleme)
    opt_trail = float(pos.get("opt_trail_stop") or 0)
    if opt_trail > 0 and (not bad_quote) and mark_px <= opt_trail:
        _close_position(st, pos, exit_px, fx, "🎯 OPSİYON İZLEYEN KÂR AL", now, events, is_bid=has_bid)
        return

    opt_gain = (mark_px / avg_e_opt - 1.0) if avg_e_opt > 0 else 0.0
    if opt_gain >= 1.50:
        new_tr = pos["peak_price"] * 0.87
        if new_tr > opt_trail:
            pos["opt_trail_stop"] = round(new_tr, 4)
    elif opt_gain >= OPTION_TP_FRAC:
        new_tr = max(avg_e_opt * 1.55, pos["peak_price"] * 0.84)
        if new_tr > opt_trail:
            pos["opt_trail_stop"] = round(new_tr, 4)
    elif opt_gain >= 0.60:
        new_tr = max(avg_e_opt * 1.38, pos["peak_price"] * 0.82)
        if new_tr > opt_trail:
            pos["opt_trail_stop"] = round(new_tr, 4)
    elif opt_gain >= 0.35:
        new_tr = max(avg_e_opt * 1.15, pos["peak_price"] * 0.80)
        if new_tr > opt_trail:
            pos["opt_trail_stop"] = round(new_tr, 4)
    elif opt_gain >= 0.25:
        new_tr = max(avg_e_opt * 1.05, pos["peak_price"] * 0.80)
        if new_tr > opt_trail:
            pos["opt_trail_stop"] = round(new_tr, 4)

    # 4) Dayanak TP1 hedefi gerçekleşince kısmi satış + dayanak başabaş
    u_tp1 = float(pos.get("underlying_tp1") or 0)
    tp_hit_u = u_px and u_tp1 > 0 and ((side == "CALL" and u_px >= u_tp1) or (side == "PUT" and u_px <= u_tp1))
    if tp_hit_u and pos.get("tp_hit", 0) == 0:
        pos["tp_hit"] = 1
        if pos["qty"] >= 2:
            half_q = float(int(pos["qty"] // 2))
            usd = _sell(st, pos, half_q, exit_px, fx, is_bid=has_bid)
            pos["underlying_stop"] = float(pos.get("underlying_entry") or u_stop)
            events.append(
                f"🎯 *OPSİYON KÂR AL TP1 ({int(half_q)} kontrat) — {pos['short']}*\n"
                f"Fiyat: `${exit_px:.2f}` | Satılan: `{usd:.2f}$` | Dayanak Stop → Başabaş (`${pos['underlying_stop']:.2f}`)"
            )
            _log(st, f"OPSİYON TP1 {pos['short']} {int(half_q)}x @ {exit_px:.2f}")
        new_tr = max(float(pos.get("opt_trail_stop") or 0), pos["peak_price"] * 0.85)
        pos["opt_trail_stop"] = round(new_tr, 4)


def _manage_positions(st, prices, fx, now, events, allow_new_entries=True, option_quotes=None, extended_hours=False):
    for pos in list(st["positions"]):
        if pos.get("is_option"):
            if extended_hours:
                continue
            _manage_option_position(st, pos, prices, fx, now, events, option_quotes=option_quotes)
            continue

        s = prices.get(pos["symbol"])
        if not s:
            continue
        p = s["price"]
        cur = pos["currency"]

        # Core ETF pozisyonları sıkı gün içi stopla boğulmaz; çıkışlar Haftalık SMA150 ve Aylık Rotasyon ile yönetilir
        if pos.get("is_core_etf"):
            pos["peak_price"] = max(pos.get("peak_price", p), p)
            continue

        # 0) Pozisyon açıkken gelen kritik kırmızı bayrak veya net UZAK_DUR haber dönüşünde erken koruma çıkışı
        _nv_now = str(s.get("news_verdict") or "").upper()
        _ns_now = int(s.get("news_strength") or 0)
        if POST_ENTRY_VETO_EXIT and ((bool(s.get("news_veto")) and _ns_now <= -9) or (_nv_now == "UZAK_DUR" and _ns_now <= -6)):
            n_rsn = str(s.get("news_reason") or "Negatif haber dönüşü")[:45]
            _close_position(st, pos, p, fx, f"🚨 ACİL HABER VETO ÇIKIŞI ({n_rsn})", now, events)
            continue

        # 0b) Pre-Market Scalp pozisyonu açılış çalkantısı öncesi (09:25 ET = 17:25 TR) veya sonraki güne kalırsa otomatik kapatılır
        is_pm = bool(pos.get("is_premarket_scalp"))
        if is_pm:
            try:
                from zoneinfo import ZoneInfo
                _ny_tz = ZoneInfo("America/New_York")
                _ny_now = datetime.fromtimestamp(now, tz=_ny_tz)
                _ny_open = datetime.fromtimestamp(float(pos.get("opened") or now), tz=_ny_tz)
                _ny_mins = _ny_now.hour * 60 + _ny_now.minute
                if _ny_mins >= PREMARKET_EXIT_NY_MIN or _ny_now.date() > _ny_open.date():
                    _close_position(st, pos, p, fx, "⏰ PRE-MARKET AÇILIŞ ÖNCESİ ÇIKIŞ (17:25 TR)", now, events)
                    continue
            except Exception:
                pass

        # 1) Stop (Pre/After-Hours'ta regular swing hisselerde %0.5 fitil tamponu)
        stop_trig = pos["stop"] * (0.995 if (extended_hours and not is_pm) else 1.0)
        if p <= stop_trig:
            if pos.get("tp_hit", 0) >= 2:
                reason = "İZLEYEN STOP"
            elif pos.get("tp_hit", 0) == 1:
                reason = "TP1 SONRASI İZLEYEN STOP"
            elif pos.get("profit_locked"):
                reason = "KÂR KİLİDİ STOP"
            else:
                reason = "STOP-LOSS"
            _close_position(st, pos, p, fx, reason, now, events)
            continue

        # 2) Zaman stopu (sadece yatay/zararda kalan işlemlerde; kârdaki trendi kesme!)
        avg_e = pos.get("avg_entry", 0)
        is_rkt = bool(pos.get("is_rocket"))
        if is_rkt and (now - pos["opened"] > ROCKET_MAX_HOLD) and (avg_e <= 0 or p < avg_e * 1.05):
            _close_position(st, pos, p, fx, f"ROKET ZAMAN STOPU ({ROCKET_MAX_HOLD // 3600} saat)", now, events)
            continue
        if (not is_rkt) and (now - pos["opened"] > MAX_HOLD) and (avg_e <= 0 or p < avg_e * 1.03):
            _close_position(st, pos, p, fx, f"ZAMAN STOPU ({MAX_HOLD // 86400} gün)", now, events)
            continue

        # Komisyon + kayma sonrası gerçekten net yeşil bırakacak minimum stop kilidi
        inv = max(float(pos.get("invested_usd") or 200.0), 100.0)
        min_green_frac = max(TRAIL_LOCK_PCT, (2.0 * COMMISSION_PER_ORDER / inv) + 2.0 * (FEE + max(SLIP, _active_slip)) + 0.010)

        # 2b) Zirve takibi + Dinamik İzleyen Stop
        pos["peak_price"] = max(pos.get("peak_price", p), p)
        trail_frac = 0.04 if is_pm else (0.07 if is_rkt else PEAK_TRAIL_PCT)
        if pos["tp_hit"] >= 1:
            trail_stop = max(avg_e * (1.0 + min_green_frac), pos["peak_price"] * (1.0 - trail_frac))
            if trail_stop > pos["stop"]:
                pos["stop"] = trail_stop
        elif avg_e > 0:
            # Kademeli Komisyon-Güvenli Kâr Kilidi: pozisyonu nefes aldırdıktan sonra net artıya kilitle
            gain_frac = (p / avg_e) - 1.0
            lock_stop = None
            lock_lbl = ""
            if is_pm:
                if gain_frac >= 0.12:
                    lock_stop = max(avg_e * 1.07, pos["peak_price"] * 0.96)
                    lock_lbl = "+%7.0 / -%4 zirve"
                elif gain_frac >= 0.08:
                    lock_stop = max(avg_e * 1.035, pos["peak_price"] * 0.955)
                    lock_lbl = "+%3.5"
                elif gain_frac >= 0.05:
                    lock_stop = avg_e * (1.0 + min_green_frac)
                    lock_lbl = f"+%{min_green_frac*100:.1f}"
            elif not is_rkt and gain_frac >= 0.12:
                lock_stop = max(avg_e * (1.0 + min_green_frac), pos["peak_price"] * (1.0 - PEAK_TRAIL_PCT))
                lock_lbl = f"+%{min_green_frac*100:.1f} / -%{PEAK_TRAIL_PCT*100:.1f} zirve"
            elif is_rkt and gain_frac >= 0.12:
                lock_stop = avg_e * 1.06
                lock_lbl = "+%6.0"
            elif gain_frac >= (0.07 if is_rkt else TRAIL_TRIGGER_PCT):
                lock_stop = avg_e * (1.0 + min_green_frac)
                lock_lbl = f"+%{min_green_frac*100:.1f}"
            if lock_stop and lock_stop > pos["stop"]:
                pos["stop"] = lock_stop
                pos["profit_locked"] = True
                events.append(
                    f"🔒 *KÂR KİLİDİ YÜKSELTİLDİ — {pos['short']}*\n"
                    f"Fiyat: `{_fmt(p, cur)}` (+%{gain_frac*100:.1f}) | Yeni Stop: `{_fmt(lock_stop, cur)}` ({lock_lbl} net kâr koruması)"
                )
                _log(st, f"KÂR KİLİDİ {pos['short']} ({lock_lbl}) stop -> {lock_stop:.4f}")

        # 3) Kâr al kademesi (komisyon-akıllı: küçük bilette kısmi satış yerine tam pozisyonu sıkı kilitle)
        if pos["tp_hit"] == 0 and pos["qty"] > 1e-12 and p >= pos["tp1"]:
            take_frac = 0.40 if is_pm else (0.25 if is_rkt else 0.40)
            sell_qty = take_frac * pos["orig_qty"]
            est_sell_usd = _pos_value_usd({"qty": sell_qty, "currency": cur, "multiplier": 1}, p, fx)
            est_rem_usd = _pos_value_usd({"qty": max(0.0, pos["qty"] - sell_qty), "currency": cur, "multiplier": 1}, p, fx)
            pos["tp_hit"] = 1
            _cancel_plan_for_symbol(st, pos["symbol"])
            if est_sell_usd < 120.0 or est_rem_usd < 120.0:
                pos["stop"] = max(pos["stop"], avg_e * max(1.07, 1.0 + min_green_frac), pos["peak_price"] * (1.0 - trail_frac))
                events.append(
                    f"🔒 *TP1 KÂR KİLİDİ (%100 KORUMA) — {pos['short']}*\n"
                    f"Fiyat: `{_fmt(p, cur)}` | Küçük bilette ekstra komisyon yakmadan tam pozisyon izleyen stop: `{_fmt(pos['stop'], cur)}`"
                )
                _log(st, f"TP1 KİLİT {pos['short']} @ {p} -> stop {pos['stop']:.4f}")
            else:
                usd = _sell(st, pos, sell_qty, p, fx)
                pos["stop"] = max(pos["stop"], avg_e * (1.0 + min_green_frac), pos["peak_price"] * (1.0 - trail_frac))
                events.append(
                    f"🎯 *SANAL KÂR AL TP1 (%{int(take_frac*100)}) — {pos['short']}*\n"
                    f"Fiyat: `{_fmt(p, cur)}` | Satılan: `{usd:.2f}$` | Kalan %{int((1-take_frac)*100)} izleyen stop: `{_fmt(pos['stop'], cur)}` (zirveden -%{trail_frac*100:.1f})"
                )
                _log(st, f"TP1 (%{int(take_frac*100)}) {pos['short']} @ {p}")
                if pos["qty"] <= 1e-12:
                    _close_position(st, pos, p, fx, "TP1 (tam çıkış)", now, events)

        # 4) Kazanan Hisseye Ekleme (Pyramiding — yalnızca yeni giriş kalkanı açıkken, TP1 sonrası +%4 devamında)
        if (
            allow_new_entries
            and pos["tp_hit"] >= 1
            and not pos.get("pyramided")
            and pos["qty"] > 1e-12
            and p >= pos["tp1"] * 1.04
            and st["cash"] >= 200.0
        ):
            eq_now = _equity(st, fx)
            add_usd = min(eq_now * 0.16, 180.0, st["cash"])
            if add_usd >= 150.0:
                fill_p = p * (1 + _active_slip)
                fee_u = add_usd * FEE
                comm_u = min(COMMISSION_PER_ORDER, add_usd * 0.20)
                net_u = max(1.0, add_usd - fee_u - comm_u)
                add_qty = _to_local(net_u, cur, fx) / fill_p
                st["cash"] -= add_usd
                pos["qty"] += add_qty
                pos["orig_qty"] += add_qty
                pos["cost_local"] += add_qty * fill_p
                pos["invested_usd"] += add_usd
                pos["avg_entry"] = pos["cost_local"] / pos["orig_qty"]
                pos["commissions_usd"] = pos.get("commissions_usd", 0.0) + fee_u + comm_u
                st["total_commissions_usd"] = round(st.get("total_commissions_usd", 0.0) + fee_u + comm_u, 4)
                new_inv = max(float(pos.get("invested_usd") or 200.0), 100.0)
                new_green = max(TRAIL_LOCK_PCT, (2.0 * COMMISSION_PER_ORDER / new_inv) + 2.0 * (FEE + SLIP) + 0.005)
                pos["stop"] = max(pos["stop"], pos["avg_entry"] * (1.0 + new_green))
                pos["pyramided"] = True
                events.append(
                    f"📈 *KAZANANA EKLEME (PYRAMIDING) — {pos['short']}*\n"
                    f"Fiyat: `{_fmt(fill_p, cur)}` | Eklenen: `{add_usd:.2f}$` (💸 Kom: `-{fee_u+comm_u:.2f}$`) | Yeni Stop: `{_fmt(pos['stop'], cur)}`"
                )
                _log(st, f"PYRAMIDING {pos['short']} +{add_usd:.0f}$ @ {fill_p:.4f}")


def _process_plans(st, prices, fx, now, events):
    for plan in list(st["plans"]):
        s = prices.get(plan["symbol"])
        any_filled = any(t.get("filled") for t in plan.get("tiers", []))
        stale_unfilled = (not any_filled) and (now - plan.get("created", 0) > PLAN_TTL_DEFAULT)
        if now > plan["expires"] or stale_unfilled:
            _release_plan(st, plan)
            events.append(f"⌛ Bekleyen eski plan iptal edildi (nakit serbest): *{plan['short']}*")
            _log(st, f"PLAN İPTAL (SÜRE) {plan['short']}")
            continue
        if not s:
            continue
        p = s["price"]
        cur = plan["currency"]
        if p <= plan["stop"]:
            _release_plan(st, plan)
            events.append(f"🚫 Sanal emir iptal (fiyat stop altına indi): *{plan['short']}*")
            continue
        if cur == "₺" and not fx:
            continue

        for t in plan["tiers"]:
            if t["filled"]:
                continue
            if t["kind"] == "market":
                trig = True
                base = p
            elif t["kind"] == "limit":
                trig = p <= t["price"]
                base = min(p, t["price"])
            else:
                trig = p >= t["price"]
                base = max(p, t["price"])
            if not trig:
                continue
            fill_price = base * (1 + _active_slip)
            usd = t["usd"]
            fee_usd = usd * FEE
            comm_usd = min(COMMISSION_PER_ORDER, usd * 0.20)
            net_buy_usd = max(1.0, usd - fee_usd - comm_usd)
            total_cost_fee = fee_usd + comm_usd
            qty = _to_local(net_buy_usd, cur, fx) / fill_price

            pos = _find_pos(st, plan["symbol"])
            if pos is None:
                pos = {
                    "id": plan["id"], "symbol": plan["symbol"], "short": plan["short"],
                    "category": plan["category"], "sector": plan.get("sector", "Diğer"),
                    "currency": cur, "tv_symbol": plan.get("tv_symbol", ""),
                    "score": plan["score"], "opened": int(now), "qty": 0.0, "orig_qty": 0.0,
                    "cost_local": 0.0, "invested_usd": 0.0, "proceeds_usd": 0.0,
                    "commissions_usd": 0.0, "tags": plan.get("tags", []),
                    "is_rocket": bool(plan.get("is_rocket")),
                    "is_premarket_scalp": bool(plan.get("is_premarket_scalp")),
                    "avg_entry": 0.0, "stop": plan["stop"], "stop0": plan["stop"],
                    "tp1": plan["tp1"], "tp2": plan["tp2"], "tp3": plan["tp3"], "tp_hit": 0,
                    "news_verdict": plan.get("news_verdict", ""),
                    "news_reason": plan.get("news_reason", ""),
                    "latest_news": plan.get("latest_news", ""),
                    "entry_candle_feats": plan.get("entry_candle_feats"),
                    "entry_patterns": list(plan.get("entry_patterns") or []),
                    "ml_prob_pct": plan.get("ml_prob_pct"),
                    "council_confidence": plan.get("council_confidence"),
                    "council_summary": plan.get("council_summary", ""),
                }
                st["positions"].append(pos)
            pos["qty"] += qty
            pos["orig_qty"] += qty
            pos["cost_local"] += qty * fill_price
            pos["invested_usd"] += usd
            pos["commissions_usd"] = pos.get("commissions_usd", 0.0) + total_cost_fee
            st["total_commissions_usd"] = round(st.get("total_commissions_usd", 0.0) + total_cost_fee, 4)
            pos["avg_entry"] = pos["cost_local"] / pos["orig_qty"]

            t["filled"] = True
            plan["reserved"] -= usd
            tier_no = plan["tiers"].index(t) + 1
            total_tiers = len(plan["tiers"])
            events.append(
                f"📥 *SANAL ALIŞ — {plan['short']}* (Kademe {tier_no}/{total_tiers})\n"
                f"Fiyat: `{_fmt(fill_price, cur)}` | Tutar: `{usd:.2f}$` (💸 Komisyon: `-{total_cost_fee:.2f}$`)\n"
                f"Stop: `{_fmt(plan['stop'], cur)}` | TP1 `{_fmt(plan['tp1'], cur)}`")
            _log(st, f"ALIŞ {plan['short']} kademe {tier_no} @ {fill_price:.4f} ({usd:.2f}$, kom -{total_cost_fee:.2f}$)")

        if all(t["filled"] for t in plan["tiers"]):
            st["plans"] = [x for x in st["plans"] if x["id"] != plan["id"]]


def _rotate_stagnant_if_needed(st, setups, prices, fx, now, events, max_stk_cap=None):
    """
    Akıllı Slot Değişimi (Smart Rotation):
    Varsayılan kapalı (ROTATE_ENABLED=False) — canlıda 0/6 zarar ve komisyon erimesi ürettiği için devre dışı.
    """
    if not ROTATE_ENABLED:
        return
    active_syms = {p["symbol"] for p in st["positions"]} | {p["symbol"] for p in st["plans"]}
    if not st["positions"]:
        return

    stagnant = []
    has_aged_stagnant = False
    for pos in st["positions"]:
        if pos.get("is_core_etf") or pos.get("is_option") or pos.get("is_premarket_scalp"):
            continue
        if pos.get("tp_hit", 0) >= 1:
            continue
        age = now - pos.get("opened", now)
        if age < ROTATE_MIN_HOLD_SEC:
            continue
        s = prices.get(pos["symbol"])
        p = s["price"] if s else st["last_prices"].get(pos["symbol"], pos["avg_entry"])
        if not p or pos["avg_entry"] <= 0:
            continue
        pct = (p / pos["avg_entry"] - 1.0) * 100.0
        if -4.5 <= pct <= 1.5:
            if age >= 72 * 3600:
                has_aged_stagnant = True
            stagnant.append((pos["invested_usd"], age, pos, p))

    if not stagnant:
        return

    stock_count = sum(
        1 for p in st["positions"] + st["plans"]
        if not p.get("is_core_etf") and not p.get("is_option")
    )
    eff_stk_cap = max_stk_cap if max_stk_cap is not None else MAX_STOCK_SLOTS
    need_room = (
        (st["cash"] < 200.0)
        or (stock_count >= eff_stk_cap)
        or (len(active_syms) >= MAX_OPEN)
        or has_aged_stagnant
    )
    if not need_room:
        return

    brain_ready = _is_brain_ready_safe(st.get("ai_brain"))
    hot_cands = []
    for s in setups:
        if s.get("score", 0) < 84 or s.get("change", 0) < 2.0:
            continue
        if s.get("tradeable", True) is False or s.get("earnings_warning") is True:
            continue
        if not _passes_news_gate(s, side="STOCK"):
            continue
        if s.get("council_evaluated") and str(s.get("council_verdict") or "").upper() == "RED":
            continue
        if brain_ready:
            if (not s.get("ml_model_ready")) or float(s.get("ml_prob") or 0.0) < 0.52:
                continue
        if float(s.get("rsi") or 50.0) > 72.0:
            continue
        if float(s.get("ext_ema20_pct") or 0.0) > 13.0:
            continue
        px = float(s.get("price") or 0)
        if px <= 0:
            continue
        if s.get("vwap") and px < float(s["vwap"]):
            continue
        if s.get("ema20") and px <= float(s["ema20"]):
            continue
        if s.get("ema20") and s.get("ema50") and float(s["ema20"]) < float(s["ema50"]):
            continue
        if s["symbol"] in active_syms or (now - st["cooldown"].get(s["symbol"], 0) < COOLDOWN_AFTER_CLOSE):
            continue
        hot_cands.append(s)
    if not hot_cands:
        return

    stagnant.sort(key=lambda x: (-x[0], -x[1]))
    _, _, victim, cur_p = stagnant[0]
    hot = sorted(hot_cands, key=lambda x: (-x["score"], -x["change"]))[0]
    _close_position(st, victim, cur_p, fx, f"🔄 AKILLI ROTASYON (→ {hot['short']})", now, events)


def _create_rocket_slot(st, setups, fx, now, events, regime_scale=1.0, max_active_exposure_frac=None):
    """
    🚀 Kontrollü Haberli Erken Roket Slotu (%35 aktif dilim içinde max 1 adet, max $130 bilet):
    - Taze `AL` haberli (bedelli/offering vetosuz) + RVOL >= 4x + +%8..+%35 erken aşama + VWAP üstü + CLV >= 0.65
    - -%8 sıkı stop (~-$10 risk = %1 kasa), +%20'de %25 kâr al, kalan %75 tavansız -%7 izleyen stopla koşar!
    """
    open_rockets = sum(1 for p in st["positions"] + st["plans"] if p.get("is_rocket"))
    if open_rockets >= ROCKET_MAX_SLOTS:
        return
    equity = _equity(st, fx)
    r_scale = max(0.5, min(1.0, float(regime_scale or 1.0)))
    tact_positions = [p for p in st["positions"] if not p.get("is_core_etf")]
    tact_plans = [p for p in st["plans"] if not p.get("is_core_etf")]
    tact_exposure = sum(p["reserved"] for p in tact_plans) + sum(
        _pos_value_usd(p, st["last_prices"].get(p["symbol"], p["avg_entry"]), fx) for p in tact_positions
    )
    eff_tact_cap = equity * max_active_exposure_frac if max_active_exposure_frac is not None else equity * MAX_EXPOSURE_FRAC * r_scale
    room_usd = max(0.0, eff_tact_cap - tact_exposure)
    budget = min(equity * 0.13, ROCKET_MAX_USD, st["cash"], room_usd)
    if budget < ROCKET_MIN_USD:
        return

    held_underlyings = (
        {p["symbol"] for p in st["positions"] + st["plans"]}
        | {p["underlying"] for p in st["positions"] if p.get("is_option") and p.get("underlying")}
    )

    cands = []
    for s in setups:
        if not s.get("enriched") or not s.get("early_rocket") or s.get("earnings_warning"):
            continue
        if not _passes_news_gate(s, side="ROCKET"):
            continue
        sym = s["symbol"]
        if sym in held_underlyings or (now - st["cooldown"].get(sym, 0) < COOLDOWN_AFTER_CLOSE):
            continue
        price = float(s.get("price") or 0)
        ch = float(s.get("change") or 0)
        rvol = float(s.get("vol_ratio") or 0)
        if price < 2.0 or not (8.0 <= ch <= 45.0) or rvol < 4.0:
            continue
        if s.get("vwap") and price < float(s["vwap"]):
            continue
        if s.get("clv") is not None and float(s["clv"]) < 0.65:
            continue
        is_al = 1 if (str(s.get("news_verdict") or "").upper() == "AL" or s.get("news_catalyst") == "BULL") else 0
        cands.append((is_al, float(s.get("dollar_vol") or 0), rvol, ch, s))

    if not cands:
        return
    cands.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3]))
    s = cands[0][4]
    price = float(s["price"])
    stop = round(price * 0.92, 4)
    tp1 = round(price * 1.20, 4)
    tp2 = round(price * 1.60, 4)
    tp3 = round(price * 2.50, 4)

    st["seq"] += 1
    pid = f"R{st['seq']}"
    nv = str(s.get("news_verdict") or ("AL" if s.get("news_catalyst") == "BULL" else "")).upper()
    rkt_tag = "📰Haber-AL" if nv == "AL" else "⚡Hacim-Patlama"
    plan = {
        "id": pid, "symbol": s["symbol"], "short": s["short"], "category": s["category"],
        "sector": s.get("sector", "NASDAQ"), "currency": s["currency"],
        "tv_symbol": s.get("tv_symbol", ""), "score": s["score"],
        "tags": ["🚀ErkenRoket", rkt_tag], "is_rocket": True,
        "created": int(now), "expires": int(now + PLAN_TTL_DEFAULT), "price_at_plan": price,
        "stop": stop, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "reserved": round(budget, 4), "budget": round(budget, 2),
        "news_verdict": nv,
        "news_reason": s.get("news_reason", ""),
        "latest_news": s.get("latest_news", ""),
        "tiers": [{"kind": "market", "price": price, "usd": round(budget, 4), "filled": False}],
    }
    st["cash"] -= plan["reserved"]
    st["plans"].append(plan)
    news_lines = []
    if s.get("news_reason"):
        news_lines.append(f"📰 *Haber Kararı ({s.get('news_verdict') or 'AL'}):* _{s['news_reason'][:95]}_")
    if s.get("latest_news"):
        news_lines.append(f"🗞️ _{s['latest_news'][:85]}_")
    news_txt = ("\n" + "\n".join(news_lines)) if news_lines else ""
    events.append(
        f"🚀 *ÖZEL HABERLİ ERKEN ROKET — {s['short']}* (`{s['vol_ratio']}x` Hacim · `+{s['change']:.1f}%`)\n"
        f"Fiyat: `${price}` | Küçük Bilet: `{budget:.2f}$` (Maks risk `-%8` = ~`-{budget*0.08:.0f}$`)\n"
        f"🛑 Stop: `${stop}` | 🎯 TP1 (%25): `${tp1}` (+%20) | Kalan %75: Tavansız `-%7` İzleyen Stop!{news_txt}"
    )
    _log(st, f"ROKET SLOT {s['short']} bütçe {budget:.0f}$ (RVOL {s['vol_ratio']}x)")


def _create_premarket_scalp_slot(st, pm_candidates, fx, now, events):
    """Pre-Market (07:00-09:15 ET) vetosuz AL haberli veya güçlü kurumsal hacimli +%10..+%55 koşucusuna scalp bileti açar (17:25 TR otomatik kapanış)."""
    if not PREMARKET_SCALP_ENABLED or not pm_candidates or st["cash"] < PREMARKET_SCALP_MIN_USD:
        return
    pm_slots = sum(1 for p in st["positions"] + st["plans"] if p.get("is_premarket_scalp"))
    if pm_slots >= PREMARKET_SCALP_MAX_SLOTS:
        return
    equity = _equity(st, fx)
    budget = min(equity * 0.18, PREMARKET_SCALP_MAX_USD, st["cash"])
    if budget < PREMARKET_SCALP_MIN_USD:
        return

    held_underlyings = (
        {p["symbol"] for p in st["positions"] + st["plans"]}
        | {p["underlying"] for p in st["positions"] if p.get("is_option") and p.get("underlying")}
    )

    cands = []
    for s in pm_candidates:
        sym = str(s.get("symbol") or "").upper()
        if not sym or sym in held_underlyings or (now - st["cooldown"].get(sym, 0) < COOLDOWN_AFTER_CLOSE):
            continue
        verdict = str(s.get("news_verdict") or "").strip().upper()
        cat = str(s.get("news_catalyst") or "").strip().upper()
        if s.get("news_veto") or verdict == "UZAK_DUR":
            continue
        price = float(s.get("price") or 0)
        pm_chg = float(s.get("pm_change_pct") if s.get("pm_change_pct") is not None else (s.get("change") or 0))
        pm_vol = int(s.get("pm_vol") or 0)
        pm_dvol = float(s.get("pm_dollar_vol") or s.get("dollar_vol") or 0)
        clv = s.get("clv")
        vwap = float(s.get("vwap") or 0)
        if not (3.0 <= price <= 300.0 and PREMARKET_MIN_CHG_PCT <= pm_chg <= PREMARKET_MAX_CHG_PCT):
            continue
        if pm_vol < 100_000 or pm_dvol < 1_000_000:
            continue
        if vwap > 0 and price < vwap * 0.99:
            continue
        if clv is not None and float(clv) < 0.58:
            continue
        is_al = (verdict == "AL" or cat == "BULL")
        strong_flow = (
            pm_dvol >= 5_000_000
            and pm_vol >= 300_000
            and pm_chg >= 12.0
            and (clv is None or float(clv) >= 0.70)
        )
        if not (is_al or strong_flow):
            continue
        cands.append((1 if is_al else 0, int(s.get("news_strength") or 0), pm_dvol, pm_chg, s))

    if not cands:
        return
    cands.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3]))
    is_al_pick = bool(cands[0][0])
    s = cands[0][4]
    price = float(s["price"])
    pm_chg = float(s.get("pm_change_pct") if s.get("pm_change_pct") is not None else (s.get("change") or 0))
    pm_vol = int(s.get("pm_vol") or 0)
    stop = round(price * 0.960, 4)
    tp1 = round(price * 1.12, 4)
    tp2 = round(price * 1.25, 4)
    tp3 = round(price * 1.45, 4)

    st["seq"] += 1
    pid = f"PM{st['seq']}"
    pm_tag = "📰Haber-AL" if is_al_pick else "⚡Hacim-Kopuş"
    plan = {
        "id": pid, "symbol": s["symbol"], "short": s.get("short", s["symbol"]),
        "category": s.get("category", "NASDAQ"), "sector": s.get("sector", "NASDAQ"),
        "currency": s.get("currency", "$"), "tv_symbol": s.get("tv_symbol", f"NASDAQ:{s['symbol']}"),
        "score": int(s.get("score") or 85),
        "tags": ["🌅PreMarket", pm_tag], "is_rocket": False, "is_premarket_scalp": True,
        "created": int(now), "expires": int(now + PLAN_TTL_DEFAULT), "price_at_plan": price,
        "stop": stop, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "reserved": round(budget, 4), "budget": round(budget, 2),
        "news_verdict": "AL" if is_al_pick else str(s.get("news_verdict") or "BEKLE"),
        "news_reason": s.get("news_reason", ""),
        "latest_news": s.get("latest_news", ""),
        "tiers": [{"kind": "market", "price": price, "usd": round(budget, 4), "filled": False}],
    }
    st["cash"] -= plan["reserved"]
    st["plans"].append(plan)
    news_lines = []
    if s.get("news_reason"):
        nv_lbl = "AL" if is_al_pick else "Hacim"
        news_lines.append(f"📰 *Haber Kararı ({nv_lbl}):* _{s['news_reason'][:95]}_")
    if s.get("latest_news"):
        news_lines.append(f"🗞️ _{s['latest_news'][:85]}_")
    news_txt = ("\n" + "\n".join(news_lines)) if news_lines else ""
    events.append(
        f"🌅 *PRE-MARKET SCALP GİRİŞİ — {plan['short']}* (`+{pm_chg:.1f}%` · Hacim `{pm_vol:,}`)\n"
        f"Fiyat: `${price}` | Bilet: `{budget:.2f}$` (Sıkı Stop `-%4`: `${stop}`)\n"
        f"🎯 TP1 (%40): `${tp1}` (+%12) | 🔒 +%5/%+8 Kâr Kilidi & -%4 Zirve İzleyen | ⏰ `17:25 TR` otomatik kapanış{news_txt}"
    )
    _log(st, f"PRE-MARKET SCALP {plan['short']} bütçe {budget:.0f}$ (+{pm_chg:.1f}%)")


def _passes_news_gate(s, side="STOCK"):
    """Aktif Hisse / Opsiyon girişlerinde haber temelli karar kapısı (AL / BEKLE / UZAK_DUR)."""
    verdict = str(s.get("news_verdict") or "").strip().upper()
    veto = bool(s.get("news_veto"))
    nb = str(s.get("news_bias") or "").upper()
    cat = str(s.get("news_catalyst") or "").upper()
    if not verdict:
        if veto or cat == "BEAR" or "NEGATİF" in nb or "NEGATIF" in nb:
            verdict = "UZAK_DUR"
        elif cat == "BULL" and "NEGATİF" not in nb and "NEGATIF" not in nb:
            verdict = "AL"
        else:
            verdict = "BEKLE"

    if side in ("STOCK", "CALL", "ROCKET"):
        if veto or verdict == "UZAK_DUR" or "NEGATİF" in nb or "NEGATIF" in nb:
            return False
        if not NEWS_GATE_ENABLED:
            return True
        if verdict == "AL" or (side in ("STOCK", "CALL") and bool(s.get("pead_breakout"))):
            return True
        # Kırmızı bayrak / negatif haber YOKSA yalnızca elit kurum/hacim kopuşlarına (All-Weather) izin ver
        px = float(s.get("price") or 0)
        vwap = float(s.get("vwap") or 0)
        above_vwap = (vwap <= 0) or (px >= vwap)
        sc = int(s.get("score") or 0)
        rvol = float(s.get("vol_ratio") or 0)
        dvol = max(float(s.get("dollar_vol") or 0), float(s.get("today_dollar_vol") or 0))
        clv = s.get("clv")
        if side == "CALL":
            return False
        if side == "ROCKET":
            return (
                sc >= 72
                and rvol >= 4.5
                and dvol >= 5_000_000
                and above_vwap
                and (clv is None or float(clv) >= 0.68)
            )
        # side == "STOCK"
        if NEWS_STRICT_STOCKS and os.getenv("PAPER_NEWS_STRICT_STOCKS", "1") == "2":
            return False
        return (
            sc >= 86
            and bool(s.get("rs_leader"))
            and rvol >= 1.5
            and above_vwap
        )

    if side == "PUT":
        if verdict == "AL" or "POZİTİF" in nb or "POZITIF" in nb or cat == "BULL":
            return False
        return bool(verdict == "UZAK_DUR" or veto or cat == "BEAR")

    return True


def _is_brain_ready_safe(brain):
    try:
        try:
            import ai_council
        except ImportError:
            from src import ai_council
        return bool(ai_council.brain_is_ready(brain))
    except Exception:
        return False


def _create_option_trades(
    st, setups, fx, now, events, option_selector,
    allow_calls=True, allow_puts=False, regime_scale=1.0,
    max_opt_cap=None, max_active_exposure_frac=None,
    allow_decoupled_calls=False, allow_news_puts=False,
    weekly_half_active=False,
):
    """Haber katalizörü + kırılım + 3-Başlı ML + Konsey onaylı IV-filtreli CALL/PUT opsiyonu açar (Fail-Closed)."""
    if not option_selector or st["cash"] < 55.0:
        return
    # GÜVENLİ VARSAYILAN #1: ML beyni hazır değilse opsiyon KESİNLİKLE kapalı
    if not _is_brain_ready_safe(st.get("ai_brain")):
        return
    # GÜVENLİ VARSAYILAN #2: 3 ardışık opsiyon zararı devre kesicisi aktifse kapalı
    if now < float(st.get("option_pause_until", 0) or 0):
        return
    equity = _equity(st, fx)
    r_scale = max(0.5, min(1.0, float(regime_scale or 1.0)))
    eff_opt_cap = max_opt_cap if max_opt_cap is not None else MAX_OPTION_SLOTS
    tact_positions = [p for p in st["positions"] if not p.get("is_core_etf")]
    tact_plans = [p for p in st["plans"] if not p.get("is_core_etf")]
    tact_exposure = sum(p["reserved"] for p in tact_plans) + sum(
        _pos_value_usd(p, st["last_prices"].get(p["symbol"], p["avg_entry"]), fx) for p in tact_positions
    )
    eff_tact_cap = equity * max_active_exposure_frac if max_active_exposure_frac is not None else equity * MAX_EXPOSURE_FRAC * r_scale

    opt_slots = sum(1 for p in tact_positions if p.get("is_option"))
    tact_slots = len({p["symbol"] for p in tact_positions} | {p["symbol"] for p in tact_plans})
    total_cap = (eff_opt_cap + max(MAX_STOCK_SLOTS, 3) + ROCKET_MAX_SLOTS) if max_active_exposure_frac is not None else MAX_OPEN
    if opt_slots >= eff_opt_cap or tact_slots >= total_cap or tact_exposure >= eff_tact_cap - 45.0:
        return

    held_underlyings = (
        {p["symbol"] for p in st["positions"] + st["plans"]}
        | {p["underlying"] for p in st["positions"] if p.get("is_option") and p.get("underlying")}
    )

    opt_cands = []
    if allow_calls or allow_decoupled_calls:
        for s in setups:
            if not s.get("enriched") or s.get("tradeable") is False or s.get("earnings_warning") or s.get("overextended"):
                continue
            if not _passes_news_gate(s, side="CALL"):
                continue
            has_news = (str(s.get("news_verdict") or "").upper() == "AL")
            has_pead = bool(s.get("pead_breakout"))
            # Kötü piyasada endeksten >= %4 ayrışan + (AL/PEAD) liderlere max 2 CALL
            if not allow_calls:
                rs_ndx = float(s.get("rs_vs_ndx") or 0)
                if not (rs_ndx >= 4.0 and (has_news or has_pead)):
                    continue
                if sum(1 for _, sd, _ in opt_cands if sd == "CALL") >= 2:
                    continue
            price = float(s.get("price") or 0)
            if price < 5.0:
                continue
            ch = float(s.get("change") or 0)
            if not (0.5 <= ch <= 14.0):
                continue
            if float(s.get("vol_ratio") or 0) < 1.3:
                continue
            if s.get("ema20") and price < float(s["ema20"]):
                continue
            if s.get("ema20") and s.get("ema50") and float(s["ema20"]) < float(s["ema50"]):
                continue
            if s.get("vwap") and price < float(s["vwap"]):
                continue
            if s.get("clv") is not None and float(s["clv"]) < 0.65:
                continue
            sc = int(s.get("score", 0))
            if not (sc >= 88 and (has_news or has_pead)):
                continue
            # 2027 v8 DERİN KONSEY + MUM ML KİLİDİ (opsiyonlarda yalnızca yüksek güvenli onaylı vuruş!)
            if not s.get("council_evaluated"):
                continue
            if str(s.get("council_verdict") or "").upper() != "ONAY":
                continue
            if int(s.get("council_confidence") or 0) < 75 or not bool(s.get("council_option_approved")):
                continue
            if not bool(s.get("ml_model_ready")):
                continue
            if float(s.get("ml_prob") or 0.0) < 0.54:
                continue
            if s.get("ml_move_prob") is None or float(s["ml_move_prob"]) < 0.48:
                continue
            rank = sc + int(s.get("council_confidence") or 0) * 0.5 + (12 if has_news else 0) + (10 if has_pead else 0) + (8 if s.get("orb_breakout") else 0)
            opt_cands.append((rank, "CALL", s))

    if (allow_puts or allow_news_puts) and ALLOW_PUT_OPTIONS:
        for s in setups:
            if not s.get("enriched") or s.get("earnings_warning"):
                continue
            if not _passes_news_gate(s, side="PUT"):
                continue
            price = float(s.get("price") or 0)
            if price < 5.0:
                continue
            if s.get("ema20") and price > float(s["ema20"]):
                continue
            has_news = (str(s.get("news_verdict") or "").upper() == "UZAK_DUR" or bool(s.get("news_veto")))
            if not has_news:
                continue
            chg_v = float(s.get("change") or 0)
            if s.get("vwap") and price > float(s["vwap"]):
                continue
            if s.get("clv") is not None and float(s["clv"]) > 0.35:
                continue
            if chg_v > -3.0 or float(s.get("vol_ratio") or 1.0) < 1.4:
                continue
            bsc = int(s.get("bear_score", 0))
            if bsc < 68:
                continue
            if not s.get("council_evaluated"):
                continue
            if str(s.get("council_verdict") or "").upper() != "ONAY":
                continue
            if int(s.get("council_confidence") or 0) < 75 or not bool(s.get("council_option_approved")):
                continue
            if not bool(s.get("ml_model_ready")):
                continue
            if float(s.get("ml_bear_prob") or 0.0) < 0.54:
                continue
            if s.get("ml_move_prob") is None or float(s["ml_move_prob"]) < 0.48:
                continue
            rank = bsc + int(s.get("council_confidence") or 0) * 0.5 + 14 + (6 if s.get("news_veto") else 0)
            opt_cands.append((rank, "PUT", s))

    opt_cands.sort(key=lambda x: -x[0])

    for _, side, s in opt_cands:
        if opt_slots >= eff_opt_cap or tact_slots >= total_cap or st["cash"] < 55.0:
            break
        sym = s["symbol"]
        if sym in held_underlyings or (now - st["cooldown"].get(sym, 0) < COOLDOWN_AFTER_CLOSE):
            continue
        price = float(s["price"])
        if side == "CALL":
            u_stop = float(s.get("stop_loss") or round(price * 0.965, 2))
            u_tp1 = float(s.get("tp1") or round(price * 1.12, 2))
        else:
            u_stop = float(s.get("bear_stop_loss") or round(price * 1.035, 2))
            u_tp1 = float(s.get("bear_tp1") or round(price * 0.88, 2))

        room_usd = max(0.0, eff_tact_cap - tact_exposure)
        raw_opt_cap = OPTION_MAX_USD * (0.50 if weekly_half_active else 1.0)
        max_opt_usd = min(equity * max(MAX_POSITION_FRAC, 0.25), raw_opt_cap, st["cash"], room_usd)
        if max_opt_usd < 70.0:
            continue
        c = option_selector(sym, side, price, u_tp1, max_cost_usd=max_opt_usd, min_cost_usd=70.0)
        if not c:
            continue

        csym = c["contract_symbol"]
        if csym in held_underlyings or (now - st["cooldown"].get(csym, 0) < COOLDOWN_AFTER_CLOSE):
            continue
        entry_px = float(c["entry_price"])
        unit_cost = entry_px * 100.0
        if unit_cost <= 0 or unit_cost + OPTION_COMMISSION_PER_CONTRACT > st["cash"]:
            continue

        n_contracts = max(1, min(2, int(max_opt_usd // (unit_cost + OPTION_COMMISSION_PER_CONTRACT))))
        comm_usd = round(OPTION_COMMISSION_PER_CONTRACT * n_contracts, 4)
        total_cost = round(n_contracts * unit_cost + comm_usd, 4)
        if total_cost > st["cash"] or total_cost > max_opt_usd + OPTION_COMMISSION_PER_CONTRACT:
            n_contracts = 1
            comm_usd = OPTION_COMMISSION_PER_CONTRACT
            total_cost = round(unit_cost + comm_usd, 4)
        if total_cost > st["cash"]:
            continue

        st["seq"] += 1
        st["cash"] -= total_cost
        st["total_commissions_usd"] = round(st.get("total_commissions_usd", 0.0) + comm_usd, 4)
        mark_px = float(c.get("mid") or entry_px)
        st["last_prices"][csym] = mark_px

        tags = [f"⚡{side}"]
        if str(s.get("news_verdict") or "").upper() == "AL" or s.get("news_catalyst") == "BULL":
            tags.append("📰Haber-AL")
        elif s.get("news_catalyst"):
            tags.append("📰Haber")
        if s.get("pead_breakout"):
            tags.append("📈PEAD-Bilanço")
        if s.get("orb_breakout"):
            tags.append("🚀ORB")
        if s.get("ml_model_ready"):
            _mp = s.get("ml_bear_prob_pct") if side == "PUT" else s.get("ml_prob_pct")
            tags.append(f"🧠ML%{_mp:.0f}")
        if s.get("council_evaluated"):
            tags.append("👑Konsey")

        pos = {
            "id": st["seq"], "symbol": csym, "short": c["short_label"],
            "category": f"{side} OPSİYON", "sector": s.get("sector", "NASDAQ"),
            "currency": "$", "tv_symbol": s.get("tv_symbol", ""),
            "score": int(s["score"] if side == "CALL" else s.get("bear_score", 80)),
            "opened": int(now), "qty": float(n_contracts), "orig_qty": float(n_contracts),
            "multiplier": 100, "is_option": True, "side": side,
            "underlying": sym, "underlying_entry": price,
            "underlying_stop": u_stop, "underlying_tp1": u_tp1,
            "expiry": c["expiry"], "strike": c["strike"], "opt_trail_stop": 0.0,
            "cost_local": total_cost, "invested_usd": total_cost, "proceeds_usd": 0.0,
            "commissions_usd": comm_usd, "tags": tags,
            "news_verdict": s.get("news_verdict", "AL" if s.get("news_catalyst") == "BULL" else ""),
            "news_reason": s.get("news_reason", ""),
            "latest_news": s.get("latest_news", ""),
            "entry_candle_feats": s.get("candle_feats"),
            "entry_patterns": list(s.get("candle_patterns") or []),
            "ml_prob_pct": s.get("ml_bear_prob_pct") if side == "PUT" else s.get("ml_prob_pct"),
            "council_confidence": s.get("council_confidence"),
            "council_summary": s.get("council_summary", ""),
            "council_bull": s.get("council_bull", ""),
            "council_bear": s.get("council_bear", ""),
            "avg_entry": entry_px, "stop": 0.0, "stop0": 0.0,
            "tp1": round(entry_px * (1.0 + OPTION_TP_FRAC), 3), "tp2": round(entry_px * 2.00, 3), "tp3": round(entry_px * 3.00, 3),
            "tp_hit": 0, "peak_price": mark_px,
        }
        st["positions"].append(pos)
        held_underlyings.add(sym)
        held_underlyings.add(csym)
        opt_slots += 1
        tact_slots += 1
        tact_exposure += total_cost

        news_lines = []
        if pos.get("council_summary"):
            news_lines.append(f"👑 *AI Konsey (%{pos.get('council_confidence','-')} · ML %{pos.get('ml_prob_pct','-')}):* _{pos['council_summary'][:95]}_")
        if pos.get("council_bull"):
            news_lines.append(f"🐂 _{pos['council_bull'][:85]}_")
        if pos.get("council_bear"):
            news_lines.append(f"🐻 _{pos['council_bear'][:85]}_")
        if pos.get("news_reason"):
            nv_lbl = pos.get("news_verdict") or "KARAR"
            news_lines.append(f"📰 *Haber Kararı ({nv_lbl}):* _{pos['news_reason'][:95]}_")
        if pos.get("latest_news"):
            news_lines.append(f"🗞️ _{pos['latest_news'][:85]}_")
        news_note = ("\n" + "\n".join(news_lines)) if news_lines else ""
        events.append(
            f"⚡ *YENİ {side} OPSİYON GİRİŞİ — {c['short_label']}* (Skor {pos['score']}/100 · IV %{c.get('iv_pct','-')})\n"
            f"Kontrat: `{n_contracts}x` @ `${entry_px:.2f}` (`{total_cost:.2f}$` · {c['dte']}g · Spread %{c['spread_pct']})\n"
            f"🛑 Dayanak Stop: `{sym} {'<=' if side=='CALL' else '>='} ${u_stop:.2f}` | 🛡️ Ops. Taban: `-%{int(OPTION_MAX_LOSS_FRAC*100)}` | 🎯 Hedef: `+%{int(OPTION_TP_FRAC*100)}`{news_note}"
        )
        _log(st, f"OPSİYON {side} {c['short_label']} {n_contracts}x @ ${entry_px:.2f} ({total_cost:.0f}$)")


def _create_plans(st, setups, fx, now, events, regime_scale=1.0, max_stk_cap=None, max_active_exposure_frac=None, selective_bear_mode=False, weekly_half_active=False):
    equity = _equity(st, fx)
    brain_ready = _is_brain_ready_safe(st.get("ai_brain"))
    safe_mult = 0.50 if (not brain_ready) else 1.0
    wk_mult = 0.50 if weekly_half_active else 1.0
    size_mult = max(0.35, safe_mult * wk_mult)
    r_scale = max(0.5, min(1.0, float(regime_scale or 1.0)))
    eff_max_open = max(2, int(round(MAX_OPEN * r_scale)))
    eff_stock_cap = max_stk_cap if max_stk_cap is not None else min(eff_max_open, MAX_STOCK_SLOTS)
    tact_only = max_active_exposure_frac is not None
    eff_exposure_cap = equity * max_active_exposure_frac if tact_only else equity * MAX_EXPOSURE_FRAC * r_scale
    if selective_bear_mode:
        eff_min_score = 84
    else:
        eff_min_score = MIN_SCORE if tact_only else (MIN_SCORE + (4 if r_scale < 0.90 else 0))

    # Portföy Drawdown Kalkanı: tepe sermayeden >= %8 düşüşte pozisyon boyutu %30 küçülür
    peak_eq = max([float(st.get("initial") or INITIAL_CAPITAL)] + [float(v) for _, v in st.get("equity_curve", [])])
    dd_frac = (peak_eq - equity) / peak_eq if peak_eq > 0 else 0.0
    dd_mult = 0.70 if dd_frac >= 0.08 else 1.0

    rel_plans = [p for p in st["plans"] if (not tact_only or not p.get("is_core_etf"))]
    rel_pos = [p for p in st["positions"] if (not tact_only or not p.get("is_core_etf"))]
    exposure = sum(p["reserved"] for p in rel_plans)
    for pos in rel_pos:
        price = st["last_prices"].get(pos["symbol"], pos["avg_entry"])
        exposure += _pos_value_usd(pos, price, fx)

    active_syms = {p["symbol"]: (p["category"], p.get("sector", "Diğer")) for p in st["plans"]}
    for p in st["positions"]:
        active_syms[p["symbol"]] = (p["category"], p.get("sector", "Diğer"))
        if p.get("is_option") and p.get("underlying"):
            active_syms.setdefault(p["underlying"], (p["category"], p.get("sector", "Diğer")))
    slots = len({p["symbol"] for p in rel_plans} | {p["symbol"] for p in rel_pos})
    stock_slots = sum(1 for p in rel_plans if not p.get("is_option")) + sum(1 for p in rel_pos if not p.get("is_option"))
    max_total_slots = (eff_stock_cap + max(MAX_OPTION_SLOTS, 2) + ROCKET_MAX_SLOTS) if tact_only else eff_max_open
    cat_count = {}
    sec_count = {}
    for cat, sec in active_syms.values():
        cat_count[cat] = cat_count.get(cat, 0) + 1
        if sec and sec != "Diğer":
            sec_count[sec] = sec_count.get(sec, 0) + 1

    # Haber katalizörü + kırılım + kurumsal liderler öncelikli
    cands = sorted(
        [
            s for s in setups
            if (
                s.get("score", 0) >= eff_min_score
                or (
                    (str(s.get("news_verdict") or "").upper() == "AL" or s.get("news_catalyst") == "BULL" or bool(s.get("pead_breakout")))
                    and s.get("score", 0) >= eff_min_score - 4
                )
            )
            and s.get("enriched") is True
            and 0.3 <= float(s.get("change", 0) or 0) <= 15.0
            and 2.0 <= float(s.get("atr_pct", 3.5) or 3.5) <= 9.0
        ],
        key=lambda x: (
            -(1 if (str(x.get("news_verdict") or "").upper() == "AL" or x.get("news_catalyst") == "BULL") else 0),
            -(1 if x.get("pead_breakout") else 0),
            -round(float(x.get("mom_score") or 0.0), 2),
            -int(x["score"]),
            -(1 if x.get("rs_leader") else 0),
            -(1 if x.get("orb_breakout") else 0),
            -float(x.get("vol_ratio", 1.0)),
            -float(x.get("change", 0.0)),
        ),
    )
    rocket_reserve = 0.0
    min_budget = 80.0 if size_mult < 0.99 else (120.0 if tact_only else 180.0)
    for s in cands:
        if slots >= max_total_slots or stock_slots >= eff_stock_cap:
            break
        if s.get("tradeable") is False or s.get("earnings_warning") is True or s.get("overextended") is True:
            continue
        if not _passes_news_gate(s, side="STOCK"):
            continue
        if s.get("council_evaluated") and str(s.get("council_verdict") or "").upper() == "RED":
            continue
        if brain_ready:
            if (not s.get("ml_model_ready")) or float(s.get("ml_prob") or 0.0) < 0.52:
                continue
        if float(s.get("rsi") or 50.0) > 72.0:
            continue
        if float(s.get("ext_ema20_pct") or 0.0) > 13.0:
            continue
        price = float(s.get("price") or 0)
        if price <= 0:
            continue
        if s.get("vwap") and price < float(s["vwap"]):
            continue
        if s.get("ema20") and price < float(s["ema20"]):
            continue
        if s.get("ema20") and s.get("ema50") and float(s["ema20"]) < float(s["ema50"]):
            continue
        if s.get("clv") is not None and float(s["clv"]) < (0.65 if selective_bear_mode else 0.60):
            continue
        has_al_or_pead = (str(s.get("news_verdict") or "").upper() == "AL" or s.get("news_catalyst") == "BULL" or bool(s.get("pead_breakout")))
        if selective_bear_mode and (not has_al_or_pead) and float(s.get("rs_vs_ndx") or 0) < 2.5:
            continue
        if r_scale < 0.90 and not s.get("rs_leader") and not has_al_or_pead:
            continue

        sym = s["symbol"]
        if sym in active_syms or _find_pos(st, sym) or any(p["symbol"] == sym for p in st["plans"]):
            continue
        if now - st["cooldown"].get(sym, 0) < COOLDOWN_AFTER_CLOSE:
            continue
        if cat_count.get(s["category"], 0) >= MAX_PER_CATEGORY:
            continue
        sec = s.get("sector", "Diğer")
        if sec != "Diğer" and sec_count.get(sec, 0) >= MAX_PER_SECTOR:
            continue
        cur = s["currency"]
        if cur == "₺" and not fx:
            continue

        e1, e2, eb = s["entry_1"], s["entry_2"], s["entry_breakout"]
        stop = float(s["stop_loss"])
        if not (0 < stop < e2 < e1 < price < eb):
            continue
        stop_frac = (price - stop) / price
        max_sf = MAX_STOP_FRAC
        if not (0.045 <= stop_frac <= max_sf):
            continue
        tp1 = float(s.get("tp1") or 0)
        if tp1 < price * 1.10 or ((tp1 - price) / max(price - stop, 1e-9)) < 1.50:
            continue

        avail_cash = max(0.0, st["cash"] - rocket_reserve)
        council_boost = (s.get("council_evaluated") and str(s.get("council_verdict") or "").upper() == "ONAY" and int(s.get("council_confidence") or 0) >= 75)
        if selective_bear_mode:
            pos_cap = equity * (0.24 if council_boost else 0.20) * dd_mult * size_mult
        elif tact_only and float(max_active_exposure_frac or 0) <= 0.42:
            pos_cap = min(equity * 0.24, 240.0) * dd_mult * size_mult
        elif tact_only:
            pos_cap = equity * (0.31 if council_boost else 0.26) * dd_mult * size_mult
        else:
            pos_cap = equity * max(MAX_POSITION_FRAC, 0.30) * dd_mult * size_mult
        risk_budget = (equity * max(RISK_PER_TRADE, 0.030) * dd_mult * size_mult) / stop_frac
        budget = min(pos_cap, risk_budget, avail_cash, eff_exposure_cap - exposure)
        if budget < min_budget:
            continue
        stock_slots += 1

        tags = []
        if s.get("orb_breakout"):
            tags.append("🚀ORB")
        if s.get("oversold_bounce"):
            tags.append("🔄Dönüş")
        if s.get("squeeze_candidate"):
            tags.append("🔥Squeeze")
        if s.get("rs_leader"):
            tags.append("💪RS-Lider")
        opt_d = s.get("options") if isinstance(s.get("options"), dict) else {}
        if opt_d.get("score_delta", 0) > 0:
            tags.append("⚡Opsiyon")
        if s.get("score", 0) >= 90:
            tags.append("🎯Skor90+")
        if str(s.get("news_verdict") or "").upper() == "AL" or s.get("news_catalyst") == "BULL":
            tags.append("📰Haber-AL")
        if s.get("pead_breakout"):
            tags.append("📈PEAD-Bilanço")
        if s.get("ml_model_ready"):
            tags.append(f"🧠ML%{s.get('ml_prob_pct', 50):.0f}")
        if s.get("council_evaluated") and str(s.get("council_verdict") or "").upper() == "ONAY":
            tags.append("👑Konsey")

        st["seq"] += 1
        pid = f"P{st['seq']}"
        ttl = PLAN_TTL_CRYPTO if s["category"] == "KRİPTO" else PLAN_TTL_DEFAULT
        plan = {
            "id": pid, "symbol": sym, "short": s["short"], "category": s["category"],
            "sector": sec, "currency": cur, "tv_symbol": s.get("tv_symbol", ""), "score": s["score"],
            "tags": tags, "created": int(now), "expires": int(now + ttl), "price_at_plan": price,
            "stop": stop, "tp1": s["tp1"], "tp2": s["tp2"], "tp3": s["tp3"],
            "reserved": round(budget, 4), "budget": round(budget, 2),
            "news_verdict": s.get("news_verdict", "AL" if s.get("news_catalyst") == "BULL" else ""),
            "news_reason": s.get("news_reason", ""),
            "latest_news": s.get("latest_news", ""),
            "entry_candle_feats": s.get("candle_feats"),
            "entry_patterns": list(s.get("candle_patterns") or []),
            "ml_prob_pct": s.get("ml_prob_pct"),
            "council_confidence": s.get("council_confidence"),
            "council_summary": s.get("council_summary", ""),
            "tiers": [
                {"kind": "market", "price": price, "usd": round(budget, 4), "filled": False},
            ],
        }
        plan["reserved"] = round(sum(t["usd"] for t in plan["tiers"]), 4)
        st["cash"] -= plan["reserved"]
        st["plans"].append(plan)
        slots += 1
        exposure += plan["reserved"]
        cat_count[s["category"]] = cat_count.get(s["category"], 0) + 1
        if sec != "Diğer":
            sec_count[sec] = sec_count.get(sec, 0) + 1
        extra_lines = []
        if s.get("orb_breakout"):
            extra_lines.append(f"🚀 ORB Açılış Kırılımı (>${s.get('orb_high')})")
        if s.get("pead_breakout"):
            extra_lines.append("📈 PEAD Bilanço Sonrası Kurumsal Dalga")
        if opt_d.get("summary"):
            extra_lines.append(f"📊 {opt_d['summary']}")
        if s.get("council_summary"):
            extra_lines.append(f"👑 *AI Konsey (%{s.get('council_confidence','-')} · ML %{s.get('ml_prob_pct','-')}):* _{s['council_summary'][:95]}_")
        if s.get("news_reason"):
            nv_lbl = s.get("news_verdict") or "KARAR"
            extra_lines.append(f"📰 *Haber Kararı ({nv_lbl}):* _{s['news_reason'][:95]}_")
        if s.get("latest_news"):
            nb = s.get("news_bias", "HABER")
            extra_lines.append(f"🗞️ {nb}: _{s['latest_news'][:90]}_")
        extra_txt = ("\n" + "\n".join(extra_lines)) if extra_lines else ""
        events.append(
            f"📝 *YENİ GÜNLÜK AL-SAT GİRİŞİ — {s['short']}* ({sec} · Skor {s['score']}/100)\n"
            f"Fiyat: `{_fmt(price, cur)}` | Bütçe: `{budget:.2f}$` (Tek temiz emir · -1.50$ komisyon)\n"
            f"🛑 Stop: `{_fmt(stop, cur)}` (-%{stop_frac * 100:.1f}) | 🎯 TP1 (%40) `{_fmt(s['tp1'], cur)}` | Kalan %60: Zirveden -%{PEAK_TRAIL_PCT*100:.1f} İzleyen Stop{extra_txt}")
        _log(st, f"PLAN {s['short']} skor {s['score']} bütçe {budget:.0f}$ (tek emir)")


# ---------------- İSTATİSTİK ----------------
def compute_stats(st):
    closed = st["closed"]
    n = len(closed)
    wins = [c for c in closed if c["pnl_usd"] > 0]
    losses = [c for c in closed if c["pnl_usd"] <= 0]
    gross_win = sum(c["pnl_usd"] for c in wins)
    gross_loss = -sum(c["pnl_usd"] for c in losses)
    stats = {
        "closed_count": n,
        "win_rate": round(len(wins) / n * 100, 1) if n else None,
        "avg_win": round(gross_win / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else (None if not wins else 99.0),
        "avg_r": round(sum(c["r"] for c in closed) / n, 2) if n else None,
        "realized_pnl": round(sum(c["pnl_usd"] for c in closed), 2),
    }
    curve = [v for _, v in st["equity_curve"]]
    mdd = 0.0
    if curve:
        peak = curve[0]
        for v in curve:
            peak = max(peak, v)
            if peak > 0:
                mdd = max(mdd, (peak - v) / peak)
    stats["max_drawdown_pct"] = round(mdd * 100, 2)

    by_cat, by_bucket = {}, {}
    for c in closed:
        d = by_cat.setdefault(c["category"], {"n": 0, "pnl": 0.0, "wins": 0})
        d["n"] += 1
        d["pnl"] += c["pnl_usd"]
        d["wins"] += 1 if c["pnl_usd"] > 0 else 0
        b = "90+" if c["score"] >= 90 else ("75-89" if c["score"] >= 75 else "65-74")
        e = by_bucket.setdefault(b, {"n": 0, "pnl": 0.0, "wins": 0})
        e["n"] += 1
        e["pnl"] += c["pnl_usd"]
        e["wins"] += 1 if c["pnl_usd"] > 0 else 0
    for dct in (by_cat, by_bucket):
        for v in dct.values():
            v["pnl"] = round(v["pnl"], 2)
            v["win_rate"] = round(v["wins"] / v["n"] * 100, 1) if v["n"] else None
    stats["by_category"] = by_cat
    stats["by_score_bucket"] = by_bucket

    sp, lp = st["start_prices"], st["last_prices"]
    rets = [(lp[k] / sp[k] - 1) * 100 for k in sp if k in lp and sp[k] > 0]
    stats["bench_universe_pct"] = round(sum(rets) / len(rets), 2) if rets else None
    btc0, btc1 = sp.get("BTCUSDT"), lp.get("BTCUSDT")
    stats["bench_btc_pct"] = round((btc1 / btc0 - 1) * 100, 2) if btc0 and btc1 else None
    return stats


def get_dashboard(now=None):
    with _lock:
        st = load_state()
    fx = st.get("fx") or 1
    equity = _equity(st, fx)
    positions = []
    unreal = 0.0
    for pos in st["positions"]:
        price = st["last_prices"].get(pos["symbol"], pos["avg_entry"])
        value = _pos_value_usd(pos, price, fx)
        pnl = value + pos["proceeds_usd"] - pos["invested_usd"]
        unreal += pnl
        positions.append({
            "short": pos["short"], "category": pos["category"], "currency": pos["currency"],
            "score": pos["score"], "avg_entry": pos["avg_entry"], "price": price,
            "stop": pos.get("underlying_stop") if pos.get("is_option") else pos["stop"],
            "tp1": pos["tp1"], "tp2": pos["tp2"], "tp3": pos["tp3"],
            "tp_hit": pos["tp_hit"], "value_usd": round(value, 2),
            "invested_usd": round(pos["invested_usd"], 2), "pnl_usd": round(pnl, 2),
            "pnl_pct": round(pnl / pos["invested_usd"] * 100, 2) if pos["invested_usd"] else 0,
            "opened": pos["opened"], "tv_symbol": pos.get("tv_symbol", ""),
            "is_option": bool(pos.get("is_option")), "underlying": pos.get("underlying", ""),
            "side": pos.get("side", ""),
        })
    plans = []
    for p in st["plans"]:
        price = st["last_prices"].get(p["symbol"], p["price_at_plan"])
        plans.append({
            "short": p["short"], "category": p["category"], "currency": p["currency"],
            "score": p["score"], "price": price, "budget": p["budget"],
            "tiers": [{"kind": t["kind"], "price": t["price"], "filled": t["filled"]} for t in p["tiers"]],
            "stop": p["stop"], "expires": p["expires"],
        })
    curve = st["equity_curve"]
    if len(curve) > 240:
        step = len(curve) / 240.0
        curve = [curve[int(i * step)] for i in range(240)] + [curve[-1]]
    now = now or time.time()
    next_reb_days = 0.0
    last_reb = float(st.get("last_core_rebalance", 0) or 0)
    if last_reb > 0:
        next_reb_days = round(max(0.0, (last_reb + CORE_REBALANCE_DAYS * 86400 - now) / 86400.0), 1)
    return {
        "initial": st["initial"],
        "strategy": st.get("strategy", PAPER_STRATEGY),
        "next_rebalance_days": next_reb_days,
        "equity": round(equity, 2),
        "return_pct": round((equity / st["initial"] - 1) * 100, 2),
        "cash": round(st["cash"], 2),
        "reserved": round(sum(p["reserved"] for p in st["plans"]), 2),
        "unrealized_pnl": round(unreal, 2),
        "total_commissions_usd": round(st.get("total_commissions_usd", 0.0), 2),
        "fx": st.get("fx"),
        "started": st["created"],
        "days_running": round((now - st["created"]) / 86400.0, 2),
        "last_scan": st.get("last_scan", 0),
        "positions": positions,
        "plans": plans,
        "closed": list(reversed(st["closed"][-40:])),
        "equity_curve": curve,
        "stats": compute_stats(st),
        "log": list(reversed(st["log"][-25:])),
        "ai_brain": _summarize_brain_safe(st.get("ai_brain")),
        "guards": {
            "brain_ready": _is_brain_ready_safe(st.get("ai_brain")),
            "daily_cb_active": (st.get("circuit_breaker_date") == datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d")),
            "pause_until": float(st.get("pause_until") or 0),
            "option_pause_until": float(st.get("option_pause_until") or 0),
            "consec_opt_losses": int(st.get("consec_opt_losses") or 0),
            "weekly_half_active": (st.get("weekly_half_size_key") == datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-W%W")),
            "week_ret_pct": round((equity / max(float(st.get("week_start_equity") or st["initial"]), 1e-6) - 1.0) * 100.0, 2),
        },
        "config": {"min_score": MIN_SCORE, "max_open": MAX_OPEN, "risk_per_trade_pct": RISK_PER_TRADE * 100,
                   "fee_pct": FEE * 100, "slip_pct": SLIP * 100},
    }


def _summarize_brain_safe(brain):
    try:
        try:
            import ai_council
        except ImportError:
            from src import ai_council
        return ai_council.summarize_brain(brain)
    except Exception:
        return {}


def _summary_text(st, fx, weekly=False):
    eq = _equity(st, fx)
    stats = compute_stats(st)
    wr = f"%{stats['win_rate']}" if stats["win_rate"] is not None else "-"
    header = "📅 *SANAL PORTFÖY HAFTALIK RAPOR*" if weekly else "📊 *SANAL PORTFÖY GÜNLÜK RAPOR*"
    tot_comm = st.get("total_commissions_usd", 0.0)
    lines = [
        header,
        f"💰 Net Varlık: `{eq:.2f}$` ({(eq / st['initial'] - 1) * 100:+.2f}%) | Nakit: `{st['cash']:.2f}$`",
        f"💸 Toplam Komisyon: `-{tot_comm:.2f}$` (Emir başı `{COMMISSION_PER_ORDER:.2f}$` + %0.05 borsa kesintisi)",
        f"📈 Açık: {len(st['positions'])} | Bekleyen: {len(st['plans'])} | Kapanan: {stats['closed_count']} | Kazanma: {wr}",
        f"📏 Kıyas → NASDAQ Evren: {stats['bench_universe_pct']}%",
    ]

    if st["positions"]:
        lines.append("\n🟢 *Açık Pozisyonlar:*")
        for pos in st["positions"]:
            c = pos["currency"]
            p = st["last_prices"].get(pos["symbol"], pos["avg_entry"])
            val = _pos_value_usd(pos, p, fx)
            pnl = val + pos["proceeds_usd"] - pos["invested_usd"]
            if pos.get("is_option"):
                lines.append(
                    f"• *{pos['short']}* ({pos['category']} · {int(pos['qty'])} kontrat) | Giriş `{_fmt(pos['avg_entry'], c)}` → `{_fmt(p, c)}` (`{pnl:+.2f}$`)\n"
                    f"  🛑 Dayanak Stop ({pos['underlying']}): `${pos['underlying_stop']:.2f}` | 🎯 Dayanak TP1: `${pos['underlying_tp1']:.2f}`"
                )
            else:
                lines.append(
                    f"• *{pos['short']}* ({pos['category']}) | Giriş `{_fmt(pos['avg_entry'], c)}` → `{_fmt(p, c)}` (`{pnl:+.2f}$`)\n"
                    f"  🛑 Stop: `{_fmt(pos['stop'], c)}` | 🎯 TP1 `{_fmt(pos['tp1'], c)}` / TP2 `{_fmt(pos['tp2'], c)}` / TP3 `{_fmt(pos['tp3'], c)}`"
                )

    if st["plans"]:
        lines.append("\n📝 *Bekleyen Emir Planları:*")
        for pl in st["plans"]:
            c = pl["currency"]
            tiers = pl.get("tiers", [])
            t_str = " | ".join(f"{t['kind'].upper()} `{_fmt(t['price'], c)}`" for t in tiers)
            lines.append(
                f"• *{pl['short']}* ({pl['category']} · Skor {pl['score']}/100 · `{pl['budget']:.0f}$`)\n"
                f"  📥 {t_str} | 🛑 Stop `{_fmt(pl['stop'], c)}`"
            )

    window_sec = 7 * 86400 if weekly else 86400
    cutoff = time.time() - window_sec
    recent_closed = [c for c in st["closed"] if c.get("closed", 0) >= cutoff]
    if recent_closed:
        period_lbl = "Son 7 Gün" if weekly else "Bugün"
        tot_pnl = sum(c["pnl_usd"] for c in recent_closed)
        lines.append(f"\n✅ *{period_lbl} Kapanan İşlemler ({len(recent_closed)} adet · `{tot_pnl:+.2f}$`):*")
        for cl in recent_closed[-10:]:
            icon = "✅" if cl["pnl_usd"] >= 0 else "🔻"
            lines.append(f"{icon} *{cl['short']}* ({cl['reason']}): `{cl['pnl_usd']:+.2f}$` ({cl['pnl_pct']:+.1f}%)")

    if weekly and recent_closed:
        try:
            try:
                import chart_ai
            except ImportError:
                from src import chart_ai
            ai_auto = chart_ai.generate_weekly_ai_autopsy(recent_closed, stats)
            if ai_auto:
                lines.append(ai_auto)
        except Exception:
            pass

    lines.append("\n_Sanal simülasyon, gerçek para değildir._")
    return "\n".join(lines)


def build_report(weekly=False):
    """Telegram /sanal veya /rapor komutu için anlık tam rapor üretir."""
    with _lock:
        st = load_state()
    fx = st.get("fx") or _get_fx(st) or 1
    return _summary_text(st, fx, weekly=weekly)


def build_scorecard():
    """OPT tarzı şeffaf Sinyal Karnesi (/karne): Kazanma oranı, Rekor Hisseler ve Rozet Bazlı Performans."""
    with _lock:
        st = load_state()
    fx = st.get("fx") or _get_fx(st) or 1
    eq = _equity(st, fx)
    stats = compute_stats(st)
    ret_pct = (eq / st["initial"] - 1.0) * 100.0 if st["initial"] else 0.0
    wr = f"%{stats['win_rate']}" if stats["win_rate"] is not None else "Henüz yok"
    pf = f"{stats['profit_factor']}" if stats["profit_factor"] is not None else "-"
    tot_comm = st.get("total_commissions_usd", 0.0)

    closed = st.get("closed", [])
    real_closed = [c for c in closed if "ROTASYON" not in str(c.get("reason", ""))]
    real_wins = [c for c in real_closed if c.get("pnl_usd", 0) > 0]
    real_line = (
        f"🎯 Gerçek Strateji (Eski Bug Hariç): `{len(real_wins)}/{len(real_closed)}` (`%{round(len(real_wins)/len(real_closed)*100,1)}`)"
        if (real_closed and len(real_closed) != len(closed)) else ""
    )

    lines = [
        "🏆 *NASDAQ BOT SİNYAL KARNESİ (ŞEFFAF RAPOR)*",
        f"💰 Net Varlık: `{eq:.2f}$` (`{ret_pct:+.2f}%`) | 💸 Komisyon: `-{tot_comm:.2f}$`",
        f"📊 Kapanan İşlem: `{stats['closed_count']}` | Toplam Kazanma: `{wr}` | Profit Factor: `{pf}`",
    ]
    if real_line:
        lines.append(real_line)
    lines.append(f"📉 Maks. Düşüş (Drawdown): `-%{stats['max_drawdown_pct']}`")
    winners = sorted([c for c in closed if c.get("pnl_usd", 0) > 0], key=lambda x: -x.get("pnl_pct", 0))
    if winners:
        lines.append("\n🚀 *Rekor Kıran Kapanan İşlemler:*")
        for w in winners[:5]:
            c = w.get("currency", "$")
            lines.append(
                f"• *{w['short']}* `{_fmt(w['avg_entry'], c)}` → `{_fmt(w['exit_price'], c)}` "
                f"(`{w['pnl_pct']:+.1f}%` · `{w['pnl_usd']:+.2f}$` · {w['reason']})"
            )

    # Açık Pozisyonların Anlık Durumu
    if st["positions"]:
        lines.append("\n📈 *Açık Pozisyonlar (Canlı):*")
        for pos in st["positions"]:
            c = pos["currency"]
            p = st["last_prices"].get(pos["symbol"], pos["avg_entry"])
            val = _pos_value_usd(pos, p, fx)
            pnl = val + pos["proceeds_usd"] - pos["invested_usd"]
            pct = (pnl / pos["invested_usd"] * 100.0) if pos["invested_usd"] else 0.0
            icon = "🟢" if pnl >= 0 else "🔴"
            lines.append(f"{icon} *{pos['short']}* `{_fmt(pos['avg_entry'], c)}` → `{_fmt(p, c)}` (`{pct:+.1f}%` · `{pnl:+.2f}$`)")

    # Rozet Bazlı Performans (hangi sinyal gerçekten para kazandırıyor?)
    by_tag = {}
    for cl in closed:
        for tg in cl.get("tags", []):
            d = by_tag.setdefault(tg, {"n": 0, "wins": 0, "pnl": 0.0})
            d["n"] += 1
            d["wins"] += 1 if cl.get("pnl_usd", 0) > 0 else 0
            d["pnl"] += cl.get("pnl_usd", 0)
    if by_tag:
        lines.append("\n🧠 *Rozet Bazlı Sinyal Performansı:*")
        for tg, d in sorted(by_tag.items(), key=lambda kv: -kv[1]["pnl"]):
            twr = round(d["wins"] / d["n"] * 100.0, 0)
            lines.append(f"• {tg}: `{d['n']}` işlem | Kazanma `%{twr:.0f}` | Net `{d['pnl']:+.2f}$`")

    # Son Kapananlar (kayıplar dahil şeffaf)
    if closed:
        lines.append("\n📋 *Son 5 Kapanan İşlem:*")
        for cl in closed[-5:]:
            ic = "✅" if cl["pnl_usd"] >= 0 else "🔻"
            lines.append(f"{ic} *{cl['short']}* ({cl['reason']}): `{cl['pnl_usd']:+.2f}$` (`{cl['pnl_pct']:+.1f}%`)")

    lines.append("\n_Gerçek $1.50/emir komisyon + kayma dahil sanal karne. Yatırım tavsiyesi değildir._")
    return "\n".join(lines)


def watch_positions(live_prices, notify=None, now=None, extended_hours=False, option_quotes=None):
    """
    Hafif pozisyon bekçisi (tarama yapmaz, yeni plan açmaz):
    yalnızca açık pozisyon/planların canlı fiyatıyla stop, kâr kilidi, TP ve opsiyon çıkışını işler.
    Durum sadece anlamlı bir değişiklik olursa kaydedilir (gereksiz commit üretmez).
    """
    global _active_slip
    prices = {}
    for sym, px in (live_prices or {}).items():
        try:
            v = float(px)
        except Exception:
            continue
        if v > 0:
            prices[sym] = {"symbol": sym, "price": v}
    if not prices and not option_quotes:
        return None
    _active_slip = SLIP_EXTENDED if extended_hours else SLIP
    with _lock:
        st = load_state()
        now = now or time.time()
        events = []
        fx = _get_fx(st)
        snap = {p["id"]: (p["stop"], p.get("peak_price", 0.0), p.get("opt_trail_stop", 0.0)) for p in st["positions"]}
        n_closed = len(st["closed"])
        _manage_positions(st, prices, fx, now, events, allow_new_entries=False, option_quotes=option_quotes, extended_hours=extended_hours)
        _process_plans(st, prices, fx, now, events)
        significant = bool(events) or len(st["closed"]) != n_closed
        if not significant:
            for p in st["positions"]:
                old_stop, old_peak, old_tr = snap.get(p["id"], (p["stop"], 0.0, 0.0))
                if (
                    p["stop"] > old_stop + 1e-9
                    or p.get("opt_trail_stop", 0.0) > old_tr + 1e-9
                    or p.get("peak_price", 0.0) > old_peak * 1.015 + 1e-9
                ):
                    significant = True
                    break
        if significant:
            st["fx"] = fx
            for sym, s in prices.items():
                st["last_prices"][sym] = s["price"]
            for csym, oq in (option_quotes or {}).items():
                mp = oq.get("mid") or oq.get("last")
                if mp and mp > 0:
                    st["last_prices"][csym] = mp
            equity = _equity(st, fx)
            st["equity_curve"].append([int(now), round(equity, 2)])
            st["equity_curve"] = st["equity_curve"][-MAX_CURVE_POINTS:]
            save_state(st)

    _dispatch_events(events, notify)
    return {"events": len(events), "saved": significant}


def process_scan(
    setups, notify=None, now=None, market_open=True, regime_scale=1.0,
    allow_new_entries=True, extended_hours=False,
    allow_put_entries=False, option_quotes=None, option_selector=None,
    max_active_exposure_frac=None, max_opt_slots=None, max_stk_slots=None,
    allow_rocket_entries=None, allow_premarket_scalp=False, premarket_candidates=None,
    allow_selective_longs=False, allow_news_puts=False,
):
    """Her tarama sonrası çağrılır: borsa açıksa hisse+opsiyon pozisyonlarını yönetir ve yeni giriş açar."""
    global _active_slip
    if not setups and not premarket_candidates:
        return None
    _active_slip = SLIP_EXTENDED if extended_hours else SLIP
    allow_after = os.getenv("PAPER_ALLOW_AFTER_HOURS", "0") == "1"
    can_execute = bool(market_open or allow_after)
    with _lock:
        st = load_state()
        st["strategy"] = PAPER_STRATEGY
        now = now or time.time()
        events = []
        fx = _get_fx(st)
        st["fx"] = fx
        prices = {s["symbol"]: s for s in (setups or [])}
        for s in (setups or []):
            st["start_prices"].setdefault(s["symbol"], s["price"])
            st["last_prices"][s["symbol"]] = s["price"]
        for c in (premarket_candidates or []):
            prices[c["symbol"]] = c
            st["start_prices"].setdefault(c["symbol"], c["price"])
            st["last_prices"][c["symbol"]] = c["price"]
        for csym, oq in (option_quotes or {}).items():
            mp = oq.get("mid") or oq.get("last")
            if mp and mp > 0:
                st["last_prices"][csym] = mp

        utc = datetime.fromtimestamp(now, tz=timezone.utc)
        date_str = utc.strftime("%Y-%m-%d")
        week_key = utc.strftime("%Y-W%W")
        if st.get("day_start_date") != date_str:
            st["day_start_date"] = date_str
            st["day_start_equity"] = _equity(st, fx)
        if st.get("week_start_key") != week_key:
            st["week_start_key"] = week_key
            st["week_start_equity"] = _equity(st, fx)

        if can_execute:
            pre_eq = _equity(st, fx)
            pre_base = st.get("day_start_equity") or st["initial"]
            pre_ret = (pre_eq / pre_base - 1.0) if pre_base > 0 else 0.0
            cb_active_today = (st.get("circuit_breaker_date") == date_str)
            can_open_now = bool((allow_new_entries or allow_selective_longs) and (not extended_hours) and (not cb_active_today) and pre_ret > -DAILY_MAX_LOSS_FRAC and now >= float(st.get("pause_until", 0) or 0))
            _manage_positions(st, prices, fx, now, events, allow_new_entries=can_open_now, option_quotes=option_quotes, extended_hours=extended_hours)
            _process_plans(st, prices, fx, now, events)

            # Günlük maksimum zarar devre kesici (-%10): bir kez tetiklendi mi gün sonuna kadar KESİN kilitli kalır
            cur_eq = _equity(st, fx)
            day_base = st.get("day_start_equity") or st["initial"]
            day_ret = (cur_eq / day_base - 1.0) if day_base > 0 else 0.0
            week_base = float(st.get("week_start_equity") or st["initial"])
            week_ret = (cur_eq / week_base - 1.0) if week_base > 0 else 0.0
            if week_ret <= -WEEKLY_DD_HALF_FRAC and st.get("weekly_half_size_key") != week_key:
                st["weekly_half_size_key"] = week_key
                events.append(
                    f"🛡️ *HAFTALIK -{int(WEEKLY_DD_HALF_FRAC*100)}% KORUMA AKTİF*\n"
                    f"Haftalık değişim: `{week_ret*100:.2f}%` — bu hafta yeni pozisyon boyutları yarıya (%50) indirildi."
                )
                _log(st, f"HAFTALIK YARI BOYUT AKTİF ({week_ret*100:.2f}%)")
            weekly_half_active = (st.get("weekly_half_size_key") == week_key)
            eff_rkt = bool(allow_new_entries if allow_rocket_entries is None else allow_rocket_entries)
            eff_sel = bool(allow_selective_longs and not allow_new_entries)
            eff_puts = bool((allow_put_entries or allow_news_puts) and ALLOW_PUT_OPTIONS)
            if day_ret <= -DAILY_MAX_LOSS_FRAC or cb_active_today:
                if not cb_active_today:
                    st["circuit_breaker_date"] = date_str
                    cb_active_today = True
                    events.append(
                        f"🛡️ *GÜNLÜK ZARAR DEVRE KESİCİ AKTİF*\n"
                        f"Günlük değişim: `{day_ret*100:.2f}%` (Limit: `-{DAILY_MAX_LOSS_FRAC*100:.1f}%`)\n"
                        f"Bugün yeni alım durduruldu; açık pozisyonların stop/TP takibi devam eder."
                    )
                    _log(st, f"DEVRE KESİCİ AKTİF ({day_ret*100:.2f}%)")
            elif now >= float(st.get("pause_until", 0) or 0) and (
                allow_new_entries
                or eff_sel
                or eff_rkt
                or eff_puts
                or (allow_premarket_scalp and PREMARKET_SCALP_ENABLED)
            ):
                if allow_premarket_scalp and PREMARKET_SCALP_ENABLED and premarket_candidates:
                    _create_premarket_scalp_slot(st, premarket_candidates, fx, now, events)
                    _process_plans(st, prices, fx, now, events)
                if not extended_hours:
                    if allow_new_entries or eff_sel:
                        _rotate_stagnant_if_needed(st, setups, prices, fx, now, events, max_stk_cap=max_stk_slots)
                    # 1) Önce IV-filtreli CALL (veya kötü piyasada ayrışan süper CALL + izinli ise PUT)
                    if option_selector and (allow_new_entries or eff_sel or eff_rkt or eff_puts):
                        _create_option_trades(
                            st, setups, fx, now, events, option_selector,
                            allow_calls=allow_new_entries,
                            allow_puts=(allow_put_entries and ALLOW_PUT_OPTIONS),
                            allow_news_puts=(allow_news_puts and ALLOW_PUT_OPTIONS),
                            regime_scale=regime_scale, max_opt_cap=max_opt_slots,
                            max_active_exposure_frac=max_active_exposure_frac,
                            allow_decoupled_calls=(not allow_new_entries and (eff_sel or eff_rkt)),
                            weekly_half_active=weekly_half_active,
                        )
                    # 2) Ardından ana trend teyitli NASDAQ Hisse planları (boğa veya seçici ayı) + kalan aktif boşlukta Erken Roket
                    if allow_new_entries:
                        _create_plans(
                            st, setups, fx, now, events, regime_scale=regime_scale,
                            max_stk_cap=max_stk_slots, max_active_exposure_frac=max_active_exposure_frac,
                            selective_bear_mode=False, weekly_half_active=weekly_half_active,
                        )
                    elif eff_sel:
                        _create_plans(
                            st, setups, fx, now, events, regime_scale=regime_scale,
                            max_stk_cap=max_stk_slots, max_active_exposure_frac=max_active_exposure_frac,
                            selective_bear_mode=True, weekly_half_active=weekly_half_active,
                        )
                    if ROCKET_SLOT_ENABLED and (allow_new_entries or eff_rkt):
                        _create_rocket_slot(
                            st, setups, fx, now, events,
                            regime_scale=(regime_scale if allow_new_entries else min(float(regime_scale or 1.0), 0.75)),
                            max_active_exposure_frac=max_active_exposure_frac,
                        )
                    if allow_new_entries or eff_sel or eff_rkt:
                        _process_plans(st, prices, fx, now, events)

        equity = _equity(st, fx)
        st["equity_curve"].append([int(now), round(equity, 2)])
        st["equity_curve"] = st["equity_curve"][-MAX_CURVE_POINTS:]
        st["last_scan"] = int(now)

        utc = datetime.fromtimestamp(now, tz=timezone.utc)
        date_str = utc.strftime("%Y-%m-%d")
        week_key = utc.strftime("%Y-W%W")
        if notify and utc.hour >= SUMMARY_HOUR_UTC and st["last_summary_date"] != date_str:
            events.append(_summary_text(st, fx, weekly=False))
            st["last_summary_date"] = date_str
        # Haftalık rapor: Pazar günleri 21:00 TR (UTC 18:00)
        if notify and utc.weekday() == 6 and utc.hour >= SUMMARY_HOUR_UTC and st.get("last_weekly_key") != week_key:
            events.append(_summary_text(st, fx, weekly=True))
            st["last_weekly_key"] = week_key

        save_state(st)

    if events and notify:
        _dispatch_events(events, notify)
    return {"equity": equity, "events": len(events)}


def _dispatch_events(events, notify):
    """Telegram 4096 karakter sınırına uyarak olay bildirimlerini gruplar ve iletir."""
    if not events or not notify:
        return
    chunk, size = [], 0
    for ev in events:
        if size + len(ev) > 3500 and chunk:
            try:
                notify("\n\n".join(chunk))
            except Exception:
                pass
            chunk, size = [], 0
        chunk.append(ev)
        size += len(ev) + 2
    if chunk:
        try:
            notify("\n\n".join(chunk))
        except Exception:
            pass


def process_core_etf_scan(
    etf_data, notify=None, now=None, market_open=True, allow_new_entries=True,
    extended_hours=False, alloc_frac=0.98, record_curve=True,
):
    """
    10 yıllık testte kanıtlanmış (CAGR +%17.7, PF 8.01, %65.7 WR) Dual-Momentum Çekirdek ETF motoru:
    - Evren: QQQ (NASDAQ-100), SMH (Yarı İletken/AI), GLD (Altın) | Güvenli Kıyas: SHY (ABD Hazine)
    - Aylık Rotasyon (30 gün) / İlk Kurulum: Trend (SMA150) + SHY üstü en güçlü Top 2 ETF'e girer
    - Haftalık Güvenlik Kontrolü (7 gün): Fiyat SMA150*(1-%1.5) altına sarkarsa nakde geçer
    - Tam komisyon ($1.50/emir + %0.05 kesinti + kayma) simülasyonu
    """
    global _active_slip
    _active_slip = SLIP_EXTENDED if extended_hours else SLIP
    allow_after = os.getenv("PAPER_ALLOW_AFTER_HOURS", "0") == "1"
    can_execute = bool((market_open or allow_after) and allow_new_entries)

    with _lock:
        st = load_state()
        st["strategy"] = PAPER_STRATEGY
        now = now or time.time()
        events = []
        fx = _get_fx(st)
        st["fx"] = fx

        if not etf_data or not etf_data.get("ok"):
            _log(st, f"CORE ETF veri eksik: {(etf_data or {}).get('error', 'yok')}")
            st["last_scan"] = int(now)
            save_state(st)
            return {"equity": _equity(st, fx), "events": 0, "ok": False}

        assets = etf_data.get("assets", {})
        ranked = etf_data.get("ranked", [])
        for sym, a in assets.items():
            px = float(a["price"])
            st["start_prices"].setdefault(sym, px)
            st["last_prices"][sym] = px

        for pos in st["positions"]:
            if pos.get("is_core_etf") and pos["symbol"] in assets:
                a = assets[pos["symbol"]]
                pos["stop"] = a["stop_level"]
                pos["peak_price"] = max(pos.get("peak_price", a["price"]), a["price"])

        utc = datetime.fromtimestamp(now, tz=timezone.utc)
        date_str = utc.strftime("%Y-%m-%d")
        week_key = utc.strftime("%Y-W%W")
        if st.get("day_start_date") != date_str:
            st["day_start_date"] = date_str
            st["day_start_equity"] = _equity(st, fx)
        if st.get("week_start_key") != week_key:
            st["week_start_key"] = week_key
            st["week_start_equity"] = _equity(st, fx)

        if can_execute:
            held_map = {p["symbol"]: p for p in st["positions"] if p.get("is_core_etf")}
            last_reb = float(st.get("last_core_rebalance", 0) or 0)
            last_wk = float(st.get("last_core_weekly_check", 0) or 0)
            due_rebalance = (
                (last_reb == 0)
                or (len(held_map) == 0 and (now - last_reb) >= 86400)
                or ((now - last_reb) >= CORE_REBALANCE_DAYS * 86400)
            )
            due_weekly = (not due_rebalance) and ((now - last_wk) >= CORE_WEEKLY_CHECK_DAYS * 86400)

            if due_rebalance:
                targets = []
                for sym in ranked:
                    if len(targets) >= CORE_TOP_K:
                        break
                    a = assets.get(sym)
                    if not a:
                        continue
                    is_held = sym in held_map
                    ok = a["eligible_hold"] if is_held else a["eligible_new"]
                    if ok:
                        targets.append(sym)

                # Hedef dışı kalan Core ETF pozisyonlarını kapat
                for sym, pos in list(held_map.items()):
                    if sym not in targets and sym in assets:
                        _close_position(st, pos, assets[sym]["price"], fx, "🔄 AYLIK MOMENTUM ROTASYONU", now, events)

                # Boş slotlara yeni Top K ETF al
                eq_now = _equity(st, fx)
                slot_sz = eq_now * (float(alloc_frac) / max(CORE_TOP_K, 1))
                for sym in targets:
                    if _find_pos(st, sym):
                        continue
                    a = assets[sym]
                    price = float(a["price"])
                    budget = min(slot_sz, st["cash"])
                    if budget < 180.0 or price <= 0:
                        continue
                    fill_price = price * (1.0 + _active_slip)
                    fee_usd = budget * FEE
                    comm_usd = min(COMMISSION_PER_ORDER, budget * 0.20)
                    net_buy_usd = max(1.0, budget - fee_usd - comm_usd)
                    total_cost_fee = fee_usd + comm_usd
                    qty = net_buy_usd / fill_price
                    st["seq"] += 1
                    st["cash"] -= budget
                    st["total_commissions_usd"] = round(st.get("total_commissions_usd", 0.0) + total_cost_fee, 4)
                    stop_lvl = float(a["stop_level"])
                    pos = {
                        "id": st["seq"], "symbol": sym, "short": sym,
                        "category": "CORE ETF", "sector": a.get("name", "ETF"),
                        "currency": "$", "tv_symbol": f"NASDAQ:{sym}" if sym != "GLD" else "AMEX:GLD",
                        "score": 95, "opened": int(now), "qty": qty, "orig_qty": qty,
                        "cost_local": qty * fill_price, "invested_usd": budget, "proceeds_usd": 0.0,
                        "commissions_usd": total_cost_fee,
                        "tags": ["🛡️CoreETF", "📈DualMom"], "is_core_etf": True,
                        "avg_entry": fill_price, "stop": stop_lvl, "stop0": stop_lvl,
                        "tp1": round(fill_price * 1.25, 2), "tp2": round(fill_price * 1.50, 2),
                        "tp3": round(fill_price * 2.00, 2), "tp_hit": 0, "peak_price": fill_price,
                    }
                    st["positions"].append(pos)
                    events.append(
                        f"🛡️ *CORE ETF ROTASYON ALIŞI — {sym}* ({a['name']})\n"
                        f"Fiyat: `${fill_price:.2f}` | Bütçe: `{budget:.2f}$` (💸 Komisyon: `-{total_cost_fee:.2f}$`)\n"
                        f"📈 60/120g Mom: `+{a['mom_pct']:.1f}%` | SMA150: `${a['sma150']:.2f}` | 🛡️ Koruma Çıkışı: `< ${stop_lvl:.2f}`"
                    )
                    _log(st, f"CORE ALIŞ {sym} @ {fill_price:.2f} ({budget:.2f}$, mom +{a['mom_pct']:.1f}%)")

                st["last_core_rebalance"] = int(now)
                st["last_core_weekly_check"] = int(now)

            elif due_weekly and held_map:
                for sym, pos in list(held_map.items()):
                    a = assets.get(sym)
                    if not a:
                        continue
                    if not a["above_sma150_buf"]:
                        _close_position(st, pos, a["price"], fx, "🛡️ HAFTALIK SMA150 KORUMA ÇIKIŞI", now, events)
                st["last_core_weekly_check"] = int(now)

        equity = _equity(st, fx)
        if record_curve:
            st["equity_curve"].append([int(now), round(equity, 2)])
            st["equity_curve"] = st["equity_curve"][-MAX_CURVE_POINTS:]
            st["last_scan"] = int(now)

            week_key = utc.strftime("%Y-W%W")
            if notify and utc.hour >= SUMMARY_HOUR_UTC and st["last_summary_date"] != date_str:
                events.append(_summary_text(st, fx, weekly=False))
                st["last_summary_date"] = date_str
            if notify and utc.weekday() == 6 and utc.hour >= SUMMARY_HOUR_UTC and st.get("last_weekly_key") != week_key:
                events.append(_summary_text(st, fx, weekly=True))
                st["last_weekly_key"] = week_key

        save_state(st)

    _dispatch_events(events, notify)
    return {"equity": equity, "events": len(events), "ok": True}
