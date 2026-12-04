"""
Sanal (Paper) Portföy Motoru
- Gerçek para kullanmaz. 1500$ sanal sermaye ile tarama sonuçlarına göre otomatik al-sat simülasyonu yapar.
- Giriş: Kademeli limit emirler (%40 / %40 / kırılım %20). Çıkış: Stop-loss, TP1/TP2/TP3, zaman stopu.
- Gerçekçilik: komisyon + kayma (slippage), BIST için USD/TRY çevrimi, sadece anlık fiyatla dolum (ileriye bakma yok).
- Durum bir JSON dosyasında tutulur, bilgisayar/bulut yeniden başlasa da kaldığı yerden devam eder.
"""
import os
import json
import time
import threading
from datetime import datetime, timezone

# ---------------- AYARLAR (GÜNLÜK AL-SAT + GERÇEKÇİ KOMİSYON) ----------------
INITIAL_CAPITAL = float(os.getenv("PAPER_CAPITAL", "1500"))
MIN_SCORE = int(os.getenv("PAPER_MIN_SCORE", "78"))          # Sadece yüksek kaliteli (78+) sinyallere gir
MAX_OPEN = int(os.getenv("PAPER_MAX_POSITIONS", "7"))        # 7 slot: eski küçük pozisyonlar nakdi kilitlemesin
MAX_PER_CATEGORY = int(os.getenv("PAPER_MAX_PER_CATEGORY", "7"))
MAX_PER_SECTOR = int(os.getenv("PAPER_MAX_PER_SECTOR", "3")) # Aynı sektörden en fazla 3 hisse
RISK_PER_TRADE = float(os.getenv("PAPER_RISK_PER_TRADE", "0.04"))   # İşlem başına %4 risk
MAX_POSITION_FRAC = float(os.getenv("PAPER_MAX_POS_FRAC", "0.26"))  # Tek pozisyon en fazla sermayenin %26'sı
MAX_EXPOSURE_FRAC = float(os.getenv("PAPER_MAX_EXPOSURE", "1.00"))  # Sermayenin %100'üne kadar aktif kullanım (sınırsız)
COMMISSION_PER_ORDER = float(os.getenv("PAPER_COMMISSION_USD", "1.50"))  # Alış/satış başına sabit aracı kurum komisyonu ($1.50 — örn. Midas)
FEE = float(os.getenv("PAPER_FEE_RATE", "0.0005"))           # %0.05 borsa/SEC kesintisi
SLIP = float(os.getenv("PAPER_SLIP_RATE", "0.0007"))         # %0.07 ana seans spread/kayma
SLIP_EXTENDED = float(os.getenv("PAPER_SLIP_EXTENDED", "0.0030"))  # %0.30 Pre/After-Hours gerçekçi spread
_active_slip = SLIP
# Erken Roket slotu: canlı sonuç net zarar verdi (4 işlemde -$68.57) -> varsayılan KAPALI (PAPER_ROCKET_SLOT=1 ile açılır)
ROCKET_SLOT_ENABLED = os.getenv("PAPER_ROCKET_SLOT", "0") == "1"
# Stop mesafesi üst sınırı (eskiden %20'ydi; geniş stoplar tek işlemde $50-60 götürebiliyordu)
MAX_STOP_FRAC = float(os.getenv("PAPER_MAX_STOP_FRAC", "0.12"))
TIER_SPLIT = (1.00,)             # Tek temiz anlık giriş (emir bölüp 3x komisyon ödememek için)
PEAK_TRAIL_PCT = float(os.getenv("PAPER_PEAK_TRAIL", "0.025"))  # TP1 sonrası zirveden %2.5 sıkı izleyen stop
PLAN_TTL_CRYPTO = 1 * 86400
PLAN_TTL_DEFAULT = 1 * 86400     # Günlük al-sat: 24 saatte dolmayan bekleyen planlar iptal edilip nakit serbest kalır
MAX_HOLD = int(os.getenv("PAPER_MAX_HOLD_DAYS", "10")) * 86400
COOLDOWN_AFTER_CLOSE = 12 * 3600
DAILY_MAX_LOSS_FRAC = float(os.getenv("PAPER_DAILY_MAX_LOSS", "0.04"))  # Günlük -%4 zarar devre kesici
TRAIL_TRIGGER_PCT = float(os.getenv("PAPER_TRAIL_TRIGGER", "0.03"))     # +%3 kârda izleyen stop devreye girer
TRAIL_LOCK_PCT = float(os.getenv("PAPER_TRAIL_LOCK", "0.008"))          # Stop en az +%0.8 kâra kilitlenir
ROTATE_MIN_HOLD_SEC = 18 * 3600  # 18 saattir yerinde sayan hisse sıcak rokete yer açabilir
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
        "initial": INITIAL_CAPITAL,
        "cash": INITIAL_CAPITAL,
        "created": now,
        "last_scan": 0,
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
        "seq": 0,
    }


def load_state():
    with _lock:
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
            base = _new_state()
            for k, v in base.items():
                st.setdefault(k, v)
            return st
        except Exception:
            return _new_state()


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


def _equity(st, fx):
    total = st["cash"]
    for p in st["plans"]:
        total += p["reserved"]
    for pos in st["positions"]:
        price = st["last_prices"].get(pos["symbol"], pos.get("avg_entry", 0))
        total += _to_usd(pos["qty"] * price, pos["currency"], fx or 1)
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
def _sell(st, pos, qty, price, fx):
    qty = min(qty, pos["qty"])
    if qty <= 0:
        return 0.0
    sell_price = price * (1 - _active_slip)
    gross_usd = _to_usd(qty * sell_price, pos["currency"], fx)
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


def _close_position(st, pos, price, fx, reason, now, events):
    if pos["qty"] > 1e-12:
        _sell(st, pos, pos["qty"], price, fx)
    cur = pos["currency"]
    invested = pos["invested_usd"]
    pnl = pos["proceeds_usd"] - invested
    pnl_pct = (pnl / invested * 100.0) if invested > 0 else 0.0
    avg = pos["avg_entry"]
    risk_frac = max((avg - pos["stop0"]) / avg, 1e-9) if avg > 0 else 1e-9
    risk_usd = invested * risk_frac
    r_mult = pnl / risk_usd if risk_usd > 0 else 0.0
    st["closed"].append({
        "id": pos["id"], "symbol": pos["symbol"], "short": pos["short"],
        "category": pos["category"], "currency": cur, "score": pos["score"],
        "opened": pos["opened"], "closed": int(now),
        "hold_hours": round((now - pos["opened"]) / 3600.0, 1),
        "avg_entry": pos["avg_entry"], "exit_price": price,
        "invested_usd": round(invested, 2), "pnl_usd": round(pnl, 2),
        "pnl_pct": round(pnl_pct, 2), "r": round(r_mult, 2),
        "reason": reason, "tp_hit": pos["tp_hit"],
        "tags": pos.get("tags", []),
    })
    st["positions"] = [p for p in st["positions"] if p["id"] != pos["id"]]
    _cancel_plan_for_symbol(st, pos["symbol"])
    st["cooldown"][pos["symbol"]] = now
    # 3 Üst Üste Stop-Loss = 24 Saat Soğuma Modu
    if pnl < 0 and "STOP-LOSS" in str(reason).upper():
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
def _manage_positions(st, prices, fx, now, events):
    for pos in list(st["positions"]):
        s = prices.get(pos["symbol"])
        if not s:
            continue
        p = s["price"]
        cur = pos["currency"]

        # 1) Stop
        if p <= pos["stop"]:
            reason = {0: "STOP-LOSS", 1: "BAŞABAŞ STOP", 2: "İZLEYEN STOP"}.get(pos["tp_hit"], "STOP")
            _close_position(st, pos, p, fx, reason, now, events)
            continue

        # 2) Zaman stopu (sadece yatay/zararda kalan işlemlerde; kârdaki trendi kesme!)
        avg_e = pos.get("avg_entry", 0)
        if now - pos["opened"] > MAX_HOLD and (avg_e <= 0 or p < avg_e * 1.02):
            _close_position(st, pos, p, fx, f"ZAMAN STOPU ({MAX_HOLD // 86400} gün)", now, events)
            continue

        # 2b) Zirve takibi + Dinamik İzleyen Stop
        pos["peak_price"] = max(pos.get("peak_price", p), p)
        is_rkt = bool(pos.get("is_rocket"))
        trail_frac = 0.06 if is_rkt else PEAK_TRAIL_PCT
        if pos["tp_hit"] >= 1:
            # TP1 sonrası kalanı zirveden izleyen stopla koştur (roketlerde %6 geniş izleme -> +%100/+%200 trendi yakala!)
            trail_stop = pos["peak_price"] * (1.0 - trail_frac)
            if trail_stop > pos["stop"]:
                pos["stop"] = trail_stop
        elif avg_e > 0:
            # Kademeli Kâr Kilidi (Progressive Trailing): TP1 gelmeden bile büyük kârları geri verme!
            gain_frac = (p / avg_e) - 1.0
            lock_stop = None
            lock_lbl = ""
            if not is_rkt and gain_frac >= 0.10:
                lock_stop = avg_e * 1.07
                lock_lbl = "+%7.0"
            elif not is_rkt and gain_frac >= 0.07:
                lock_stop = avg_e * 1.04
                lock_lbl = "+%4.0"
            elif gain_frac >= (0.06 if is_rkt else TRAIL_TRIGGER_PCT):
                lock_stop = avg_e * (1.0 + TRAIL_LOCK_PCT)
                lock_lbl = f"+%{TRAIL_LOCK_PCT*100:.1f}"
            if lock_stop and lock_stop > pos["stop"]:
                pos["stop"] = lock_stop
                pos["profit_locked"] = True
                events.append(
                    f"🔒 *KÂR KİLİDİ YÜKSELTİLDİ — {pos['short']}*\n"
                    f"Fiyat: `{_fmt(p, cur)}` (+%{gain_frac*100:.1f}) | Yeni Stop: `{_fmt(lock_stop, cur)}` ({lock_lbl} kâr koruması)"
                )
                _log(st, f"KÂR KİLİDİ {pos['short']} ({lock_lbl}) stop -> {lock_stop:.4f}")

        # 3) Kâr al kademesi (Normalde %35, Rokette %30 TP1 sat -> kalan %65/%70 tavansız izleyen stopla koşar!)
        if pos["tp_hit"] == 0 and pos["qty"] > 1e-12 and p >= pos["tp1"]:
            take_frac = 0.30 if is_rkt else 0.35
            sell_qty = take_frac * pos["orig_qty"]
            usd = _sell(st, pos, sell_qty, p, fx)
            pos["tp_hit"] = 1
            pos["stop"] = max(pos["stop"], avg_e * 1.01, pos["peak_price"] * (1.0 - trail_frac))
            _cancel_plan_for_symbol(st, pos["symbol"])
            events.append(
                f"🎯 *SANAL KÂR AL TP1 (%{int(take_frac*100)}) — {pos['short']}*\n"
                f"Fiyat: `{_fmt(p, cur)}` | Satılan: `{usd:.2f}$` | Kalan %{int((1-take_frac)*100)} izleyen stop: `{_fmt(pos['stop'], cur)}` (zirveden -%{trail_frac*100:.1f})"
            )
            _log(st, f"TP1 (%{int(take_frac*100)}) {pos['short']} @ {p}")
            if pos["qty"] <= 1e-12:
                _close_position(st, pos, p, fx, "TP1 (tam çıkış)", now, events)

        # 4) Kazanan Hisseye Ekleme (Pyramiding — Minervini kuralı: TP1 geçilip +%3 daha gidince risksiz ekleme)
        if (
            pos["tp_hit"] >= 1
            and not pos.get("pyramided")
            and pos["qty"] > 1e-12
            and p >= pos["tp1"] * 1.03
            and st["cash"] >= 180.0
        ):
            add_usd = min(180.0, st["cash"])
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
            pos["stop"] = max(pos["stop"], pos["avg_entry"] * 1.005)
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
                    "avg_entry": 0.0, "stop": plan["stop"], "stop0": plan["stop"],
                    "tp1": plan["tp1"], "tp2": plan["tp2"], "tp3": plan["tp3"], "tp_hit": 0,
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


def _rotate_stagnant_if_needed(st, setups, prices, fx, now, events):
    """
    Akıllı Slot Değişimi (Smart Rotation):
    Nakit < $150 veya slotlar doluyken taze bir 88+ puanlı ve +%2.5+ yükselen sıcak roket çıkarsa,
    18+ saattir yerinde sayan (-%4.5 ile +%1.5 arası sıkışmış) en hantal hisseyi kapatıp nakdi sıcak fırsata açar.
    """
    active_syms = {p["symbol"] for p in st["positions"]} | {p["symbol"] for p in st["plans"]}
    need_room = (st["cash"] < 150.0) or (len(active_syms) >= MAX_OPEN)
    if not need_room or not st["positions"]:
        return

    hot_cands = [
        s for s in setups
        if s.get("score", 0) >= 88
        and s.get("change", 0) >= 2.5
        and s.get("tradeable", True) is not False
        and s.get("earnings_warning") is not True
        and s["symbol"] not in active_syms
        and (now - st["cooldown"].get(s["symbol"], 0) >= COOLDOWN_AFTER_CLOSE)
    ]
    if not hot_cands:
        return

    stagnant = []
    for pos in st["positions"]:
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
            # En hantal + en büyük nakit kilitleyen pozisyonu öne al
            stagnant.append((pos["invested_usd"], age, pos, p))

    if not stagnant:
        return
    stagnant.sort(key=lambda x: (-x[0], -x[1]))
    _, _, victim, cur_p = stagnant[0]
    hot = sorted(hot_cands, key=lambda x: (-x["score"], -x["change"]))[0]
    _close_position(st, victim, cur_p, fx, f"🔄 AKILLI ROTASYON (→ {hot['short']})", now, events)


def _create_rocket_slot(st, setups, fx, now, events):
    """
    🚀 2 Özel Erken Roket Slotu (Her biri max $300 = %20 kasa):
    RVOL >= 4x, +%8..+%40 erken patlama, VWAP üstü, -%8 sıkı stop, +%15 %30 kâr al + kalan %70 tavansız %6 izleyen stop!
    """
    open_rockets = sum(1 for p in st["positions"] + st["plans"] if p.get("is_rocket"))
    if open_rockets >= 2:
        return
    equity = _equity(st, fx)
    budget = min(equity * 0.20, 300.0, st["cash"])
    if budget < 140.0:
        return

    cands = []
    for s in setups:
        if not s.get("early_rocket") or s.get("earnings_warning"):
            continue
        sym = s["symbol"]
        if _find_pos(st, sym) or any(p["symbol"] == sym for p in st["plans"]):
            continue
        if now - st["cooldown"].get(sym, 0) < COOLDOWN_AFTER_CLOSE:
            continue
        if s.get("vwap") and s["price"] < s["vwap"]:
            continue
        # Katalizör önceliği: pozitif haber / Short Squeeze / en yüksek RVOL
        has_cat = 1 if ("POZİTİF" in str(s.get("news_bias", "")) or s.get("squeeze_candidate")) else 0
        cands.append((has_cat, float(s.get("vol_ratio", 0)), float(s.get("change", 0)), s))

    if not cands:
        return
    cands.sort(key=lambda x: (-x[0], -x[1], -x[2]))
    s = cands[0][3]
    price = float(s["price"])
    stop = round(price * 0.92, 4)
    tp1 = round(price * 1.15, 4)
    tp2 = round(price * 1.40, 4)
    tp3 = round(price * 2.00, 4)

    st["seq"] += 1
    pid = f"R{st['seq']}"
    plan = {
        "id": pid, "symbol": s["symbol"], "short": s["short"], "category": s["category"],
        "sector": s.get("sector", "NASDAQ"), "currency": s["currency"],
        "tv_symbol": s.get("tv_symbol", ""), "score": s["score"],
        "tags": ["🚀ErkenRoket"], "is_rocket": True,
        "created": int(now), "expires": int(now + PLAN_TTL_DEFAULT), "price_at_plan": price,
        "stop": stop, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "reserved": round(budget, 4), "budget": round(budget, 2),
        "tiers": [{"kind": "market", "price": price, "usd": round(budget, 4), "filled": False}],
    }
    st["cash"] -= plan["reserved"]
    st["plans"].append(plan)
    events.append(
        f"🚀 *ÖZEL ERKEN ROKET SLOTU — {s['short']}* (`{s['vol_ratio']}x` Hacim · `+{s['change']:.1f}%`)\n"
        f"Fiyat: `${price}` | Bütçe: `{budget:.2f}$` (Maks risk `-%8` = ~`-{budget*0.08:.0f}$`)\n"
        f"🛑 Stop: `${stop}` | 🎯 TP1 (%30): `${tp1}` (+%15) | Kalan %70: Tavansız `-%6` İzleyen Stop!"
    )
    _log(st, f"ROKET SLOT {s['short']} bütçe {budget:.0f}$ (RVOL {s['vol_ratio']}x)")


def _create_plans(st, setups, fx, now, events, regime_scale=1.0):
    equity = _equity(st, fx)
    exposure = sum(p["reserved"] for p in st["plans"])
    for pos in st["positions"]:
        price = st["last_prices"].get(pos["symbol"], pos["avg_entry"])
        exposure += _to_usd(pos["qty"] * price, pos["currency"], fx or 1)

    active_syms = {p["symbol"]: (p["category"], p.get("sector", "Diğer")) for p in st["plans"]}
    for p in st["positions"]:
        active_syms[p["symbol"]] = (p["category"], p.get("sector", "Diğer"))
    slots = len(active_syms)
    cat_count = {}
    sec_count = {}
    for cat, sec in active_syms.values():
        cat_count[cat] = cat_count.get(cat, 0) + 1
        if sec and sec != "Diğer":
            sec_count[sec] = sec_count.get(sec, 0) + 1

    eff_exposure_cap = equity * MAX_EXPOSURE_FRAC
    # Hızlı / High-Beta (ATR >= %3.5) + ORB + RVOL + o günkü yükseliş hızı en yüksek olanları seç!
    cands = sorted(
        [
            s for s in setups
            if s["score"] >= MIN_SCORE
            and s.get("change", 0) > 0.2
            and float(s.get("atr_pct", 4.0) or 4.0) >= 3.5
        ],
        key=lambda x: (
            -int(x["score"]),
            -(1 if x.get("orb_breakout") else 0),
            -float(x.get("atr_pct", 0.0) or 0.0),
            -float(x.get("vol_ratio", 1.0)),
            -float(x.get("change", 0.0)),
        ),
    )
    # 1 adet Erken Roket Slotu boşsa kasada $260 roket rezervi koru (ağır hisseler roket nakdini bitirmesin!)
    has_rocket = any(p.get("is_rocket") for p in st["positions"] + st["plans"])
    rocket_reserve = 260.0 if (ROCKET_SLOT_ENABLED and not has_rocket) else 0.0
    for s in cands:
        if slots >= MAX_OPEN:
            break
        # Ucuz hisse (<$2), düşük hacim (<$1M), aşırı yükselmiş (>+%45 FOMO) veya yakın bilanço riski olanlara otomatik girme
        if s.get("tradeable") is False or s.get("earnings_warning") is True:
            continue
        sym = s["symbol"]
        if _find_pos(st, sym) or any(p["symbol"] == sym for p in st["plans"]):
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
        stop = s["stop_loss"]
        price = s["price"]
        if not (0 < stop < e2 < e1 < price < eb):
            continue
        avg_full = price
        stop_frac = (avg_full - stop) / avg_full
        if not (0.01 <= stop_frac <= MAX_STOP_FRAC):
            continue

        avail_cash = max(0.0, st["cash"] - rocket_reserve)
        budget = min(equity * MAX_POSITION_FRAC, equity * RISK_PER_TRADE / stop_frac)
        budget = min(budget, avail_cash, eff_exposure_cap - exposure)
        if budget < 180:
            continue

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

        st["seq"] += 1
        pid = f"P{st['seq']}"
        ttl = PLAN_TTL_CRYPTO if s["category"] == "KRİPTO" else PLAN_TTL_DEFAULT
        plan = {
            "id": pid, "symbol": sym, "short": s["short"], "category": s["category"],
            "sector": sec, "currency": cur, "tv_symbol": s.get("tv_symbol", ""), "score": s["score"],
            "tags": tags, "created": int(now), "expires": int(now + ttl), "price_at_plan": price,
            "stop": stop, "tp1": s["tp1"], "tp2": s["tp2"], "tp3": s["tp3"],
            "reserved": round(budget, 4), "budget": round(budget, 2),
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
        if opt_d.get("summary"):
            extra_lines.append(f"📊 {opt_d['summary']}")
        if s.get("latest_news"):
            nb = s.get("news_bias", "HABER")
            extra_lines.append(f"📰 {nb}: _{s['latest_news'][:90]}_")
        extra_txt = ("\n" + "\n".join(extra_lines)) if extra_lines else ""
        events.append(
            f"📝 *YENİ GÜNLÜK AL-SAT GİRİŞİ — {s['short']}* ({sec} · Skor {s['score']}/100)\n"
            f"Fiyat: `{_fmt(price, cur)}` | Bütçe: `{budget:.2f}$` (Tek temiz emir · -1.50$ komisyon)\n"
            f"🛑 Stop: `{_fmt(stop, cur)}` (-%{stop_frac * 100:.1f}) | 🎯 TP1 (%50) `{_fmt(s['tp1'], cur)}` | Kalan %50: Zirveden -%3.5 İzleyen Stop{extra_txt}")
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


def get_dashboard():
    with _lock:
        st = load_state()
    fx = st.get("fx") or 1
    equity = _equity(st, fx)
    positions = []
    unreal = 0.0
    for pos in st["positions"]:
        price = st["last_prices"].get(pos["symbol"], pos["avg_entry"])
        value = _to_usd(pos["qty"] * price, pos["currency"], fx)
        pnl = value + pos["proceeds_usd"] - pos["invested_usd"]
        unreal += pnl
        positions.append({
            "short": pos["short"], "category": pos["category"], "currency": pos["currency"],
            "score": pos["score"], "avg_entry": pos["avg_entry"], "price": price,
            "stop": pos["stop"], "tp1": pos["tp1"], "tp2": pos["tp2"], "tp3": pos["tp3"],
            "tp_hit": pos["tp_hit"], "value_usd": round(value, 2),
            "invested_usd": round(pos["invested_usd"], 2), "pnl_usd": round(pnl, 2),
            "pnl_pct": round(pnl / pos["invested_usd"] * 100, 2) if pos["invested_usd"] else 0,
            "opened": pos["opened"], "tv_symbol": pos.get("tv_symbol", ""),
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
    now = time.time()
    return {
        "initial": st["initial"],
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
        "config": {"min_score": MIN_SCORE, "max_open": MAX_OPEN, "risk_per_trade_pct": RISK_PER_TRADE * 100,
                   "fee_pct": FEE * 100, "slip_pct": SLIP * 100},
    }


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
            val = _to_usd(pos["qty"] * p, c, fx or 1)
            pnl = val + pos["proceeds_usd"] - pos["invested_usd"]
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
        if real_closed else ""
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
            val = _to_usd(pos["qty"] * p, c, fx or 1)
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


def watch_positions(live_prices, notify=None, now=None, extended_hours=False):
    """
    Hafif pozisyon bekçisi (tarama yapmaz, yeni plan açmaz):
    yalnızca açık pozisyon/planların canlı fiyatıyla stop, kâr kilidi, TP ve plan dolumunu işler.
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
    if not prices:
        return None
    _active_slip = SLIP_EXTENDED if extended_hours else SLIP
    with _lock:
        st = load_state()
        now = now or time.time()
        events = []
        fx = _get_fx(st)
        snap = {p["id"]: (p["stop"], p.get("peak_price", 0.0)) for p in st["positions"]}
        n_closed = len(st["closed"])
        _manage_positions(st, prices, fx, now, events)
        _process_plans(st, prices, fx, now, events)
        significant = bool(events) or len(st["closed"]) != n_closed
        if not significant:
            for p in st["positions"]:
                old_stop, old_peak = snap.get(p["id"], (p["stop"], 0.0))
                if p["stop"] > old_stop + 1e-9 or p.get("peak_price", 0.0) > old_peak * 1.015 + 1e-9:
                    significant = True
                    break
        if significant:
            st["fx"] = fx
            for sym, s in prices.items():
                st["last_prices"][sym] = s["price"]
            equity = _equity(st, fx)
            st["equity_curve"].append([int(now), round(equity, 2)])
            st["equity_curve"] = st["equity_curve"][-MAX_CURVE_POINTS:]
            save_state(st)

    if events and notify:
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
    return {"events": len(events), "saved": significant}


def process_scan(setups, notify=None, now=None, market_open=True, regime_scale=1.0, allow_new_entries=True, extended_hours=False):
    """Her tarama sonrası çağrılır: borsa açıksa pozisyonları yönetir, pyramiding yapar ve yeni plan açar."""
    global _active_slip
    if not setups:
        return None
    _active_slip = SLIP_EXTENDED if extended_hours else SLIP
    allow_after = os.getenv("PAPER_ALLOW_AFTER_HOURS", "0") == "1"
    can_execute = bool(market_open or allow_after)
    with _lock:
        st = load_state()
        now = now or time.time()
        events = []
        fx = _get_fx(st)
        st["fx"] = fx
        prices = {s["symbol"]: s for s in setups}
        for s in setups:
            st["start_prices"].setdefault(s["symbol"], s["price"])
            st["last_prices"][s["symbol"]] = s["price"]

        utc = datetime.fromtimestamp(now, tz=timezone.utc)
        date_str = utc.strftime("%Y-%m-%d")
        if st.get("day_start_date") != date_str:
            st["day_start_date"] = date_str
            st["day_start_equity"] = _equity(st, fx)

        if can_execute:
            _manage_positions(st, prices, fx, now, events)
            _process_plans(st, prices, fx, now, events)

            # Günlük maksimum zarar devre kesici (-%4)
            cur_eq = _equity(st, fx)
            day_base = st.get("day_start_equity") or st["initial"]
            day_ret = (cur_eq / day_base - 1.0) if day_base > 0 else 0.0
            if day_ret <= -DAILY_MAX_LOSS_FRAC:
                if st.get("circuit_breaker_date") != date_str:
                    st["circuit_breaker_date"] = date_str
                    events.append(
                        f"🛡️ *GÜNLÜK ZARAR DEVRE KESİCİ AKTİF*\n"
                        f"Günlük değişim: `{day_ret*100:.2f}%` (Limit: `-{DAILY_MAX_LOSS_FRAC*100:.0f}%`)\n"
                        f"Bugün yeni alım durduruldu; açık pozisyonların stop/TP takibi devam eder."
                    )
                    _log(st, f"DEVRE KESİCİ AKTİF ({day_ret*100:.2f}%)")
            elif allow_new_entries and now >= float(st.get("pause_until", 0) or 0):
                # 1) Önce varsa 1 Özel Erken Roket Slotu (max $220) + ana yüksek kaliteli (78+) planlar
                if ROCKET_SLOT_ENABLED:
                    _create_rocket_slot(st, setups, fx, now, events)
                _create_plans(st, setups, fx, now, events, regime_scale=regime_scale)
                # Yeni açılan planların %100 anlık (market) kademesini hemen doldur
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
        # Telegram 4096 karakter sınırı: olayları parçalara böl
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
    return {"equity": equity, "events": len(events)}
