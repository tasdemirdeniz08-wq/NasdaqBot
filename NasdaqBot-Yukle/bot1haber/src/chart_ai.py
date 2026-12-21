"""
Profesyonel FinTech Mum Grafik (Candlestick + Risk/Ödül Kutuları + Hacim + RSI) + Groq AI Analiz Modülü
- Matplotlib (Agg backend) ile 3 panelli (Fiyat+EMA20/50+VWAP+TP/Stop Bölgeleri, Hacim, RSI14) yüksek kaliteli koyu tema grafik üretir.
- Groq API (GROQ_API_KEY) varsa hisse haberlerini ve teknik verileri değerlendirerek kısa Türkçe AI yorumu üretir.
"""
import os
import re
import json
import tempfile
import requests


DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_GROQ_FAST_MODEL = "llama-3.1-8b-instant"
GROQ_FALLBACK_MODELS = ("llama-3.3-70b-versatile", "llama-3.1-8b-instant", "openai/gpt-oss-20b", "qwen/qwen3-32b", "qwen/qwen3.8-27b")
GROQ_FAST_FALLBACK_MODELS = ("llama-3.1-8b-instant", "llama-3.3-70b-versatile", "openai/gpt-oss-20b", "qwen/qwen3-32b")
_GROQ_AUTH_FAILED = False


def _strip_think_tags(text):
    """Reasoning modellerinden gelen kapalı veya kesilmiş <think> bloklarını temizler."""
    if not text:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.IGNORECASE | re.DOTALL)
    return cleaned.strip()


def _groq_chat(prompt, fast=False, max_tokens=260, temperature=0.1, timeout=14, label="AI"):
    """Groq OpenAI-uyumlu API'ye istek atar; model emekli/404 olursa otomatik aktif yedek modellere geçer."""
    global _GROQ_AUTH_FAILED
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if _GROQ_AUTH_FAILED or not api_key or not prompt:
        return None

    env_m = os.getenv("GROQ_FAST_MODEL" if fast else "GROQ_MODEL", "").strip()
    base_list = GROQ_FAST_FALLBACK_MODELS if fast else GROQ_FALLBACK_MODELS
    models = []
    for m in ([env_m] if env_m else []) + list(base_list):
        if m and m not in models:
            models.append(m)

    for m in models:
        eff_max_tokens = max(max_tokens, 600) if ("gpt-oss" in m or "qwen3" in m) else max_tokens
        payload = {
            "model": m,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": eff_max_tokens,
        }
        if "gpt-oss" in m:
            payload["reasoning_effort"] = "low"
        try:
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
            )
            if r.status_code == 200:
                raw_msg = (r.json()["choices"][0]["message"].get("content") or "").strip()
                content = _strip_think_tags(raw_msg)
                if content:
                    return content
                continue
            print(f"Groq HTTP {r.status_code} ({label}/{m}): {r.text[:140]}")
            if r.status_code in (401, 403):
                _GROQ_AUTH_FAILED = True
                return None
            if r.status_code in (400, 404, 429):
                continue
            break
        except Exception as e:
            print(f"Groq AI error ({label}/{m}): {e}")
            continue
    return None


def generate_ai_commentary(setup, regime_label="NÖTR"):
    """Groq API ile kısa, gerçekçi Türkçe günlük al-sat (day-trade) AI değerlendirmesi üretir."""
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key or not setup:
        return _fallback_commentary(setup, regime_label)

    opt_txt = setup.get("options", {}).get("summary", "Opsiyon verisi yok")
    news_txt = setup.get("latest_news", "Önemli son dakika haberi yok")
    vwap_txt = f"${setup['vwap']} ({'Üstünde' if setup['price'] >= setup['vwap'] else 'Altında'})" if setup.get("vwap") else "Bilinmiyor"
    earn_txt = "⚠️ YAKIN BİLANÇO RİSKİ VAR" if setup.get("earnings_warning") else "Yakın bilanço yok"

    prompt = (
        f"Sen deneyimli bir NASDAQ günlük al-sat (day-trade / swing) analistisin. "
        f"Aşağıdaki verileri değerlendirip Türkçe, net, abartısız ve 3 kısa madde halinde yorum yap "
        f"(toplam 55 kelimeyi geçme, kesin kazanç vaadi verme):\n"
        f"- Hisse: {setup['short']} ({setup.get('sector', 'NASDAQ')}) | Fiyat: ${setup['price']} ({setup['change']:+.2f}%)\n"
        f"- Skor: {setup['score']}/100 | Karar: {setup['decision']} | Risk: {setup.get('risk_label','-')} | Piyasa: {regime_label}\n"
        f"- RSI: {setup['rsi']} | Hacim: {setup['vol_ratio']}x | ATR%: %{setup.get('atr_pct', '-')} | RS(NDX): {setup.get('rs_vs_ndx', 0):+.1f}%\n"
        f"- VWAP: {vwap_txt} | Kırılım: ${setup['breakout']} | Destek: ${setup['support_1']}\n"
        f"- Stop: ${setup['stop_loss']} (-%{setup['risk_pct']}) | TP1: ${setup['tp1']} | TP2: ${setup['tp2']}\n"
        f"- {opt_txt} | {earn_txt}\n"
        f"- Son Haber: {news_txt}\n"
        f"Format:\n• Görünüm: ...\n• Haber/Akış: ...\n• Risk Notu: ..."
    )

    content = _groq_chat(prompt, fast=False, max_tokens=260, temperature=0.3, timeout=15, label=setup.get("short", "COMMENT"))
    if content:
        return content

    return _fallback_commentary(setup, regime_label)


def classify_news_with_ai(symbol, headlines):
    """Groq API ile haber başlıklarının hisse için pozitif/negatif/nötr etkisini sınıflandırır."""
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key or not headlines:
        return None
    joined = "\n".join(f"- {h[:120]}" for h in headlines[:4])
    prompt = (
        f"{symbol} hissesi için şu haber başlıklarının toplam hisse fiyatına etkisi nedir? "
        f"Sadece tek kelime cevap ver: POZITIF, NEGATIF veya NOTR.\n{joined}"
    )
    ans = _groq_chat(prompt, fast=True, max_tokens=20, temperature=0.0, timeout=10, label=symbol)
    if ans:
        up = ans.upper()
        if "POZITIF" in up or "POZİTİF" in up:
            return 1, "POZİTİF"
        if "NEGATIF" in up or "NEGATİF" in up:
            return -1, "NEGATİF"
        return 0, "NÖTR"
    return None


_RED_FLAG_NEWS = (
    "public offering", "direct offering", "secondary offering", "share offering", "stock offering", "atm offering",
    "dilution", "dilutive", "reverse split", "bankruptcy", "chapter 11", "delist",
    "sec investigation", "sec probe", "doj probe", "fraud", "accounting irregularities", "class action",
    "clinical hold", "fda reject", "complete response letter",
    "guidance cut", "cuts guidance", "lowers guidance", "slashed forecast",
    "misses estimates", "missed estimates", "downgraded to sell", "downgrade to sell", "downgrade to underperform",
    "product recall", "data breach", "ceo resigns", "cfo resigns", "mass layoffs",
)

_CLICKBAIT_NEWS = (
    "stocks to watch", "should you buy", "is it a buy", "millionaire",
    "top 3", "top 5", "best stocks", "motley fool", "what to know", "here's why", "market recap",
    "beats the industry", "beats the market", "beats the s&p", "stocks to buy",
    "unusual volume movers", "top us stock gainers", "penny stock surges",
    "dalal street", "mutual fund",
    "these 3 stocks", "these 5 stocks", "dividend king", "poised to outperform",
    "analyst insights", "price targets & recommendations", "stock chart & technical analysis",
    "stock price, news, quote and history", "stock forecasts", "which stock could lead",
)

_SPAC_NOISE = (
    "acquisition i corp", "acquisition ii corp", "acquisition iii corp",
    "acquisition corp", "acquisition ltd", "blank check", "capital corp",
)

_POS_CATALYST_PHRASES = (
    "beats estimates", "beat estimates", "earnings beat", "raises guidance", "raised guidance", "hikes guidance",
    "strong guidance", "guidance raised", "outlook raised", "outlook hiked",
    "fda approval", "fda approves", "fda clears", "breakthrough therapy",
    "wins contract", "major contract", "awarded contract", "extends contract", "strategic partnership", "partnership with",
    "upgraded to buy", "upgraded to outperform", "upgrade to outperform", "upgrade to buy",
    "price target raised", "raises price target", "raised to",
    "raises target", "boosts price target", "hikes price target",
    "bullish coverage", "bullish initiation", "coverage initiation", "initiates coverage", "initiated at",
    "buy rating", "maintained buy", "maintains buy", "reiterates buy", "overweight rating",
    "positive data", "positive results", "met primary", "primary endpoint", "phase 3 success", "phase 3 data",
    "to acquire", "acquisition of", "agrees to acquire", "merger agreement", "buyout deal", "licensing deal",
    "shares jump", "shares surge", "shares soar", "shares rally",
    "stock jumps", "stock surges", "stock soars", "soars to", "jumps following", "surges after",
    "rallies on", "rallies after", "multi-million", "billion-dollar", "billion dollar",
    "share buyback", "buyback program", "buyback authorization", "completes eur", "record revenue", "record earnings",
    "surges on", "soars on", "jumps on", "approval", "contract with",
    "rekor", "onay", "anlaşma", "beklentiyi aştı",
)


def _has_phrase(text_low, phrase):
    """Kelime sınırı ile eşleşme ('cut' kelimesi 'Arcutis' içinde eşleşmesin)."""
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text_low))

_NON_TICKER_ACRONYMS = {
    "FDA", "SEC", "DOJ", "FTC", "CEO", "CFO", "COO", "CTO", "IPO", "ETF",
    "USD", "EUR", "GDP", "CPI", "PPI", "FOMC", "FED", "AI", "US", "UK", "EU",
    "Q1", "Q2", "Q3", "Q4", "YOY", "QOQ", "EPS", "PE", "EV", "PT", "PR", "IR",
    "INC", "LLC", "PLC", "LTD", "CORP", "USA", "NYSE", "AMEX", "OTC",
}


def _is_relevant_headline(symbol, title, source=""):
    """Alakasız şirket veya kısa sembol kelime çakışmalarını (ör. EYE='eye', DSP='Dalal Street') eler."""
    sym_up = str(symbol or "").strip().upper()
    t = str(title or "").strip()
    if not sym_up or not t:
        return False
    low = t.lower()
    if "dalal street" in low:
        return False
    if any(sp in low for sp in _SPAC_NOISE):
        return False

    has_exact_upper = bool(re.search(rf"(?<![A-Za-z]){re.escape(sym_up)}(?![A-Za-z])", t))
    has_dollar_sym = bool(re.search(rf"\${re.escape(sym_up)}(?![A-Za-z])", t))

    # Başka bir şirketin satın alma / sürüş haberi (ör. "PANW to Acquire..." FTNT için, "SpaceX..." PLTR için)
    acq_m = re.match(r"^\s*([A-Z]{2,5})\s+(?i:to acquire|acquires|agrees to|announces|downgraded|upgraded|surges|soars|jumps|falls|plunges)", t)
    if acq_m and acq_m.group(1) not in _NON_TICKER_ACRONYMS and acq_m.group(1) != sym_up:
        return False
    if ("spacex" in low or "x-energy" in low) and not (has_exact_upper or has_dollar_sym):
        return False

    raw_tickers = []
    for m in re.finditer(r"\(([A-Z]{2,5})\)|(?:NASDAQ|NYSE|AMEX)\s*:\s*([A-Z]{2,5})", t):
        tk = m.group(1) or m.group(2)
        if tk and tk not in _NON_TICKER_ACRONYMS:
            raw_tickers.append(tk)
    if raw_tickers and (sym_up not in raw_tickers) and not (has_exact_upper or has_dollar_sym):
        return False

    src_low = str(source or "").strip().lower()
    if src_low != "yahoo" and len(sym_up) <= 4:
        if not (has_exact_upper or has_dollar_sym):
            return False
    return True

_NEG_CATALYST_PHRASES = (
    "misses", "missed", "miss estimates", "downgrade", "downgraded", "lawsuit", "probe",
    "cut", "cuts", "price target cut", "cuts price target", "slashed",
    "plunge", "plunges", "plunged", "slump", "slumps", "slumped",
    "tumbles", "tumbled", "drops on", "falls on", "warning", "weak guidance", "loss widens",
    "zarar", "soruşturma", "düşüş", "beklenti altı",
)


def _normalize_news_items(news_items):
    norm = []
    for it in (news_items or []):
        if isinstance(it, dict):
            title = str(it.get("title") or "").strip()
            age_h = it.get("age_hours")
            fresh = bool(it.get("fresh", True if age_h is None else age_h <= 72))
            src = str(it.get("source") or "").strip()
        else:
            title = str(it or "").strip()
            age_h = None
            fresh = True
            src = ""
        if title:
            norm.append({"title": title, "age_hours": age_h, "fresh": fresh, "source": src})
    return norm


def _format_news_verdict(verdict, strength, reason, fresh_count, source):
    verdict = str(verdict or "BEKLE").upper()
    if verdict not in ("AL", "BEKLE", "UZAK_DUR"):
        verdict = "BEKLE"
    strength = max(-10, min(10, int(strength or 0)))
    reason_clean = str(reason or "").strip()[:110]
    bias = "POZİTİF" if verdict == "AL" else ("NEGATİF" if verdict == "UZAK_DUR" else "NÖTR")
    catalyst = "BULL" if verdict == "AL" else ("BEAR" if verdict == "UZAK_DUR" else "NONE")
    return {
        "verdict": verdict,
        "bias": bias,
        "catalyst": catalyst,
        "strength": strength,
        "veto": verdict == "UZAK_DUR",
        "fresh_count": int(fresh_count),
        "source": source,
        "reason": reason_clean,
    }


def evaluate_news_trade_decision(symbol, news_items, setup_context=None, use_ai=True):
    """
    Hisseye özel haberleri tarayarak yapılandırılmış işlem kararı üretir:
    AL (taze somut pozitif katalizör), BEKLE (clickbait/nötr/eski), UZAK_DUR (kırmızı bayrak/negatif).
    Groq API varsa AI JSON kararı, yoksa deterministik katalizör puanlaması kullanır.
    """
    items = _normalize_news_items(news_items)
    if not items:
        return _format_news_verdict(
            "BEKLE", 0, "Son 72 saatte hisseye özel taze haber yok", 0, "YOK"
        )

    rel_items = [it for it in items if _is_relevant_headline(symbol, it["title"], it.get("source", ""))]
    if not rel_items:
        return _format_news_verdict(
            "BEKLE", 0, "Hisseyle doğrudan ilgili taze haber bulunamadı", 0, "FİLTRE"
        )

    fresh_items = [it for it in rel_items if it["fresh"]]

    # 1) Kural-temelli Kırmızı Bayrak (Hard Veto) — Groq'tan önce çalışır
    for it in rel_items:
        age_h = it["age_hours"]
        if age_h is not None and age_h > 96:
            continue
        low = it["title"].lower()
        for rf in _RED_FLAG_NEWS:
            if _has_phrase(low, rf):
                return _format_news_verdict(
                    "UZAK_DUR", -10, f"Kırmızı bayrak haber: {it['title'][:90]}", len(fresh_items), "KURAL-VETO"
                )

    # 2) Groq AI Yapılandırılmış JSON Kararı
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if use_ai and api_key and not _GROQ_AUTH_FAILED:
        lines = []
        for it in rel_items[:5]:
            if it["age_hours"] is not None:
                age_tag = f"[{int(round(it['age_hours']))}s önce]"
            else:
                age_tag = "[Güncel]"
            lines.append(f"- {age_tag} {it['title'][:130]}")
        ctx_line = ""
        if isinstance(setup_context, dict) and setup_context.get("price"):
            ctx_line = (
                f"\nTeknik Bağlam: Fiyat ${setup_context.get('price')} "
                f"({setup_context.get('change', 0):+.2f}%), "
                f"Hacim {setup_context.get('vol_ratio', 1.0)}x, "
                f"Skor {setup_context.get('score', '-')}/100"
            )
        prompt = (
            f"Sen disiplinli bir NASDAQ portföy yöneticisisin. {symbol} hissesi için aşağıdaki haber başlıklarına bakarak işlem kararı ver.\n"
            f"Kurallar:\n"
            f"- AL (strength 5..10): YALNIZCA son 72 saat içinde taze, somut ve hisseyi yükseltecek katalizör varsa "
            f"(bilanço/beklenti aşımı, rehberlik yükseltme, FDA/ürün onayı, büyük sözleşme/ortaklık, analist upgrade/hedef yükseltme, hisse geri alımı, güçlü talep).\n"
            f"- BEKLE (strength -2..4): Clickbait ('3 stocks to watch', 'should you buy'), genel piyasa yorumu, eski haber (>72s) veya zayıf/kararsız haberler.\n"
            f"- UZAK_DUR (strength -10..-4): Negatif haber (bedelli/offering/dilution, bilanço kaçırma, not indirimi, soruşturma, dava, geri çağırma, zayıf beklenti).\n"
            f"SADECE geçerli tek satır JSON döndür:\n"
            f'{{"verdict": "AL" | "BEKLE" | "UZAK_DUR", "strength": -10..10, "reason": "Kısa 1 cümle Türkçe gerekçe (maks 95 karakter)"}}'
            f"{ctx_line}\nHaberler:\n" + "\n".join(lines)
        )
        raw = _groq_chat(prompt, fast=True, max_tokens=220, temperature=0.0, timeout=12, label=symbol)
        if raw:
            try:
                cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
                m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    v = str(parsed.get("verdict") or "BEKLE").strip().upper()
                    if v not in ("AL", "BEKLE", "UZAK_DUR"):
                        v = "BEKLE"
                    try:
                        st_val = int(round(float(parsed.get("strength", 0))))
                    except Exception:
                        st_val = 0
                    st_val = max(-10, min(10, st_val))
                    reason_txt = str(parsed.get("reason") or "").strip()[:110]
                    # Tazelik koruması: son 72s içinde taze haber yoksa AL olamaz
                    if len(fresh_items) == 0 and v == "AL":
                        v = "BEKLE"
                        st_val = min(st_val, 3)
                        reason_txt = (reason_txt[:85] + " (taze haber yok, >72s)").strip()
                    return _format_news_verdict(v, st_val, reason_txt, len(fresh_items), "AI")
            except Exception as e:
                print(f"Groq news JSON parse fallback ({symbol}): {e}")

    # 3) Akıllı Katalizör Yedek Motoru (GROQ yoksa veya API hatasında)
    non_clickbait_fresh = []
    for it in fresh_items:
        low = it["title"].lower()
        if any(cb in low for cb in _CLICKBAIT_NEWS):
            continue
        non_clickbait_fresh.append(it)

    pos_hits = 0
    neg_hits = 0
    pos_title = ""
    neg_title = ""
    for it in non_clickbait_fresh:
        low = it["title"].lower()
        p_cnt = sum(1 for kw in _POS_CATALYST_PHRASES if _has_phrase(low, kw))
        n_cnt = sum(1 for kw in _NEG_CATALYST_PHRASES if _has_phrase(low, kw))
        if p_cnt > 0 and not pos_title:
            pos_title = it["title"]
        if n_cnt > 0 and not neg_title:
            neg_title = it["title"]
        pos_hits += p_cnt
        neg_hits += n_cnt

    if neg_hits > 0 and neg_hits >= pos_hits:
        return _format_news_verdict(
            "UZAK_DUR", -max(5, min(9, 4 + neg_hits * 2)),
            f"Negatif haber: {neg_title[:85]}", len(fresh_items), "KATALİZÖR"
        )
    if pos_hits >= 1 and len(fresh_items) > 0:
        return _format_news_verdict(
            "AL", min(9, 5 + pos_hits * 2),
            f"Pozitif katalizör: {pos_title[:85]}", len(fresh_items), "KATALİZÖR"
        )
    return _format_news_verdict(
        "BEKLE", 0, "Net fiyat hareket ettiren taze katalizör bulunamadı", len(fresh_items), "KATALİZÖR"
    )


def generate_weekly_ai_autopsy(recent_closed, stats):
    """Pazar 21:00 TR haftalık raporunda Groq AI ile 'Fon Yöneticisi Performans Otopsisi' üretir."""
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key or not recent_closed:
        return ""
    lines = []
    for c in recent_closed[-20:]:
        tags = ",".join(c.get("tags", [])) or "Genel"
        lines.append(f"- {c['short']}: {c['pnl_usd']:+.2f}$ ({c['pnl_pct']:+.1f}%) | {c['reason']} | Rozet: {tags} | {c.get('hold_hours',0)}s")
    prompt = (
        "Sen disiplinli bir NASDAQ algoritmik fon yöneticisisin. Aşağıdaki haftalık kapanan sanal işlemleri "
        "(komisyonlar dahil) analiz edip Türkçe, net ve 4 kısa maddeyle haftalık otopsi yaz (maks 80 kelime):\n"
        f"Özet: {len(recent_closed)} işlem | Kazanma: %{stats.get('win_rate','-')} | Profit Factor: {stats.get('profit_factor','-')}\n"
        + "\n".join(lines)
        + "\nFormat:\n• En İyi Çalışan: ...\n• Zayıf Nokta: ...\n• Risk/Komisyon Notu: ...\n• Haftaya Öneri: ..."
    )
    txt = _groq_chat(prompt, fast=False, max_tokens=280, temperature=0.3, timeout=15, label="WEEKLY_AUTOPSY")
    if txt:
        return "\n\n🧠 *HAFTALIK GROQ AI FON YÖNETİCİSİ OTOPSİSİ:*\n" + txt
    return ""


def _fallback_commentary(setup, regime_label):
    if not setup:
        return ""
    vwap_note = ""
    if setup.get("vwap"):
        vwap_note = "VWAP üstünde alıcılı" if setup["price"] >= setup["vwap"] else "VWAP altında baskılı"
    earn_note = "⚠️ Yakın bilanço riski mevcut." if setup.get("earnings_warning") else "Yakın bilanço riski görünmüyor."
    return (
        f"• Görünüm: {setup['decision']} ({setup['score']}/100), RSI {setup['rsi']}, hacim {setup['vol_ratio']}x"
        + (f", {vwap_note}." if vwap_note else ".")
        + f"\n• Piyasa: {regime_label} | {setup.get('risk_label', '')} (Stop -%{setup['risk_pct']})."
        + f"\n• Risk Notu: {earn_note}"
    )


def render_setup_chart(df, setup, out_path=None):
    """
    Profesyonel 3 Panelli FinTech Grafik (OPT Pro Signal tarzı):
    1) Mum Grafiği + EMA20/50 + VWAP + Gerçek Kırılım/Destek + Geleceğe Dönük Risk/Ödül Projeksiyon Kutusu + Çakışmasız Hap Fiyat Etiketleri
    2) Hacim + 20 Günlük Ortalama Hacim Çizgisi
    3) RSI (14) + 30/70 Bantları + Alt Haber Karar Şeridi + Gerçek Tarih Ekseni
    """
    if df is None or len(df) < 15 or not setup:
        return None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.patches as patches
        import numpy as np

        plot_raw = df.tail(55).copy()
        date_labels = []
        for idx_val in plot_raw.index:
            if hasattr(idx_val, "strftime"):
                date_labels.append(idx_val.strftime("%d/%m"))
            else:
                date_labels.append(str(idx_val)[:10])
        plot_df = plot_raw.reset_index(drop=True)
        n = len(plot_df)
        xs = np.arange(n)

        o = plot_df["open"].astype(float).values.copy()
        h = plot_df["high"].astype(float).values.copy()
        l = plot_df["low"].astype(float).values.copy()
        c = plot_df["close"].astype(float).values.copy()
        v = plot_df["volume"].astype(float).values.copy() if "volume" in plot_df else np.zeros(n)

        cur_p = float(setup["price"])
        if cur_p > 0 and n > 0 and abs(cur_p - c[-1]) / max(c[-1], 1e-6) <= 0.25:
            c[-1] = cur_p
            h[-1] = max(h[-1], cur_p)
            l[-1] = min(l[-1], cur_p)

        full_c = df["close"].astype(float)
        ema20 = full_c.ewm(span=20, adjust=False).mean().tail(n).values
        ema50 = full_c.ewm(span=50, adjust=False).mean().tail(n).values
        vol_ma20 = df["volume"].astype(float).rolling(20).mean().tail(n).values if "volume" in df else np.zeros(n)

        delta = full_c.diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi_vals = (100 - (100 / (1 + rs))).fillna(50).tail(n).values

        # Profesyonel Koyu Obsidian Tema
        bg = "#080c14"
        panel_bg = "#0f1623"
        grid_c = "#1e293b"
        txt_c = "#f1f5f9"
        muted_c = "#94a3b8"
        green = "#10b981"
        red = "#f43f5e"

        fig, (ax1, ax2, ax3) = plt.subplots(
            3, 1, figsize=(12.2, 8.1),
            gridspec_kw={"height_ratios": [4.1, 1.0, 1.1], "hspace": 0.08},
            sharex=True,
        )
        fig.patch.set_facecolor(bg)
        for ax in (ax1, ax2, ax3):
            ax.set_facecolor(panel_bg)
            ax.grid(color=grid_c, linestyle="--", linewidth=0.55, alpha=0.65)
            ax.tick_params(colors=muted_c, labelsize=8.5)
            for sp in ax.spines.values():
                sp.set_color(grid_c)
                sp.set_linewidth(0.8)

        stop_p = float(setup.get("stop_loss") or 0)
        tp1_p = float(setup.get("tp1") or 0)
        tp2_p = float(setup.get("tp2") or 0)
        brk_p = float(setup.get("swing_breakout") or setup.get("breakout") or 0)
        sup_p = float(setup.get("support_1") or 0)
        vwap_p = float(setup.get("vwap") or 0)

        def _fmt_y(val):
            return f"${val:.2f}" if val >= 10 else f"${val:.3f}"

        # 1) Gerçek Kırılım (R1) ve Destek (S1) Bölgeleri — yalnızca son 25 mumda çizilir
        z_x0 = max(0, n - 25)
        if brk_p > 0:
            brk_c = "#10b981" if cur_p >= brk_p else "#a855f7"
            ax1.plot([z_x0, n - 0.4], [brk_p, brk_p], color=brk_c, linestyle="--", linewidth=1.25, alpha=0.85, zorder=4)
            # Kırılım seviyesine yakın son zirve mumunu küçük işaretle vurgula
            touch_idxs = [i for i in range(z_x0, n) if h[i] >= brk_p * 0.988]
            if touch_idxs:
                ax1.scatter([touch_idxs[0]], [h[touch_idxs[0]]], color=brk_c, s=26, marker="v", zorder=6)
        if sup_p > 0 and sup_p < cur_p:
            ax1.plot([z_x0, n - 0.4], [sup_p, sup_p], color="#38bdf8", linestyle=":", linewidth=1.15, alpha=0.8, zorder=4)

        # 2) TradingView Tarzı Geleceğe Dönük Risk/Ödül Projeksiyon Kutusu (mevcut mumun hemen sağında)
        box_x0 = n - 0.35
        box_x1 = n + 5.2
        box_mid = (box_x0 + box_x1) / 2.0
        if tp1_p > cur_p:
            ax1.add_patch(patches.Rectangle((box_x0, cur_p), box_x1 - box_x0, tp1_p - cur_p,
                                            facecolor="#10b981", edgecolor="#10b981", linewidth=0.7, alpha=0.18, zorder=2))
            tp1_pct = (tp1_p / cur_p - 1.0) * 100.0
            rr = (tp1_p - cur_p) / max(cur_p - stop_p, 1e-6) if 0 < stop_p < cur_p else 1.5
            ax1.text(box_mid, (cur_p + tp1_p) / 2.0, f"HEDEF +{tp1_pct:.1f}%\n(R:R 1:{rr:.1f})",
                     color="#6ee7b7", fontsize=8.0, fontweight="bold", ha="center", va="center",
                     bbox=dict(boxstyle="round,pad=0.22", facecolor="#064e3b", edgecolor="none", alpha=0.65), zorder=7)
        if tp2_p > tp1_p > cur_p:
            ax1.add_patch(patches.Rectangle((box_x0, tp1_p), box_x1 - box_x0, tp2_p - tp1_p,
                                            facecolor="#34d399", edgecolor="#059669", linewidth=0.5, alpha=0.08, zorder=1))
        if 0 < stop_p < cur_p:
            ax1.add_patch(patches.Rectangle((box_x0, stop_p), box_x1 - box_x0, cur_p - stop_p,
                                            facecolor="#f43f5e", edgecolor="#f43f5e", linewidth=0.7, alpha=0.20, zorder=2))
            st_pct = (1.0 - stop_p / cur_p) * 100.0
            ax1.text(box_mid, (cur_p + stop_p) / 2.0, f"RİSK -{st_pct:.1f}%",
                     color="#fda4af", fontsize=8.0, fontweight="bold", ha="center", va="center",
                     bbox=dict(boxstyle="round,pad=0.20", facecolor="#4c0519", edgecolor="none", alpha=0.70), zorder=7)

        # Mumlar
        width = 0.62
        for i in range(n):
            col = green if c[i] >= o[i] else red
            ax1.plot([xs[i], xs[i]], [l[i], h[i]], color=col, linewidth=1.15, zorder=3)
            body_low = min(o[i], c[i])
            body_h = max(abs(c[i] - o[i]), (h[i] - l[i]) * 0.04, 1e-5)
            ax1.add_patch(patches.Rectangle((xs[i] - width / 2, body_low), width, body_h,
                                            facecolor=col, edgecolor=col, zorder=4))

        # EMA20 / EMA50 + VWAP
        ax1.plot(xs, ema20, color="#fbbf24", linewidth=1.45, label="EMA 20", zorder=5)
        ax1.plot(xs, ema50, color="#38bdf8", linewidth=1.45, label="EMA 50", zorder=5)
        if vwap_p > 0:
            ax1.plot([z_x0, n + 5.2], [vwap_p, vwap_p], color="#c084fc", linestyle=":", linewidth=1.35, alpha=0.9,
                     label=f"VWAP {_fmt_y(vwap_p)}", zorder=5)

        # Y-ekseni sınırlarını gerçek fiyat + hedef/stop bandına göre ayarla
        y_vals = [float(np.min(l)), float(np.max(h)), cur_p]
        for lv_p in (stop_p, tp1_p, tp2_p, brk_p, sup_p):
            if lv_p > 0:
                y_vals.append(lv_p)
        y_lo = min(y_vals) * 0.985
        y_hi = max(y_vals) * 1.022
        if y_hi <= y_lo:
            y_hi = y_lo * 1.05
        ax1.set_ylim(y_lo, y_hi)

        # 3) Çakışmasız Sağ Kenar Fiyat Etiketleri (Yüzde Mesafeli + Yönlendirici Çizgili)
        pills = []
        if tp2_p > cur_p:
            p2 = (tp2_p / cur_p - 1.0) * 100.0
            pills.append((tp2_p, f"TP2 {_fmt_y(tp2_p)} (+%{p2:.1f})", "#059669", "#ffffff", ":"))
        if tp1_p > cur_p:
            p1 = (tp1_p / cur_p - 1.0) * 100.0
            pills.append((tp1_p, f"TP1 {_fmt_y(tp1_p)} (+%{p1:.1f})", "#10b981", "#042f2e", "--"))
        if brk_p > 0:
            b_dist = (brk_p / cur_p - 1.0) * 100.0 if cur_p > 0 else 0.0
            if cur_p >= brk_p:
                pills.append((brk_p, f"KIRILDI {_fmt_y(brk_p)}", "#0d9488", "#ffffff", "--"))
            else:
                pills.append((brk_p, f"KIRILIM {_fmt_y(brk_p)} (+%{b_dist:.1f})", "#a855f7", "#ffffff", "--"))
        pills.append((cur_p, f"ANLIK {_fmt_y(cur_p)}", "#f8fafc", "#0f172a", "-"))
        if vwap_p > 0 and abs(vwap_p - cur_p) / max(cur_p, 1e-6) > 0.012:
            pills.append((vwap_p, f"VWAP {_fmt_y(vwap_p)}", "#9333ea", "#ffffff", ":"))
        if sup_p > 0 and sup_p < cur_p and (stop_p <= 0 or abs(sup_p - stop_p) / max(cur_p, 1e-6) > 0.015):
            s_dist = (sup_p / cur_p - 1.0) * 100.0
            pills.append((sup_p, f"DESTEK {_fmt_y(sup_p)} ({s_dist:+.1f}%)", "#0284c7", "#ffffff", ":"))
        if stop_p > 0:
            r_pct = (stop_p / cur_p - 1.0) * 100.0
            pills.append((stop_p, f"STOP {_fmt_y(stop_p)} ({r_pct:+.1f}%)", "#f43f5e", "#ffffff", "--"))

        # Yatay çizgi sadece projeksiyon kutusu boyunca + çakışmaları dikeyde aç (min_gap)
        pills.sort(key=lambda x: x[0])
        min_gap = (y_hi - y_lo) * 0.068
        y_texts = [p[0] for p in pills]
        for idx_p in range(1, len(y_texts)):
            if y_texts[idx_p] - y_texts[idx_p - 1] < min_gap:
                y_texts[idx_p] = y_texts[idx_p - 1] + min_gap
        if y_texts and y_texts[-1] > y_hi - min_gap * 0.45:
            shift = y_texts[-1] - (y_hi - min_gap * 0.45)
            y_texts = [yt - shift for yt in y_texts]
            for idx_p in range(len(y_texts) - 2, -1, -1):
                if y_texts[idx_p + 1] - y_texts[idx_p] < min_gap:
                    y_texts[idx_p] = y_texts[idx_p + 1] - min_gap

        for (y_val, label, bg_c, fg_c, ls), y_txt in zip(pills, y_texts):
            ax1.plot([box_x0, box_x1], [y_val, y_val], color=bg_c, linestyle=ls, linewidth=1.05, alpha=0.85, zorder=5)
            ax1.plot([box_x1, n + 5.75], [y_val, y_txt], color=bg_c, linestyle="-", linewidth=0.9, alpha=0.75, zorder=5)
            ax1.text(
                n + 5.85, y_txt, f" {label} ",
                color=fg_c, fontsize=7.6, fontweight="bold", va="center", ha="left",
                bbox=dict(boxstyle="round,pad=0.22", facecolor=bg_c, edgecolor="none", alpha=0.96),
                zorder=8,
            )

        # Üst Başlık & Sağ Üst Skor/Risk/PEAD Kartı
        chg = float(setup.get("change", 0))
        chg_c = green if chg >= 0 else red
        chg_s = f"{chg:+.2f}%"
        sc = int(setup.get("score", 0))
        sc_bg = "#065f46" if sc >= 75 else ("#92400e" if sc >= 55 else "#881337")

        fig.text(0.06, 0.956, f"{setup['short']}", color=txt_c, fontsize=16, fontweight="bold")
        pead_tag = " · PEAD Bilanço" if setup.get("pead_breakout") else ""
        fig.text(0.155, 0.958, f"NASDAQ · {setup.get('sector', 'Hisse')}{pead_tag}", color=muted_c, fontsize=10)
        fig.text(0.06, 0.925, f"{_fmt_y(cur_p)}  ({chg_s})   |   ATR: %{setup.get('atr_pct', '-')}   |   Hacim: {setup.get('vol_ratio', '-')}x   |   RS(NDX): {setup.get('rs_vs_ndx', 0):+.1f}%",
                 color=chg_c, fontsize=9.3, fontweight="bold")

        hz = setup.get("horizons") or {}
        hz_txt = ""
        if hz:
            hz_txt = f"\nG:{hz.get('gunluk',{}).get('score','-')} · 2-3G:{hz.get('swing_2_3',{}).get('score','-')} · H:{hz.get('haftalik',{}).get('score','-')}"
        risk_clean = str(setup.get("risk_label", "")).replace("🟢 ", "").replace("🟡 ", "").replace("🔴 ", "").strip()
        badge_head = f"SKOR {sc}/100  |  {risk_clean}" if risk_clean else f"SKOR {sc}/100"
        badge_txt = f"{badge_head}{hz_txt}"
        fig.text(
            0.945, 0.942, badge_txt, color="#ffffff", fontsize=8.6, fontweight="bold", ha="right", va="center",
            bbox=dict(boxstyle="round,pad=0.42", facecolor=sc_bg, edgecolor="#334155", linewidth=1.0),
        )

        ax1.set_xlim(-1, n + 14.8)
        ax1.set_ylabel("Fiyat ($)", color=muted_c, fontsize=8.5)
        ax1.legend(loc="upper left", facecolor=panel_bg, edgecolor=grid_c, labelcolor=txt_c, fontsize=8.1, framealpha=0.9)

        # Panel 2: Hacim + 20G Ortalama
        vol_cols = [green if c[i] >= o[i] else red for i in range(n)]
        ax2.bar(xs, v, color=vol_cols, width=0.65, alpha=0.72, zorder=2)
        if np.any(vol_ma20 > 0):
            ax2.plot(xs, vol_ma20, color="#fbbf24", linewidth=1.1, alpha=0.9, zorder=3)
        ax2.set_ylabel("Hacim", color=muted_c, fontsize=8.2)

        # Panel 3: RSI (14) + Gerçek Tarihler
        ax3.plot(xs, rsi_vals, color="#38bdf8", linewidth=1.4, zorder=3)
        ax3.axhline(70, color="#f43f5e", linestyle=":", linewidth=0.9, alpha=0.75)
        ax3.axhline(30, color="#10b981", linestyle=":", linewidth=0.9, alpha=0.75)
        ax3.fill_between(xs, rsi_vals, 70, where=(rsi_vals >= 70), color="#f43f5e", alpha=0.18)
        ax3.fill_between(xs, rsi_vals, 30, where=(rsi_vals <= 30), color="#10b981", alpha=0.18)
        ax3.set_ylim(10, 90)
        ax3.set_ylabel(f"RSI ({rsi_vals[-1]:.0f})", color=muted_c, fontsize=8.2)

        tick_step = max(1, n // 7)
        tick_idxs = list(range(0, n, tick_step))
        if (n - 1) not in tick_idxs:
            tick_idxs.append(n - 1)
        ax3.set_xticks(tick_idxs)
        ax3.set_xticklabels([date_labels[idx_t] for idx_t in tick_idxs], color=muted_c, fontsize=8.0)

        # Alt Haber Karar Şeridi + Filigran
        nv = str(setup.get("news_verdict") or "").upper()
        n_txt = setup.get("news_reason") or setup.get("latest_news") or "Son 72 saatte öne çıkan haber yok"
        if nv == "AL":
            nb_bg, nb_fg, nb_lbl = "#064e3b", "#6ee7b7", "HABER: AL"
        elif nv == "UZAK_DUR" or setup.get("news_veto"):
            nb_bg, nb_fg, nb_lbl = "#881337", "#fda4af", "HABER: VETO"
        else:
            nb_bg, nb_fg, nb_lbl = "#1e293b", "#cbd5e1", f"HABER: {nv or 'NÖTR'}"
        fig.text(
            0.06, 0.024, f"  {nb_lbl}  |  {str(n_txt)[:92]}",
            color=nb_fg, fontsize=8.1, fontweight="bold", va="center",
            bbox=dict(boxstyle="round,pad=0.30", facecolor=nb_bg, edgecolor="#334155", linewidth=0.8),
        )
        fig.text(0.945, 0.024, "NasdaqBot Pro · Yatırım tavsiyesi değildir", color="#475569", fontsize=7.6, ha="right", va="center")

        plt.subplots_adjust(left=0.065, right=0.95, top=0.895, bottom=0.09)
        if not out_path:
            fd, out_path = tempfile.mkstemp(prefix=f"chart_{setup['short']}_", suffix=".png")
            os.close(fd)
        fig.savefig(out_path, dpi=150, facecolor=bg)
        plt.close(fig)
        return out_path
    except Exception as e:
        print(f"Chart render error: {e}")
        return None
        return None
