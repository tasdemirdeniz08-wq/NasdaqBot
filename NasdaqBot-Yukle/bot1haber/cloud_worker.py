"""
Bulut NASDAQ Günlük Al-Sat (Day-Trade) Sniper + Görsel Grafik + AI Analiz İşçisi
- Tüm NASDAQ borsasını (4.300+ hisse canlı ön eleme + 800 hisse derin analiz) tarar.
- ABD piyasa saati, piyasa rejimi (NDX/VIX), 7-45 DTE opsiyon akışı, 15m VWAP, bilanço koruması ve ucuz hisse filtresi uygular.
- Gerçekçi aracı kurum komisyonu ($1.50/emir + %0.05 kesinti + %0.07 kayma) ile 1000$ sanal portföyü yönetir.
- Mum grafiği (PNG) + Groq AI analizi üretir ve Telegram'a görsel olarak gönderir.
- Komutlar: /help, /durum, /sanal, /haftalik, /oneriler, /yukselenler, /analiz XLAB, /grafik NVDA, /ekle, /sil, /liste, /alarm
"""
import os
import sys
import json
import time
import hashlib
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

import requests
import server
import chart_ai

STATE_FILE = os.getenv("STATE_FILE", "sniper_state.json")
DRY_RUN = os.getenv("DRY_RUN", "0") == "1"
TG_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
MIN_SCORE = int(os.getenv("SNIPER_MIN_SCORE", "90"))

DEDUP_SECONDS = {"KRİPTO": 6 * 3600}
DEFAULT_DEDUP = 24 * 3600
TR_TZ = timezone(timedelta(hours=3))
JOB_START = time.time()
# Tam taramadan sonra işin kalan süresinde (toplam dakika) hafif pozisyon bekçisi çalışır (0 = kapalı)
WATCH_LOOP_SEC = int(float(os.getenv("WATCH_LOOP_MINUTES", "0") or 0) * 60)
# Erken Roket Telegram alarmları (slot kapalıyken varsayılan kapalı; sadece bilgi amaçlı radar)
ROCKET_ALERTS = os.getenv("ROCKET_ALERTS", "0") == "1"


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)


def send_telegram(text, chat_id=None):
    target_chat = str(chat_id or CHAT_ID)
    if DRY_RUN:
        print(f"---- [DRY RUN -> {target_chat}] Telegram mesajı ----")
        print(text)
        print("--------------------------------------------------")
        return True
    if not TG_TOKEN or not target_chat:
        print("HATA: TELEGRAM_TOKEN / CHAT_ID tanımlı değil.")
        return False
    if len(text) > 3950:
        text = text[:3900] + "\n\n_(Devamı kısaltıldı)_"
    for attempt in range(3):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={
                    "chat_id": target_chat,
                    "text": text,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            if r.status_code == 200:
                return True
            if r.status_code == 429:
                wait = r.json().get("parameters", {}).get("retry_after", 10)
                time.sleep(min(int(wait) + 1, 40))
                continue
            if r.status_code == 400 and "parse" in r.text.lower():
                r2 = requests.post(
                    f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                    json={"chat_id": target_chat, "text": text, "disable_web_page_preview": True},
                    timeout=15,
                )
                return r2.status_code == 200
            print(f"Telegram hata {r.status_code}: {r.text[:200]}")
            return False
        except Exception as e:
            print(f"Telegram istisna: {e}")
            time.sleep(3)
    return False


def send_telegram_photo(image_path, caption="", chat_id=None):
    target_chat = str(chat_id or CHAT_ID)
    if DRY_RUN:
        print(f"---- [DRY RUN PHOTO -> {target_chat}] {image_path} ----")
        print(caption)
        print("------------------------------------------------------")
        return True
    if not TG_TOKEN or not target_chat or not image_path or not os.path.exists(image_path):
        return False
    cap = caption[:1000] if len(caption) > 1000 else caption
    for attempt in range(2):
        try:
            with open(image_path, "rb") as f:
                r = requests.post(
                    f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
                    data={"chat_id": target_chat, "caption": cap, "parse_mode": "Markdown"},
                    files={"photo": f},
                    timeout=25,
                )
            if r.status_code == 200:
                return True
            if r.status_code == 400 and "parse" in r.text.lower():
                with open(image_path, "rb") as f:
                    r2 = requests.post(
                        f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
                        data={"chat_id": target_chat, "caption": cap},
                        files={"photo": f},
                        timeout=25,
                    )
                return r2.status_code == 200
            if r.status_code == 429:
                wait = r.json().get("parameters", {}).get("retry_after", 10)
                time.sleep(min(int(wait) + 1, 35))
                continue
        except Exception as e:
            print(f"Telegram photo hata: {e}")
    return False


def send_chart_with_ai(setup, regime_label="NÖTR", chat_id=None):
    """Hisse için mum grafiği (PNG) + Groq AI analizi oluşturur ve Telegram'a görsel olarak gönderir."""
    sym = setup["symbol"]
    df = server.LAST_DF_CACHE.get(sym)
    if df is None:
        df = server._fetch_yfinance_ohlcv(sym)
        if df is not None:
            server.LAST_DF_CACHE[sym] = df
    ai_txt = chart_ai.generate_ai_commentary(setup, regime_label=regime_label)
    c = setup["currency"]
    vwap_s = f" | VWAP `{c}{setup['vwap']}`" if setup.get("vwap") else ""
    risk_lbl = setup.get("risk_label", "")
    hz = setup.get("horizons") or {}
    hz_line = ""
    if hz:
        g, s2, h = hz.get("gunluk", {}), hz.get("swing_2_3", {}), hz.get("haftalik", {})
        hz_line = (
            f"\n🚀 *3 Vade:* Günlük `{g.get('decision','-')} ({g.get('score','-')})` · "
            f"2-3 Gün `{s2.get('decision','-')} ({s2.get('score','-')})` · "
            f"Haftalık `{h.get('decision','-')} ({h.get('score','-')})`"
        )
    earn_s = "\n⚠️ *UYARI: Yakın bilanço tarihi riski!*" if setup.get("earnings_warning") else ""
    pead_s = "\n📈 *PEAD: Bilanço Sonrası Hacimli Kurumsal Dalga!*" if setup.get("pead_breakout") else ""
    nv = setup.get("news_verdict")
    nr = setup.get("news_reason")
    news_lines = []
    if nv or nr or setup.get("latest_news"):
        lbl = f"{nv} — {nr}" if (nv and nr) else (nr or setup.get("latest_news", ""))
        news_lines.append(f"📰 *Haber Kararı:* `{setup.get('news_bias', nv or 'HABER')}` — _{lbl[:95]}_")
    for ni in (setup.get("news_list") or [])[:2]:
        age_s = f"{int(round(ni['age_hours']))}s" if ni.get("age_hours") is not None else "yeni"
        src_s = ni.get("source") or "Haber"
        news_lines.append(f"  • `[{age_s} · {src_s}]` _{str(ni.get('title',''))[:82]}_")
    news_s = ("\n" + "\n".join(news_lines)) if news_lines else ""
    caption = (
        f"📊 *{setup['short']}* — Skor `{setup['score']}/100` ({setup['decision']}) | {risk_lbl}\n"
        f"💰 Fiyat: `{c}{setup['price']}` ({setup['change']:+.2f}%){vwap_s}\n"
        f"⚡ Kırılım: `{c}{setup.get('swing_breakout') or setup['breakout']}` | 🛡️ Destek: `{c}{setup['entry_1']}`\n"
        f"🛑 Stop: `{c}{setup['stop_loss']}` (-%{setup['risk_pct']}) | 🎯 TP1 `{c}{setup['tp1']}` / TP2 `{c}{setup['tp2']}`{hz_line}{pead_s}{news_s}{earn_s}\n\n"
        f"🤖 *AI Analizi:*\n{ai_txt}\n\n"
        f"_Yatırım tavsiyesi değildir._"
    )
    png_path = chart_ai.render_setup_chart(df, setup)
    if png_path:
        ok = send_telegram_photo(png_path, caption=caption, chat_id=chat_id)
        try:
            if not DRY_RUN:
                os.remove(png_path)
        except Exception:
            pass
        if ok:
            return True
    return send_telegram(caption, chat_id=chat_id)


def build_message(s, ai_txt=None):
    c = s["currency"]
    opt_line = f"📊 {s['options']['summary']}\n" if s.get("options") and s["options"].get("summary") else ""
    vwap_line = f"📏 Gün İçi VWAP: `{c}{s['vwap']}` ({'Üstünde 🟢' if s['price'] >= s['vwap'] else 'Altında 🔴'})\n" if s.get("vwap") else ""
    news_line = ""
    if s.get("news_verdict") or s.get("latest_news"):
        nv = s.get("news_verdict", "")
        nr = s.get("news_reason", "")
        headline = s.get("latest_news", "")
        verdict_part = f"{s.get('news_bias', 'HABER')} ({nv})" if nv else s.get("news_bias", "HABER")
        detail_part = nr or headline
        news_line = f"📰 *{verdict_part}:* _{detail_part[:95]}_\n"
        if nr and headline:
            news_line += f"🗞️ _{headline[:85]}_\n"
    earn_line = "⚠️ *Yakın Bilanço Uyarısı (Otomatik giriş kapalı)*\n" if s.get("earnings_warning") else ""
    ai_block = f"\n🤖 *AI Analizi:*\n{ai_txt}\n" if ai_txt else ""
    return (
        f"🎯 *NASDAQ GÜNLÜK AL-SAT FIRSATI ({s['score']}/100)*\n"
        f"📌 *{s['short']}* ({s.get('sector', 'NASDAQ')})\n"
        f"💰 Anlık: `{c}{s['price']}` ({s['change']:+.2f}%) | ATR: `%{s.get('atr_pct', '-')}`\n\n"
        f"⚡ Kırılım (R1): `{c}{s['breakout']}` (+%{s['breakout_dist_pct']})\n"
        f"🛡️ Destekler: `{c}{s['support_1']}` / `{c}{s['support_2']}`\n\n"
        f"📥 *Kademeli Giriş:*\n"
        f"• 1. Kademe Anlık (%60): `{c}{s['price']}`\n"
        f"• 2. Kademe Destek (%25): `{c}{s['entry_1']}`\n"
        f"• 3. Kademe Kırılım (%15): `{c}{s['entry_breakout']}`\n\n"
        f"🛑 *Stop-Loss:* `{c}{s['stop_loss']}` (-%{s['risk_pct']})\n"
        f"🎯 *Hedefler:* TP1 `{c}{s['tp1']}` | TP2 `{c}{s['tp2']}` | TP3 `{c}{s['tp3']}`\n"
        f"{vwap_line}{opt_line}{news_line}{earn_line}{ai_block}\n"
        f"_Teknik seviyelerdir, yatırım tavsiyesi değildir._"
    )


def build_movers_message(movers, limit=10):
    total_u = server.LIVE_MOVERS_CACHE.get("total_universe", 0) or 4300
    if not movers:
        return f"🔥 *NASDAQ GÜNÜN YÜKSELENLERİ ({total_u:,}+ hisse)*\nŞu an +%6 üstü hacimli hareket tespit edilmedi."
    lines = [f"🔥 *NASDAQ GÜNÜN SERT YÜKSELENLERİ ({total_u:,}+ hisse tarandı)*\n"]
    for i, m in enumerate(movers[:limit], 1):
        vol_m = m["volume"] / 1_000_000.0
        vol_s = f"{vol_m:.1f}M" if vol_m >= 1 else f"{m['volume']//1000}K"
        lines.append(f"{i}. *{m['symbol']}* — `${m['price']:.2f}` (`+{m['pct']:.1f}%`) | Hacim: `{vol_s}`")
    lines.append("\n💡 Mum grafik + AI analiz için: `/analiz SEMBOL`")
    return "\n".join(lines)


def build_gap_message(gappers, market_status):
    if not gappers:
        return f"🌅 *PRE-MARKET / AÇILIŞ GAP RADARI* (`{market_status}`)\nŞu an $3+ ve +%4 üstü hacimli gap adayı tespit edilmedi."
    lines = [f"🌅 *PRE-MARKET / AÇILIŞ GAP ADAYLARI* (`{market_status}`)\n"]
    for i, m in enumerate(gappers[:8], 1):
        vol_m = m["volume"] / 1_000_000.0
        vol_s = f"{vol_m:.1f}M" if vol_m >= 1 else f"{m['volume']//1000}K"
        lines.append(f"{i}. *{m['symbol']}* — `${m['price']:.2f}` (`+{m['pct']:.1f}%`) | Hacim: `{vol_s}`")
    lines.append("\n💡 Mum grafik + AI analiz için: `/analiz SEMBOL`")
    return "\n".join(lines)


def build_calculator_message(setup, amount_usd):
    """OPT tarzı 'Ne Kazandırır?' (/hesap NVDA 500) net kazanç/kayıp simülatörü ($1.50 komisyon dahil)."""
    price = float(setup["price"])
    comm = float(os.getenv("PAPER_COMMISSION_USD", "1.50"))
    fee = float(os.getenv("PAPER_FEE_RATE", "0.0005"))
    net_in = max(1.0, amount_usd - comm - amount_usd * fee)
    qty = net_in / price

    def _sim(target_p):
        gross = qty * target_p
        net_out = max(0.0, gross - comm - gross * fee)
        pnl = net_out - amount_usd
        pct = (pnl / amount_usd) * 100.0 if amount_usd > 0 else 0.0
        return pnl, pct

    st_pnl, st_pct = _sim(setup["stop_loss"])
    tp1_pnl, tp1_pct = _sim(setup["tp1"])
    tp2_pnl, tp2_pct = _sim(setup["tp2"])
    tp3_pnl, tp3_pct = _sim(setup["tp3"])
    c = setup["currency"]
    return (
        f"🧮 *NE KAZANDIRIR? — {setup['short']}* (`{amount_usd:.0f}$` yatırım)\n"
        f"💰 Giriş: `{c}{price}` | Alınan Adet: `{qty:.3f}` | {setup.get('risk_label', '')}\n"
        f"💸 Alış+Satış Komisyonu: `~{comm*2:.2f}$` (net hesaba dahil)\n\n"
        f"🛑 *Stop (`{c}{setup['stop_loss']}`):* `{st_pnl:+.2f}$` (`{st_pct:+.1f}%`)\n"
        f"🎯 *TP1 (`{c}{setup['tp1']}`):* `{tp1_pnl:+.2f}$` (`{tp1_pct:+.1f}%`)\n"
        f"🎯 *TP2 (`{c}{setup['tp2']}`):* `{tp2_pnl:+.2f}$` (`{tp2_pct:+.1f}%`)\n"
        f"🚀 *TP3 (`{c}{setup['tp3']}`):* `{tp3_pnl:+.2f}$` (`{tp3_pct:+.1f}%`)\n\n"
        f"_Simülasyondur, yatırım tavsiyesi değildir._"
    )


def build_tuyo_check_caption(setup, regime_label="NÖTR"):
    """OPT 'Yalan Makinesi' tarzı 5 noktalı Tüyo Kontrolü (/tuyo SEMBOL)."""
    checks = []
    red_flags = 0
    green_flags = 0

    if setup["score"] >= 70:
        checks.append(f"✅ Trend & Teknik güçlü (`{setup['score']}/100`)")
        green_flags += 2
    elif setup["score"] >= 50:
        checks.append(f"🟡 Teknik kararsız (`{setup['score']}/100`)")
    else:
        checks.append(f"🚨 Teknik zayıf / düşüş trendi (`{setup['score']}/100`)")
        red_flags += 2

    if setup.get("vol_ratio", 1.0) >= 1.2:
        checks.append(f"✅ Hacim teyitli (`{setup['vol_ratio']}x`)")
        green_flags += 1
    else:
        checks.append(f"🟡 Hacim zayıf (`{setup.get('vol_ratio', 1.0)}x`)")

    if setup["price"] < 2.0 or (setup.get("dollar_vol", 0) > 0 and setup["dollar_vol"] < 1_000_000):
        checks.append("🚨 Sığ / ucuz hisse (manipülasyon riski yüksek)")
        red_flags += 2
    else:
        checks.append("✅ Likidite yeterli")
        green_flags += 1

    if setup.get("change", 0) > 35.0 or setup.get("rsi", 50) > 80:
        checks.append(f"🚨 Aşırı şişmiş / FOMO tepesi (`{setup['change']:+.1f}%`, RSI `{setup['rsi']}`)")
        red_flags += 2
    else:
        checks.append(f"✅ FOMO tepesinde değil (RSI `{setup.get('rsi', 50)}`)")

    if setup.get("earnings_warning"):
        checks.append("🚨 Yakın bilanço tuzağı (gece -%20 gap riski)")
        red_flags += 2
    else:
        checks.append("✅ Yakın bilanço riski yok")

    nv = str(setup.get("news_verdict") or "").upper()
    nr = setup.get("news_reason") or setup.get("latest_news") or ""
    if setup.get("news_veto") or nv == "UZAK_DUR":
        checks.append(f"🚨 Haber VETO ({nv or 'UZAK_DUR'}): {nr[:75]}")
        red_flags += 2
    elif nv == "AL":
        checks.append(f"✅ Haber Katalizörü (AL): {nr[:75]}")
        green_flags += 2
    else:
        checks.append("🟡 Hisse haber akışı nötr / teyit bekleniyor")

    if red_flags >= 3:
        verdict = "🚨 TUZAK / DİKKAT (Tüyo riskli görünüyor)"
    elif green_flags >= 3 and red_flags == 0:
        verdict = "✅ GERÇEK FIRSAT (Veriler tüyoyu destekliyor)"
    else:
        verdict = "🟡 ŞÜPHELİ / ACELE ETME (Teyit bekle)"

    c = setup["currency"]
    return (
        f"🕵️ *TÜYO KONTROLÜ (YALAN MAKİNESİ) — {setup['short']}*\n"
        f"Karar: *{verdict}*\n"
        f"💰 Fiyat: `{c}{setup['price']}` ({setup['change']:+.2f}%) | {setup.get('risk_label', '')}\n\n"
        + "\n".join(checks)
        + f"\n\n🛑 Stop: `{c}{setup['stop_loss']}` | 🎯 TP1: `{c}{setup['tp1']}`\n"
        f"_Algoritmik teyittir, yatırım tavsiyesi değildir._"
    )


def _dashboard_out_path():
    paper_file = os.getenv("PAPER_STATE_FILE", "")
    default_dir = os.path.dirname(paper_file) if paper_file else os.path.dirname(os.path.abspath(__file__))
    return os.getenv("DASHBOARD_DATA_FILE", os.path.join(default_dir, "dashboard_data.json"))


def _sync_dashboard_paper(paper_trader_mod):
    """Bekçi döngüsünde stop/TP/kâr kilidi tetiklendiğinde dashboard_data.json'daki portföy bölümünü anında günceller."""
    if not paper_trader_mod:
        return
    try:
        out_path = _dashboard_out_path()
        if not os.path.exists(out_path):
            return
        with open(out_path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        payload["paper"] = paper_trader_mod.get_dashboard()
        payload["updated_tr"] = datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M")
        payload["updated_ts"] = int(time.time())
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        print(f"Bekçi: dashboard_data.json güncellendi ({out_path})")
    except Exception as e:
        print(f"Bekçi dashboard sync hata: {e}")


def _format_core_etf_line(core_etf):
    if not core_etf or not core_etf.get("ok"):
        return ""
    assets = core_etf.get("assets", {})
    ranked = core_etf.get("ranked", [])
    parts = []
    for sym in ranked:
        a = assets.get(sym)
        if not a:
            continue
        ic = "🟢" if a.get("eligible_new") else ("🟡" if a.get("eligible_hold") else "🔴")
        parts.append(f"{sym} {ic} (`+{a['mom_pct']:.1f}%`)" if a["mom_pct"] >= 0 else f"{sym} {ic} (`{a['mom_pct']:.1f}%`)")
    return f"🛡️ Core ETF Sıralama (SMA150 vs SHY `{core_etf.get('safe_mom_pct', 0):+.1f}%`): " + " · ".join(parts)


def export_dashboard_json(setups, market_open, market_status, regime, paper_trader_mod=None, shield=None, core_etf=None, health=None):
    """GitHub Pages Mobil Web / Telegram Mini App için canlı dashboard_data.json dosyasını üretir."""
    try:
        out_path = _dashboard_out_path()
        radar = server.get_market_radar()
        dash = paper_trader_mod.get_dashboard() if paper_trader_mod else None

        rockets = []
        for s in setups[:25]:
            rockets.append({
                "symbol": s.get("symbol", ""), "short": s.get("short") or s.get("symbol", ""), "sector": s.get("sector", "NASDAQ"),
                "price": s.get("price", 0.0), "change": s.get("change", 0.0), "score": s.get("score", 0),
                "decision": s.get("decision", "BEKLE"), "rsi": s.get("rsi", 50.0), "vol_ratio": s.get("vol_ratio", 1.0),
                "atr_pct": s.get("atr_pct", 0), "vwap": s.get("vwap"),
                "breakout": s.get("breakout", s.get("price", 0.0)), "support_1": s.get("support_1", 0.0),
                "stop_loss": s.get("stop_loss", 0.0), "risk_pct": s.get("risk_pct", 0.0),
                "tp1": s.get("tp1", 0.0), "tp2": s.get("tp2", 0.0), "tp3": s.get("tp3", 0.0),
                "risk_score": s.get("risk_score", 50), "risk_label": s.get("risk_label", "🟡 Orta Risk"),
                "risk_level": s.get("risk_level", "medium"),
                "rs_vs_ndx": s.get("rs_vs_ndx", 0), "rs_leader": bool(s.get("rs_leader")),
                "orb_breakout": bool(s.get("orb_breakout")),
                "early_rocket": bool(s.get("early_rocket")),
                "oversold_bounce": bool(s.get("oversold_bounce")),
                "squeeze_candidate": bool(s.get("squeeze_candidate")),
                "short_float_pct": s.get("short_float_pct"),
                "earnings_warning": bool(s.get("earnings_warning")),
                "tradeable": bool(s.get("tradeable", True)),
                "analyst_target": s.get("analyst_target"),
                "analyst_upside_pct": s.get("analyst_upside_pct"),
                "analyst_count": s.get("analyst_count", 0),
                "inst_pct": s.get("inst_pct"),
                "horizons": s.get("horizons", {}),
                "options": (s.get("options") or {}).get("summary", ""),
                "unusual_opt": bool((s.get("options") or {}).get("unusual")),
                "latest_news": s.get("latest_news", ""),
                "news_bias": s.get("news_bias", ""),
                "news_verdict": s.get("news_verdict", ""),
                "news_reason": s.get("news_reason", ""),
                "news_strength": s.get("news_strength", 0),
                "news_veto": bool(s.get("news_veto")),
                "news_count_72h": int(s.get("news_count_72h", 0) or 0),
                "news_list": s.get("news_list", []),
                "pead_breakout": bool(s.get("pead_breakout")),
                "swing_breakout": s.get("swing_breakout") or s.get("breakout"),
                "candle_patterns": list(s.get("candle_patterns") or [])[:4],
                "ml_prob_pct": s.get("ml_prob_pct"),
                "ml_bear_prob_pct": s.get("ml_bear_prob_pct"),
                "ml_move_prob_pct": s.get("ml_move_prob_pct"),
                "ml_model_ready": bool(s.get("ml_model_ready")),
                "council_verdict": s.get("council_verdict", ""),
                "council_confidence": s.get("council_confidence"),
                "council_option_approved": bool(s.get("council_option_approved")),
                "council_bull": s.get("council_bull", ""),
                "council_bear": s.get("council_bear", ""),
                "council_summary": s.get("council_summary", ""),
                "council_side": s.get("council_side", ""),
                "council_source": s.get("council_source", ""),
                "summary": s.get("summary", ""),
            })

        stock_news = []
        seen_sn = set()
        news_pool = sorted(
            [s for s in setups if s.get("latest_news")],
            key=lambda x: (
                -(2 if x.get("news_verdict") == "AL" else (1 if x.get("news_verdict") == "UZAK_DUR" else 0)),
                -(1 if x.get("pead_breakout") else 0),
                -int(x.get("score") or 0),
            ),
        )
        for s in news_pool:
            sym = s.get("short") or s.get("symbol")
            if not sym or sym in seen_sn:
                continue
            seen_sn.add(sym)
            top_item = (s.get("news_list") or [{}])[0]
            stock_news.append({
                "symbol": sym,
                "price": s.get("price"),
                "change": s.get("change", 0),
                "verdict": s.get("news_verdict", "BEKLE"),
                "bias": s.get("news_bias", ""),
                "reason": s.get("news_reason", ""),
                "title": top_item.get("title") or s.get("latest_news", ""),
                "age_hours": top_item.get("age_hours"),
                "source": top_item.get("source", ""),
                "pead": bool(s.get("pead_breakout")),
            })
            if len(stock_news) >= 15:
                break

        council_debates = []
        for s in setups:
            if s.get("council_evaluated"):
                council_debates.append({
                    "symbol": s.get("short") or s.get("symbol"),
                    "side": s.get("council_side", "CALL"),
                    "verdict": s.get("council_verdict", "RED"),
                    "confidence": int(s.get("council_confidence") or 0),
                    "option_approved": bool(s.get("council_option_approved")),
                    "ml_prob_pct": s.get("ml_bear_prob_pct") if s.get("council_side") == "PUT" else s.get("ml_prob_pct"),
                    "ml_move_prob_pct": s.get("ml_move_prob_pct"),
                    "bull_case": s.get("council_bull", ""),
                    "bear_case": s.get("council_bear", ""),
                    "summary_tr": s.get("council_summary", ""),
                    "source": s.get("council_source", ""),
                })
        council_debates.sort(key=lambda x: (-(1 if x["verdict"] == "ONAY" else 0), -int(x.get("confidence") or 0)))
        council_debates = council_debates[:6]

        ai_brain_summary = (dash or {}).get("ai_brain") or {}
        if council_debates and isinstance(ai_brain_summary, dict):
            ai_brain_summary["recent_debates"] = council_debates

        payload = {
            "updated_tr": datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M"),
            "updated_ts": int(time.time()),
            "market_open": bool(market_open),
            "market_status": market_status,
            "regime": regime,
            "entry_shield": shield,
            "core_etf": core_etf,
            "health": health,
            "ai_brain": ai_brain_summary,
            "council_debates": council_debates,
            "total_universe": server.LIVE_MOVERS_CACHE.get("total_universe", 0) or len(setups),
            "scanned_count": len(setups),
            "radar": radar,
            "macro": server.get_macro_calendar(),
            "rockets": rockets,
            "stock_news": stock_news,
            "movers": server.get_live_nasdaq_movers(limit=10),
            "gappers": server.get_premarket_gappers(limit=10),
            "paper": dash,
        }
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        print(f"dashboard_data.json yazıldı: {out_path}")
    except Exception as e:
        print(f"dashboard_data.json hata: {e}")


def build_low_risk_rockets_message(setups):
    lows = [s for s in setups if s.get("risk_level") == "low" and s.get("tradeable", True)]
    if not lows:
        lows = [s for s in setups if s.get("risk_level") != "high" and s.get("tradeable", True)]
    if not lows:
        return "🛡️ *DÜŞÜK RİSKLİ ROKETLER*\nŞu an düşük risk kriterine uyan aday bulunamadı."
    lines = ["🛡️ *DÜŞÜK RİSKLİ EN İYİ 5 ROKET HİSSE*\n"]
    for i, s in enumerate(lows[:5], 1):
        c = s["currency"]
        hz = s.get("horizons") or {}
        hz_s = f" | G:`{hz.get('gunluk',{}).get('score','-')}` 2-3G:`{hz.get('swing_2_3',{}).get('score','-')}` H:`{hz.get('haftalik',{}).get('score','-')}`" if hz else ""
        lines.append(
            f"*{i}. {s['short']}* — Skor `{s['score']}/100` | {s.get('risk_label','')}{hz_s}\n"
            f"   💰 `{c}{s['price']}` ({s['change']:+.2f}%) | 🛑 Stop `{c}{s['stop_loss']}` (-%{s['risk_pct']}) | 🎯 TP1 `{c}{s['tp1']}`"
        )
    lines.append("\n💡 Detaylı grafik: `/analiz SEMBOL` · Kazanç hesabı: `/hesap SEMBOL 500`")
    return "\n".join(lines)


def build_15min_bulletin(setups, market_open, market_status, regime, paper_summary=None, shield=None, core_etf=None):
    tr_now = datetime.now(TR_TZ).strftime("%H:%M")
    total_u = server.LIVE_MOVERS_CACHE.get("total_universe", 0) or len(setups)
    vix_s = f" | VIX: `{regime['vix']}`" if regime.get("vix") else ""
    radar = server.get_market_radar()
    macro = server.get_macro_calendar()
    radar_lines = []
    core_line = _format_core_etf_line(core_etf)
    if core_line:
        radar_lines.append(core_line)
    if shield is not None:
        if shield.get("allowed"):
            radar_lines.append("🛡️ Yeni Alım Kalkanı: `AÇIK` (Oturmuş Ana Seans · Kalite/Trend Teyitli)")
        else:
            why = ", ".join(shield.get("reasons") or [])
            radar_lines.append(f"🛡️ Yeni Alım Kalkanı: `KİLİTLİ` ({why})")
    if macro.get("high_vol_alert"):
        radar_lines.append(f"*{macro['alert_text']}*")
    elif macro.get("next_event"):
        ne = macro["next_event"]
        radar_lines.append(f"📅 Yaklaşan ABD Makro: `{ne['title']}` ({ne['time_tr']})")
    if radar.get("advancing") or radar.get("declining"):
        radar_lines.append(f"📡 Piyasa Genişliği: `🟢 {radar['advancing']:,}` Yükselen / `🔴 {radar['declining']:,}` Düşen")
    if radar.get("top_sectors"):
        sec_str = " · ".join(f"{sc} `{chg:+.1f}%`" for sc, chg in radar["top_sectors"])
        radar_lines.append(f"🏭 Lider Sektörler: {sec_str}")

    lines = [
        f"⏱️ *NASDAQ CANLI RADAR & ROKETLER ({tr_now} TR)*",
        f"🏛️ Borsa: `{market_status}` | Rejim: *{regime['label']}*{vix_s}",
        f"🔎 Evren: `{total_u:,}` NASDAQ hissesi | Derin Analiz: `{len(setups)}` hisse",
    ]
    lines.extend(radar_lines)
    lines.append("\n🚀 *EN İYİ 5 ROKET ADAYI (3 VADE + RİSK):*")

    tradeable = [s for s in setups if s.get("tradeable", True)]
    picks = (tradeable[:5] if len(tradeable) >= 5 else setups[:5])
    for i, s in enumerate(picks, 1):
        c = s["currency"]
        vwap_s = f" | VWAP `{c}{s['vwap']}`" if s.get("vwap") else ""
        badges = []
        if s.get("early_rocket"):
            badges.append("🚀ERKEN-ROKET")
        if s.get("pead_breakout"):
            badges.append("📈PEAD")
        if s.get("orb_breakout"):
            badges.append("🚀ORB")
        if s.get("oversold_bounce"):
            badges.append("🔄Dönüş")
        if s.get("rs_leader"):
            badges.append("💪RS")
        if s.get("squeeze_candidate"):
            badges.append(f"🔥Squeeze %{s.get('short_float_pct')}")
        if (s.get("options") or {}).get("unusual"):
            badges.append("⚡Olağandışı CALL")
        if s.get("analyst_target") and (s.get("analyst_upside_pct") or 0) >= 15:
            badges.append(f"🏦WS+{s['analyst_upside_pct']:.0f}%")
        badge_s = (" · " + " ".join(badges)) if badges else ""
        hz = s.get("horizons") or {}
        hz_s = f" | 3V: G`{hz.get('gunluk',{}).get('score','-')}`/2-3G`{hz.get('swing_2_3',{}).get('score','-')}`/H`{hz.get('haftalik',{}).get('score','-')}`" if hz else ""
        risk_lbl = s.get("risk_label", "")
        opt_txt = f"\n   📊 {s['options']['summary']}" if s.get("options") and s["options"].get("summary") else ""
        nv = s.get("news_verdict") or ""
        n_head = s.get("news_reason") or s.get("latest_news") or ""
        news_txt = f"\n   📰 `{nv or 'HABER'}`: _{str(n_head)[:78]}_" if n_head else ""
        lines.append(
            f"*{i}. {s['short']}* ({s.get('sector', 'NASDAQ')}) — Skor `{s['score']}/100` · {risk_lbl}{badge_s}\n"
            f"   💰 `{c}{s['price']}` ({s['change']:+.2f}%){vwap_s}{hz_s}\n"
            f"   🛑 Stop `{c}{s['stop_loss']}` (-%{s['risk_pct']}) | 🎯 TP1 `{c}{s['tp1']}` / TP2 `{c}{s['tp2']}`{opt_txt}{news_txt}"
        )

    if "PRE-MARKET" in market_status:
        gappers = server.get_premarket_gappers(limit=5)
        if gappers:
            lines.append("\n🌅 *PRE-MARKET GAP & AÇILIŞ ADAYLARI ($3+):*")
            for m in gappers:
                vol_m = m["volume"] / 1_000_000.0
                vol_s = f"{vol_m:.1f}M" if vol_m >= 1 else f"{m['volume']//1000}K"
                lines.append(f"• *{m['symbol']}* `${m['price']:.2f}` (`+{m['pct']:.1f}%` · Hacim `{vol_s}`)")
    else:
        movers = server.get_live_nasdaq_movers(limit=5)
        if movers:
            lines.append("\n🔥 *GÜNÜN EN SERT YÜKSELENLERİ (Hacimli):*")
            for m in movers:
                vol_m = m["volume"] / 1_000_000.0
                vol_s = f"{vol_m:.1f}M" if vol_m >= 1 else f"{m['volume']//1000}K"
                lines.append(f"• *{m['symbol']}* `${m['price']:.2f}` (`+{m['pct']:.1f}%` · Hacim `{vol_s}`)")

    if paper_summary:
        lines.append(
            f"\n💼 *Sanal Portföy (Net):* `{paper_summary['equity']:.2f}$` (`{paper_summary['return_pct']:+.2f}%`) | "
            f"Açık: `{paper_summary['open_count']}` | Nakit: `{paper_summary['cash']:.2f}$` | "
            f"💸 Komisyon: `-{paper_summary['commissions']:.2f}$`"
        )

    lines.append("\n💬 `/analiz NVDA` · `/haber NVDA` · `/karne` · `/hesap NVDA 500` · `/help`")
    lines.append("_Yatırım tavsiyesi değildir._")
    return "\n".join(lines)


def build_stock_news_message(symbol=None, setups=None):
    """Hisselere özel son dakika haberlerini ve botun AL/BEKLE/UZAK_DUR kararını Telegram için formatlar."""
    sym = str(symbol or "").strip().upper().replace("$", "")
    if sym:
        items = server._fetch_stock_news(sym, max_age_hours=72, max_items=5)
        dec = chart_ai.evaluate_news_trade_decision(sym, items)
        v = dec.get("verdict", "BEKLE")
        icon = "🟢" if v == "AL" else ("🔴" if v == "UZAK_DUR" else "🟡")
        lines = [
            f"📰 *{sym} — CANLI HABER & KARAR ANALİZİ*",
            f"{icon} Karar: *{v}* (`{dec.get('source', '-')}` · Son 72s: `{dec.get('fresh_count', 0)}` taze haber)",
            f"💡 Gerekçe: _{dec.get('reason', '-')}_\n",
        ]
        if items:
            for idx, it in enumerate(items[:5], 1):
                age_s = f"{int(round(it['age_hours']))}s önce" if it.get("age_hours") is not None else "güncel"
                src_s = it.get("source") or "Haber"
                lines.append(f"{idx}. `[{age_s} · {src_s}]` {it['title'][:105]}")
        else:
            lines.append("_Son 72 saatte hisseye özel taze haber bulunamadı._")
        lines.append(f"\n📊 Grafik için: `/analiz {sym}`")
        return "\n".join(lines)

    pool = [s for s in (setups or []) if s.get("latest_news")]
    pool.sort(key=lambda x: (
        -(2 if x.get("news_verdict") == "AL" else (1 if x.get("news_verdict") == "UZAK_DUR" else 0)),
        -(1 if x.get("pead_breakout") else 0),
        -int(x.get("score") or 0),
    ))
    if not pool:
        return "📰 *CANLI HİSSE HABERLERİ*\nHenüz taranmış hisse haberi yok. Örnek kullanım: `/haber NVDA`"
    lines = ["📰 *ÖNE ÇIKAN HİSSE HABERLERİ & BOT KARARLARI*\n"]
    for s in pool[:8]:
        v = s.get("news_verdict") or "BEKLE"
        ic = "🟢" if v == "AL" else ("🔴" if v == "UZAK_DUR" else "🟡")
        pead = " 📈PEAD" if s.get("pead_breakout") else ""
        rsn = s.get("news_reason") or s.get("latest_news") or ""
        lines.append(
            f"{ic} *{s['short']}* (`${s['price']}` · `{s['change']:+.1f}%`{pead}) → *{v}*\n"
            f"   🗞️ _{str(s['latest_news'])[:88]}_\n"
            f"   💡 `{str(rsn)[:85]}`"
        )
    lines.append("\n🔍 Tek hisse detayı için: `/haber NVDA` veya `/haber AAPL`")
    return "\n".join(lines)


def build_help_message():
    return (
        "🤖 *NASDAQ BOT KOMUT LİSTESİ (OPT Tarzı · 7/24 Bulut)*\n\n"
        "• `/analiz XLAB` veya `/grafik NVDA` — Mum grafiği (PNG) + 3 Vade + Risk + Groq AI analizi\n"
        "• `/haber` veya `/haber NVDA` — 📰 Hisselere özel taze haberler ve AL/BEKLE/VETO kararı\n"
        "• `/beyin` — 🧠 2027 AI Mum ML Beyni (OOS AUC, kazanma oranı, öğrenilen dersler)\n"
        "• `/konsey` — 👑 AI Ajan Konseyi son Boğa vs Ayı münazaraları\n"
        "• `/saglik` — 🩺 Sistem Sağlık Bekçisi (Yahoo, Groq, ML Beyin, Devre Kesiciler)\n"
        "• `/karne` — 🏆 Görsel Performans Karnesi (sermaye eğrisi, drawdown, K/Z grafiği)\n"
        "• `/tuyo XLAB` — 🕵️ Tüyo Kontrolü (Yalan Makinesi: grafik + 5 noktalı tuzak analizi)\n"
        "• `/hesap NVDA 500` — \"Ne Kazandırır?\" net kazanç/kayıp hesaplayıcı (komisyon dahil)\n"
        "• `/dusukrisk` veya `/roket` — Sadece 🟢 Düşük Riskli en iyi 5 Roket hisse\n"
        "• `/durum` — Borsa saati, piyasa rejimi, yükselen/düşen dengesi ve net kâr\n"
        "• `/sanal` veya `/rapor` — 1000$ sanal portföy + komisyon dökümü\n"
        "• `/haftalik` — Haftalık performans raporu\n"
        "• `/oneriler` — En iyi 5 Roket hisse önerisi\n"
        "• `/yukselenler` — 4.300+ NASDAQ içinde günün sert yükselenleri\n"
        "• `/gap` — Pre-Market / Açılış gap adayları\n"
        "• `/ekle XLAB` / `/sil XLAB` / `/liste` — Kişisel takip listen\n"
        "• `/alarm XLAB 2.00` — Fiyat alarmı kur\n"
        "• `/help` — Bu yardım menüsü"
    )


def build_status_message(setups, market_status, regime, paper_dash=None, shield=None, core_etf=None):
    tr_now = datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M")
    total_u = server.LIVE_MOVERS_CACHE.get("total_universe", 0) or len(setups)
    vix_s = f" | VIX `{regime['vix']}`" if regime.get("vix") else ""
    shield_line = ""
    if shield is not None:
        shield_line = (
            "🛡️ Yeni Alım: `AÇIK`"
            if shield.get("allowed")
            else f"🛡️ Yeni Alım: `KİLİTLİ` ({', '.join(shield.get('reasons') or [])})"
        )
    core_line = _format_core_etf_line(core_etf)
    strat_lbl = (paper_dash or {}).get("strategy", "hybrid")
    strat_txt = {
        "hybrid": "Hibrit Pro (%65 Core ETF + %35 Hisse/CALL)",
        "stocks_options": "Hisse + CALL/PUT Opsiyon",
        "core_etf": "Core ETF",
        "stocks": "Hisse",
    }.get(strat_lbl, strat_lbl)
    lines = [
        "📡 *NASDAQ BOT DURUM RAPORU*",
        f"🕒 Son Tarama: `{tr_now} TR` | 🏛️ Borsa: `{market_status}`",
        f"🌡️ Piyasa Rejimi: *{regime['label']}*{vix_s} | ⚙️ Mod: `{strat_txt}`",
        *([shield_line] if shield_line else []),
        *([core_line] if core_line else []),
        f"🔎 Kapsam: `{total_u:,}` NASDAQ hissesi (`{len(setups)}` derin teknik + VWAP + opsiyon)",
    ]
    if paper_dash:
        lines.append(
            f"💰 Net Sanal Varlık: `{paper_dash['equity']:.2f}$` (`{paper_dash['return_pct']:+.2f}%`)\n"
            f"💵 Nakit: `{paper_dash['cash']:.2f}$` | Rezerve: `{paper_dash['reserved']:.2f}$` | 💸 Komisyon: `-{paper_dash.get('total_commissions_usd', 0.0):.2f}$`\n"
            f"📊 Açık Pozisyon: `{len(paper_dash['positions'])}` | Bekleyen Plan: `{len(paper_dash['plans'])}`"
        )
    if setups:
        top3 = ", ".join(f"*{s['short']}* ({s['score']})" for s in setups[:3])
        lines.append(f"🏆 En Güçlü 3: {top3}")
    return "\n".join(lines)


def check_price_alerts(state, setups):
    """Kullanıcının /alarm komutuyla kurduğu fiyat alarmlarını kontrol eder."""
    alerts = state.get("alerts", [])
    if not isinstance(alerts, list) or not alerts:
        return
    price_map = {s["short"]: s["price"] for s in setups}
    remaining = []
    for al in alerts:
        sym = al.get("symbol", "")
        target = float(al.get("target", 0))
        direction = al.get("dir", "above")
        chat_id = al.get("chat_id") or CHAT_ID
        cur_p = price_map.get(sym)
        if cur_p is None:
            remaining.append(al)
            continue
        hit = (cur_p >= target) if direction == "above" else (cur_p <= target)
        if hit:
            arrow = "📈 ÜSTÜNE ÇIKTI" if direction == "above" else "📉 ALTINA İNDİ"
            send_telegram(
                f"🔔 *FİYAT ALARMI TETİKLENDİ — {sym}*\n"
                f"Hedef: `${target:.3f}` ({arrow}) | Anlık: `${cur_p:.3f}`\n"
                f"Grafik ve AI yorumu için: `/analiz {sym}`",
                chat_id=chat_id,
            )
        else:
            remaining.append(al)
    state["alerts"] = remaining


def process_telegram_commands(state, setups, market_open, market_status, regime, paper_trader_mod=None, shield=None, core_etf=None, health=None):
    """Telegram grubundan veya özelden gelen komutları (getUpdates) okur ve yanıtlar."""
    if not TG_TOKEN:
        return
    offset = int(state.get("tg_offset", 0) or 0)
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates",
            params={"offset": offset, "timeout": 0, "limit": 30},
            timeout=12,
        )
        if r.status_code != 200:
            print(f"getUpdates hata {r.status_code}: {r.text[:150]}")
            return
        updates = r.json().get("result", []) or []
    except Exception as e:
        print(f"getUpdates istisna: {e}")
        return

    if not updates:
        return

    watchlist = list(state.get("watchlist", []))
    alerts = list(state.get("alerts", []))
    max_uid = offset
    handled = 0

    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid >= max_uid:
            max_uid = uid + 1

        msg = upd.get("message") or upd.get("edited_message") or {}
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            continue

        msg_chat = msg.get("chat", {})
        msg_chat_id = str(msg_chat.get("id", ""))
        if not msg_chat_id:
            continue
        if CHAT_ID and msg_chat_id != str(CHAT_ID) and msg_chat.get("type") != "private":
            continue

        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip().upper().replace("$", "") if len(parts) > 1 else ""
        arg2 = parts[2].strip().replace(",", ".") if len(parts) > 2 else ""

        reply = None
        if cmd in ("/help", "/start", "/yardim"):
            reply = build_help_message()
        elif cmd == "/durum":
            dash = paper_trader_mod.get_dashboard() if paper_trader_mod else None
            reply = build_status_message(setups, market_status, regime, dash, shield=shield, core_etf=core_etf)
        elif cmd in ("/sanal", "/rapor", "/portfoy"):
            reply = paper_trader_mod.build_report(weekly=False) if paper_trader_mod else "Sanal portföy kapalı."
        elif cmd in ("/karne", "/rekor", "/performans"):
            if paper_trader_mod:
                dash_k = paper_trader_mod.get_dashboard()
                cap_k = paper_trader_mod.build_scorecard()
                png_k = chart_ai.render_portfolio_chart(dash_k) if len(dash_k.get("equity_curve") or []) >= 2 else None
                if png_k:
                    send_telegram_photo(png_k, caption=cap_k[:980], chat_id=msg_chat_id)
                    try:
                        if not DRY_RUN:
                            os.remove(png_k)
                    except Exception:
                        pass
                    handled += 1
                    print(f"Görsel /karne yanıtlandı: {text} -> chat {msg_chat_id}")
                    continue
                reply = cap_k
            else:
                reply = "Karne verisi yok."
        elif cmd in ("/saglik", "/health", "/sistem"):
            try:
                import ai_council
            except ImportError:
                from src import ai_council
            reply = ai_council.build_health_report(health)
        elif cmd in ("/dusukrisk", "/roket", "/roketler"):
            reply = build_low_risk_rockets_message(setups)
        elif cmd in ("/hesap", "/hesapla", "/kazanc"):
            try:
                amt = float(arg2) if arg2 else 500.0
                if not arg or not arg.isalpha() or amt <= 0:
                    raise ValueError
                found = next((s for s in setups if s["short"] == arg or s["symbol"] == arg), None)
                if not found:
                    found = server.analyze_single_symbol(arg, enrich=False)
                if found:
                    reply = build_calculator_message(found, amt)
                else:
                    reply = f"❌ `{arg}` bulunamadı. Örnek: `/hesap NVDA 500`"
            except Exception:
                reply = "Kullanım: `/hesap NVDA 500` (hisse + yatırım tutarı $)"
        elif cmd == "/haftalik":
            reply = paper_trader_mod.build_report(weekly=True) if paper_trader_mod else "Sanal portföy kapalı."
        elif cmd in ("/oneriler", "/top5", "/sniper"):
            reply = build_15min_bulletin(setups, market_open, market_status, regime, shield=shield, core_etf=core_etf) if setups else "Tarama verisi yok."
        elif cmd in ("/yukselenler", "/movers", "/firsatlar"):
            reply = build_movers_message(server.get_live_nasdaq_movers(limit=10))
        elif cmd in ("/gap", "/premarket", "/acilis"):
            reply = build_gap_message(server.get_premarket_gappers(limit=8), market_status)
        elif cmd in ("/beyin", "/ml", "/brain"):
            try:
                import ai_council
            except ImportError:
                from src import ai_council
            b_cur = paper_trader_mod.get_ai_brain() if paper_trader_mod else ai_council.default_brain()
            reply = ai_council.build_brain_report(b_cur)
        elif cmd in ("/konsey", "/ajan", "/council"):
            try:
                import ai_council
            except ImportError:
                from src import ai_council
            deb_list = [
                {
                    "symbol": s.get("short") or s.get("symbol"),
                    "side": s.get("council_side", "CALL"),
                    "verdict": s.get("council_verdict", "RED"),
                    "confidence": int(s.get("council_confidence") or 0),
                    "option_approved": bool(s.get("council_option_approved")),
                    "ml_prob_pct": s.get("ml_bear_prob_pct") if s.get("council_side") == "PUT" else s.get("ml_prob_pct"),
                    "ml_move_prob_pct": s.get("ml_move_prob_pct"),
                    "bull_case": s.get("council_bull", ""),
                    "bear_case": s.get("council_bear", ""),
                    "summary_tr": s.get("council_summary", ""),
                }
                for s in (setups or []) if s.get("council_evaluated")
            ]
            if not deb_list and paper_trader_mod:
                deb_list = (paper_trader_mod.get_ai_brain() or {}).get("recent_debates") or []
            reply = ai_council.build_council_report(deb_list)
        elif cmd in ("/ekle", "/watch"):
            if not arg or not arg.isalpha():
                reply = "Kullanım: `/ekle XLAB`"
            elif arg in watchlist:
                reply = f"ℹ️ *{arg}* zaten takip listende."
            else:
                watchlist.append(arg)
                watchlist = watchlist[-25:]
                reply = f"✅ *{arg}* takip listene eklendi! Her taramada özel olarak izlenecek."
        elif cmd in ("/sil", "/unwatch"):
            if arg in watchlist:
                watchlist.remove(arg)
                reply = f"🗑️ *{arg}* takip listenden çıkarıldı."
            else:
                reply = f"ℹ️ *{arg or '?'}* takip listende yok."
        elif cmd in ("/liste", "/watchlist"):
            price_map = {s["short"]: s for s in setups}
            lines = ["📋 *KİŞİSEL TAKİP LİSTESİ*"]
            if watchlist:
                for w in watchlist:
                    s = price_map.get(w)
                    if s:
                        lines.append(f"• *{w}* — `${s['price']}` ({s['change']:+.2f}%) | Skor `{s['score']}/100` ({s['decision']})")
                    else:
                        lines.append(f"• *{w}* — _(bir sonraki taramada güncellenecek)_")
            else:
                lines.append("_Liste boş. Eklemek için: `/ekle XLAB`_")
            if alerts:
                lines.append("\n🔔 *Aktif Fiyat Alarmları:*")
                for a in alerts:
                    arrow = "≥" if a.get("dir") == "above" else "≤"
                    lines.append(f"• *{a['symbol']}* {arrow} `${a['target']}`")
            reply = "\n".join(lines)
        elif cmd == "/alarm":
            try:
                target = float(arg2)
                if not arg or not arg.isalpha() or target <= 0:
                    raise ValueError
                cur_s = next((s for s in setups if s["short"] == arg), None)
                if not cur_s:
                    cur_s = server.analyze_single_symbol(arg, enrich=False)
                cur_p = cur_s["price"] if cur_s else 0
                direction = "above" if (cur_p == 0 or target >= cur_p) else "below"
                alerts.append({"symbol": arg, "target": target, "dir": direction, "chat_id": msg_chat_id})
                alerts = alerts[-30:]
                if arg not in watchlist:
                    watchlist.append(arg)
                dir_lbl = "üstüne çıkınca" if direction == "above" else "altına inince"
                reply = f"🔔 Alarm kuruldu: *{arg}* `${target:.3f}` {dir_lbl} bildirim gelecek (anlık: `${cur_p}`)."
            except Exception:
                reply = "Kullanım: `/alarm XLAB 2.00`"
        elif cmd in ("/tuyo", "/yalan", "/kontrol"):
            if not arg:
                reply = "Kullanım: `/tuyo XLAB` (birinden duyduğun hisseyi 5 noktada test eder)"
            else:
                found = next((s for s in setups if s["short"] == arg or s["symbol"] == arg), None)
                if not found:
                    found = server.analyze_single_symbol(arg, enrich=True)
                if found:
                    df = server.LAST_DF_CACHE.get(found["symbol"]) or server._fetch_yfinance_ohlcv(found["symbol"])
                    cap = build_tuyo_check_caption(found, regime_label=regime["label"])
                    png_path = chart_ai.render_setup_chart(df, found)
                    if png_path:
                        send_telegram_photo(png_path, caption=cap, chat_id=msg_chat_id)
                        try:
                            if not DRY_RUN:
                                os.remove(png_path)
                        except Exception:
                            pass
                    else:
                        send_telegram(cap, chat_id=msg_chat_id)
                    handled += 1
                    print(f"Tüyo kontrolü yanıtlandı: {text} -> chat {msg_chat_id}")
                    continue
                else:
                    reply = f"❌ `{arg}` için NASDAQ verisi bulunamadı."
        elif cmd in ("/haber", "/haberler", "/news"):
            reply = build_stock_news_message(symbol=arg or None, setups=setups)
        elif cmd in ("/analiz", "/grafik", "/fiyat", "/hisse"):
            if not arg:
                reply = "Kullanım: `/analiz XLAB` veya `/grafik NVDA`"
            else:
                found = next((s for s in setups if s["short"] == arg or s["symbol"] == arg), None)
                if not found:
                    found = server.analyze_single_symbol(arg, enrich=True)
                if found:
                    send_chart_with_ai(found, regime_label=regime["label"], chat_id=msg_chat_id)
                    handled += 1
                    print(f"Grafik+AI yanıtlandı: {text} -> chat {msg_chat_id}")
                    continue
                else:
                    reply = f"❌ `{arg}` için NASDAQ verisi bulunamadı. Örnek: `/analiz NVDA`, `/analiz XLAB`"

        if reply:
            send_telegram(reply, chat_id=msg_chat_id)
            handled += 1
            print(f"Komut yanıtlandı: {text} -> chat {msg_chat_id}")

    state["tg_offset"] = max_uid
    state["watchlist"] = watchlist
    state["alerts"] = alerts
    if handled:
        print(f"Toplam {handled} Telegram komutu yanıtlandı.")


def watch_loop(deadline, interval_sec=None):
    """
    Tam taramadan sonra, aynı iş içinde (aynı kilit, durum dosyası çakışması yok) birkaç dakikada bir
    sadece açık pozisyonların canlı fiyatını çekip stop / kâr kilidi / hedefleri kontrol eder.
    """
    interval_sec = int(interval_sec or os.getenv("WATCH_INTERVAL_SEC", "180"))
    try:
        import paper_trader as _pt
    except Exception as e:
        print(f"Bekçi: paper_trader yüklenemedi: {e}")
        return
    print(f"Bekçi döngüsü başladı (her {interval_sec} sn, ~{int(deadline - time.time())} sn kaldı)")
    while time.time() + interval_sec + 20 < deadline:
        time.sleep(interval_sec)
        try:
            is_open, status = server.is_us_market_open()
            if not is_open:
                print(f"Bekçi: borsa kapalı ({status}), döngü bitti.")
                break
            ext = ("PRE-MARKET" in status) or ("AFTER-HOURS" in status)
            st = _pt.load_state()
            if ext:
                syms = sorted(
                    {p["symbol"] for p in st.get("positions", []) if not p.get("is_option") and p.get("symbol")}
                    | {p["symbol"] for p in st.get("plans", []) if p.get("symbol")}
                )
                opt_pos = []
            else:
                syms = sorted(
                    {p["underlying"] if p.get("is_option") else p["symbol"] for p in st.get("positions", []) if p.get("underlying") or not p.get("is_option")}
                    | {p["symbol"] for p in st.get("plans", [])}
                )
                opt_pos = [p for p in st.get("positions", []) if p.get("is_option")]
            if not syms and not opt_pos:
                print("Bekçi: izlenecek pozisyon yok, döngü bitti.")
                break
            live = server.get_live_prices(syms) if syms else {}
            opt_quotes = server.get_live_option_prices(opt_pos) if opt_pos else {}
            if not live and not opt_quotes:
                print("Bekçi: canlı fiyat alınamadı, bir sonraki turu bekliyor.")
                continue
            res = _pt.watch_positions(live, notify=send_telegram, extended_hours=ext, option_quotes=opt_quotes)
            if res and res.get("saved"):
                _sync_dashboard_paper(_pt)
            print(f"Bekçi: {len(live)}/{len(syms)} hisse, {len(opt_quotes)}/{len(opt_pos)} opsiyon | sonuç: {res}")
        except Exception as e:
            print(f"Bekçi hata: {e}")


def main():
    server.SNIPER_MIN_SCORE = MIN_SCORE
    server._notify_sniper_telegram = lambda s: None

    state = load_state()
    now = time.time()

    market_open, market_status = server.is_us_market_open()
    regime = server.get_market_regime()
    print(f"Borsa: {market_status} | Rejim: {regime['label']} (VIX: {regime.get('vix')})")

    # Takip listesi + alarmlar + açık opsiyon dayanak hisselerini mutlaka taramaya dahil et
    extra_syms = list(state.get("watchlist", []))
    for al in state.get("alerts", []):
        if isinstance(al, dict) and al.get("symbol"):
            extra_syms.append(al["symbol"])
    try:
        import paper_trader as _pt_pre
        for _p in _pt_pre.load_state().get("positions", []):
            if _p.get("is_option") and _p.get("underlying"):
                extra_syms.append(_p["underlying"])
    except Exception:
        pass

    # 0) 2027 v8 Öz-Öğrenen Mum ML Beynini kontrol et / haftalık otomatik Walk-Forward yeniden eğit
    ai_brain = None
    try:
        import paper_trader as _pt_brain
        try:
            import ai_council
        except ImportError:
            from src import ai_council
        ai_brain = _pt_brain.get_ai_brain()
        ai_brain, trained_now = ai_council.ensure_brain_trained(ai_brain, period="4y")
        if trained_now:
            _pt_brain.update_ai_brain(ai_brain)
            print(
                f"AI 3-Başlı Mum ML Beyni eğitildi: n={ai_brain.get('n_samples')} (OOS={ai_brain.get('n_oos')}) | "
                f"Boğa WF AUC={ai_brain.get('wf_bull_auc')} 70/30={ai_brain.get('bull_oos_auc')} WR:%{ai_brain.get('bull_base_wr')}->%{ai_brain.get('bull_top_wr')} | "
                f"Patlama(Move) AUC={ai_brain.get('move_oos_auc')} | Ayı WF={ai_brain.get('wf_bear_auc')}"
            )
    except Exception as _be:
        print(f"AI Brain yükleme/eğitim uyarısı: {_be}")

    print(f"Tarama başlıyor (eşik: {MIN_SCORE}/100, dry_run={DRY_RUN})...")
    setups = server._run_full_market_scan(extra_symbols=extra_syms, ai_brain=ai_brain, regime=regime)
    try:
        if setups and ai_brain is not None:
            new_debs = [
                {
                    "symbol": s_.get("short") or s_.get("symbol"),
                    "side": s_.get("council_side", "CALL"),
                    "verdict": s_.get("council_verdict", "RED"),
                    "confidence": int(s_.get("council_confidence") or 0),
                    "option_approved": bool(s_.get("council_option_approved")),
                    "ml_prob_pct": s_.get("ml_bear_prob_pct") if s_.get("council_side") == "PUT" else s_.get("ml_prob_pct"),
                    "ml_move_prob_pct": s_.get("ml_move_prob_pct"),
                    "bull_case": s_.get("council_bull", ""),
                    "bear_case": s_.get("council_bear", ""),
                    "summary_tr": s_.get("council_summary", ""),
                    "source": s_.get("council_source", ""),
                }
                for s_ in setups if s_.get("council_evaluated")
            ][:6]
            if new_debs:
                import paper_trader as _pt_deb
                ai_brain["recent_debates"] = new_debs
                _pt_deb.update_ai_brain(ai_brain)
    except Exception:
        pass
    print(f"Taranan varlık: {len(setups)} (Evren: {server.LIVE_MOVERS_CACHE.get('total_universe', 0)})")
    if setups:
        top = ", ".join(f"{s['short']}:{s['score']}" for s in setups[:6])
        print(f"En yüksek puanlar -> {top}")

    # 1) Fiyat alarmlarını kontrol et
    check_price_alerts(state, setups)

    # 2) Sanal portföy (10 yıllık kanıtlı Core ETF Rotasyonu veya Seçici Hisse Motoru + gerçekçi komisyonlar)
    paper_trader_mod = None
    paper_summary = None
    radar = server.get_market_radar()
    macro = server.get_macro_calendar() or {}
    shield = server.evaluate_entry_shield(regime, market_status, radar=radar, macro=macro)
    core_etf = server.fetch_core_etf_signals(market_open=market_open)
    if core_etf and core_etf.get("ok"):
        print(_format_core_etf_line(core_etf))

    if os.getenv("PAPER_TRADING", "1") == "1":
        import paper_trader as _pt
        paper_trader_mod = _pt
        ext_hrs = ("PRE-MARKET" in market_status) or ("AFTER-HOURS" in market_status)
        if _pt.PAPER_STRATEGY == "core_etf":
            entry_session_ok = server.is_entry_window_open()
            if not entry_session_ok:
                print(f"Core ETF emir penceresi kapalı [{market_status}] — canlı değerleme & bekçi aktif")
            res = _pt.process_core_etf_scan(
                core_etf,
                notify=send_telegram,
                market_open=market_open,
                allow_new_entries=entry_session_ok,
                extended_hours=ext_hrs,
            )
        elif setups:
            if _pt.PAPER_STRATEGY == "hybrid":
                entry_session_ok = server.is_entry_window_open()
                _pt.process_core_etf_scan(
                    core_etf,
                    notify=send_telegram,
                    market_open=market_open,
                    allow_new_entries=entry_session_ok,
                    extended_hours=ext_hrs,
                    alloc_frac=_pt.HYBRID_CORE_FRAC,
                    record_curve=False,
                )
            if not shield["allowed"]:
                print(f"Taktiksel Long/CALL alım kilitli [{', '.join(shield['reasons'])}] — Core ETF & mevcut stoplar aktif")
            live_px, opt_quotes = {}, {}
            _st0 = {}
            try:
                _st0 = _pt.load_state()
                held = sorted(
                    {p["underlying"] if p.get("is_option") else p["symbol"] for p in _st0.get("positions", []) if p.get("underlying") or not p.get("is_option")}
                    | {p["symbol"] for p in _st0.get("plans", [])}
                )
                opt_pos = [p for p in _st0.get("positions", []) if p.get("is_option")]
                live_px = server.get_live_prices(held) if (held and market_open) else {}
                opt_quotes = server.get_live_option_prices(opt_pos) if (opt_pos and market_open and not ext_hrs) else {}
                present = {s_["symbol"] for s_ in setups}
                for s_ in setups:
                    if s_["symbol"] in live_px:
                        server._reprice_setup_levels(s_, live_px[s_["symbol"]])
                for hsym, lpx in live_px.items():
                    if hsym not in present:
                        setups.append({"symbol": hsym, "short": hsym, "price": lpx, "category": "NASDAQ", "score": 0})
                print(f"Canlı fiyat yenilendi: {len(live_px)}/{len(held)} hisse | {len(opt_quotes)}/{len(opt_pos)} opsiyon")
            except Exception as e:
                print(f"Canlı fiyat yenileme hatası: {e}")

            enr_setups = [s_ for s_ in setups if s_.get("enriched")]
            ai_cnt = sum(1 for s_ in enr_setups if "(AI)" in str(s_.get("news_bias") or ""))
            cat_cnt = sum(1 for s_ in enr_setups if "(KATALİZÖR)" in str(s_.get("news_bias") or ""))
            al_cnt = sum(1 for s_ in enr_setups if str(s_.get("news_verdict") or "").upper() == "AL")
            veto_cnt = sum(1 for s_ in enr_setups if bool(s_.get("news_veto")) or str(s_.get("news_verdict") or "").upper() == "UZAK_DUR")
            print(f"Haber Zenginleştirme ({len(enr_setups)} hisse): AI={ai_cnt}, Katalizör={cat_cnt} | AL={al_cnt}, VETO={veto_cnt}")

            is_hybrid = (_pt.PAPER_STRATEGY == "hybrid")
            rth_entry_ok = bool(server.is_entry_window_open() and (not macro.get("high_vol_alert")))
            allow_opts = bool(_pt.ALLOW_OPTIONS)
            allow_puts = bool(allow_opts and rth_entry_ok and float(regime.get("ndx_chg", 0) or 0) <= 0.8)
            allow_news_puts = bool(allow_opts and rth_entry_ok)
            allow_sel_longs = bool(shield.get("allow_selective_longs"))
            pm_scalp_ok = bool(_pt.PREMARKET_SCALP_ENABLED and ("PRE-MARKET" in market_status) and server.is_premarket_scalp_window() and (not macro.get("high_vol_alert")))
            print(
                f"Giriş Matrisi: Long={shield['allowed']} | SeçiciAyıLong={allow_sel_longs} | "
                f"Roket={bool(_pt.ROCKET_SLOT_ENABLED and shield.get('allow_rocket', shield['allowed']))} | "
                f"OPS={allow_opts} | PUT={allow_puts} | HaberPUT={allow_news_puts} | PM-Scalp={pm_scalp_ok}"
            )
            pm_cands = []
            if pm_scalp_ok:
                pm_cands = server.fetch_live_premarket_candidates(max_candidates=6)
                print(f"Pre-Market Scalp taraması: {len(pm_cands)} aday")
            opt_selector = server.select_best_option_contract if (allow_opts and _pt.PAPER_STRATEGY in ("hybrid", "stocks_options")) else None
            eff_scale = min(float(regime.get("scale", 1.0) or 1.0), 0.70) if (shield.get("selective_mode") or allow_sel_longs) else float(regime.get("scale", 1.0) or 1.0)
            core_pos_count = sum(1 for p in _st0.get("positions", []) if p.get("is_core_etf"))
            if is_hybrid:
                if core_pos_count == 0:
                    act_exp_frac, act_opt_slots, act_stk_slots = 0.95, (2 if allow_opts else 0), 3
                elif core_pos_count == 1:
                    act_exp_frac, act_opt_slots, act_stk_slots = 0.65, (2 if allow_opts else 0), 2
                else:
                    act_exp_frac, act_opt_slots, act_stk_slots = 0.50, (1 if allow_opts else 0), 2
                print(f"Hibrit Dağılım: Core={core_pos_count} ETF -> Aktif Tavan %{int(act_exp_frac*100)} (Hisse:{act_stk_slots}, OPS:{act_opt_slots}, Roket:{1 if _pt.ROCKET_SLOT_ENABLED else 0})")
            else:
                act_exp_frac, act_opt_slots, act_stk_slots = None, None, None
            res = _pt.process_scan(
                setups,
                notify=send_telegram,
                market_open=market_open,
                regime_scale=eff_scale,
                allow_new_entries=shield["allowed"],
                allow_selective_longs=allow_sel_longs,
                allow_rocket_entries=bool(_pt.ROCKET_SLOT_ENABLED and shield.get("allow_rocket", shield["allowed"])),
                allow_put_entries=(allow_puts and _pt.ALLOW_PUT_OPTIONS),
                allow_news_puts=(allow_news_puts and _pt.ALLOW_PUT_OPTIONS),
                allow_premarket_scalp=pm_scalp_ok,
                premarket_candidates=pm_cands,
                extended_hours=ext_hrs,
                option_quotes=opt_quotes,
                option_selector=opt_selector,
                max_active_exposure_frac=act_exp_frac,
                max_opt_slots=act_opt_slots,
                max_stk_slots=act_stk_slots,
            )
        else:
            res = None
        if res:
            dash = _pt.get_dashboard()
            paper_summary = {
                "equity": dash["equity"],
                "return_pct": dash["return_pct"],
                "cash": dash["cash"],
                "open_count": len(dash["positions"]),
                "commissions": dash.get("total_commissions_usd", 0.0),
            }
            print(f"Sanal portföy net varlık: {res['equity']:.2f}$ | komisyon: -{paper_summary['commissions']:.2f}$ | olay: {res['events']}")

    # 3) Sniper fırsat bildirimleri (>= 90/100) + Erken Roket Alarmları (RVOL 4x+, +%8..+%40) — Grafik + AI Analizi ile!
    alerts = [s for s in setups if (s["score"] >= MIN_SCORE and s.get("tradeable", True)) or (ROCKET_ALERTS and s.get("early_rocket"))]
    sent = 0
    for s in alerts[:3]:
        window = 12 * 3600 if s.get("early_rocket") else DEDUP_SECONDS.get(s["category"], DEFAULT_DEDUP)
        if now - float(state.get(s["symbol"], 0) or 0) < window:
            continue
        if send_chart_with_ai(s, regime_label=regime["label"]):
            state[s["symbol"]] = now
            sent += 1
            print(f"Grafik+AI bildirimi gönderildi: {s['short']} ({s['score']})")

    # 4) Akıllı Bülten: Borsa AÇIKKEN 15 dk'da bir, KAPALIYKEN sessiz modda 2 saatte bir
    open_interval = int(os.getenv("TOP_PICKS_INTERVAL_SEC", "840"))
    closed_interval = int(os.getenv("QUIET_INTERVAL_SEC", str(2 * 3600)))
    bulletin_interval = open_interval if market_open else closed_interval
    if setups and (now - float(state.get("top_picks_ts", 0) or 0) >= bulletin_interval):
        if send_telegram(build_15min_bulletin(setups, market_open, market_status, regime, paper_summary=paper_summary, shield=shield, core_etf=core_etf)):
            state["top_picks_ts"] = now
            print("Canlı NASDAQ bülteni gönderildi.")
            # En iyi 1. aday için görsel grafik + AI analizi (2 saatte bir aynı hisse için)
            best = next((s for s in setups if s.get("tradeable", True)), setups[0])
            chart_key = f"chart_{best['symbol']}"
            if now - float(state.get(chart_key, 0) or 0) >= 2 * 3600:
                if send_chart_with_ai(best, regime_label=regime["label"]):
                    state[chart_key] = now

    # 5) Yeni NASDAQ / Wall Street haberleri (tekrarsız)
    news_items = server.fetch_nasdaq_news_headlines(limit=6)
    fresh_news = []
    for n in news_items:
        nid = "news_" + hashlib.md5(n["title"].encode("utf-8", errors="ignore")).hexdigest()[:12]
        if nid not in state:
            fresh_news.append((nid, n))
    if fresh_news:
        lines = ["📰 *NASDAQ & WALL STREET HABER AKIŞI*\n"]
        for _, n in fresh_news[:5]:
            link_part = f" ([Oku]({n['url']}))" if n.get("url") else ""
            lines.append(f"• [{n['source']}] {n['sentiment_label']} — {n['title']}{link_part}")
        if send_telegram("\n".join(lines)):
            for nid, _ in fresh_news[:5]:
                state[nid] = now
            print(f"Haber paketi gönderildi: {min(len(fresh_news), 5)} haber")

    # 5b) Sistem Sağlık Bekçisi (Yahoo, Groq, 3-Başlı ML, Portföy, Devre Kesici, Canlı Karne)
    health = None
    try:
        try:
            import ai_council as _ac_h
        except ImportError:
            from src import ai_council as _ac_h
        _dash_h = paper_trader_mod.get_dashboard() if paper_trader_mod else None
        _ai_news_c = sum(1 for s_ in (setups or []) if "(AI)" in str(s_.get("news_bias") or ""))
        _cn_ai_c = sum(1 for s_ in (setups or []) if s_.get("council_source") == "AI-KONSEY")
        health = _ac_h.evaluate_system_health(
            ai_brain, paper_dash=_dash_h,
            scan_meta={"scanned_count": len(setups or []), "ai_news_cnt": _ai_news_c, "council_ai_cnt": _cn_ai_c},
            now=now,
        )
        print(f"Sağlık Bekçisi: {health['status']} ({health['score']}/100) | Uyarılar: {len(health['alerts'])}")
        if health["status"] == "KRİTİK" and health.get("alerts"):
            sig = hashlib.md5("|".join(health["alerts"]).encode("utf-8", errors="ignore")).hexdigest()[:10]
            last_h_ts = float(state.get("last_health_alert_ts") or 0)
            last_h_sig = str(state.get("last_health_alert_sig") or "")
            if (now - last_h_ts >= 6 * 3600) or (sig != last_h_sig):
                if send_telegram(_ac_h.build_health_report(health)):
                    state["last_health_alert_ts"] = now
                    state["last_health_alert_sig"] = sig
    except Exception as _he:
        print(f"Sağlık Bekçisi hatası: {_he}")

    # 6) Telegram komutlarını yanıtla (/help, /durum, /saglik, /analiz, /tuyo, /karne, /hesap, /ekle, /alarm vb.)
    process_telegram_commands(state, setups, market_open, market_status, regime, paper_trader_mod=paper_trader_mod, shield=shield, core_etf=core_etf, health=health)

    # 7) GitHub Pages Mobil Web / Telegram Mini App için canlı dashboard_data.json üret
    if setups:
        export_dashboard_json(setups, market_open, market_status, regime, paper_trader_mod=paper_trader_mod, shield=shield, core_etf=core_etf, health=health)

    # Eski kayıtları temizle (3 günden eski), kalıcı anahtarları KORU!
    keep_keys = {"tg_offset", "top_picks_ts", "watchlist", "alerts", "last_health_alert_ts", "last_health_alert_sig"}
    cleaned = {}
    for k, v in state.items():
        if k in keep_keys:
            cleaned[k] = v
        elif isinstance(v, (int, float)) and (now - v < 3 * 86400):
            cleaned[k] = v
    save_state(cleaned)
    print(f"Bitti. Fırsat: {len(alerts)} | Gönderilen: {sent}")

    # 8) Kalan sürede hafif pozisyon bekçisi (stop/kâr kilidi/hedef kontrolü birkaç dakikada bir)
    if os.getenv("PAPER_TRADING", "1") == "1" and WATCH_LOOP_SEC > 0:
        watch_loop(deadline=JOB_START + WATCH_LOOP_SEC)


if __name__ == "__main__":
    main()
