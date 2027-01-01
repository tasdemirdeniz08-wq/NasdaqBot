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


DEFAULT_GROQ_MODEL = "qwen/qwen3.8-27b"
DEFAULT_GROQ_FAST_MODEL = "openai/gpt-oss-20b"
GROQ_FALLBACK_MODELS = ("qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3-32b", "llama-3.3-70b-versatile")
GROQ_FAST_FALLBACK_MODELS = ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "qwen/qwen3-32b", "openai/gpt-oss-120b")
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


def _safe_chart_text(text):
    """DejaVu Sans fontunun çizemediği renkli emoji/non-BMP karakterleri temizler; Türkçe harfleri korur."""
    if not text:
        return ""
    out = []
    for ch in str(text):
        cp = ord(ch)
        if cp <= 0x20FF or (0x2190 <= cp <= 0x21FF) or (0x25A0 <= cp <= 0x25FF) or cp in (0x00B7, 0x2013, 0x2014, 0x2022, 0x2026, 0x2265, 0x2264):
            out.append(ch)
    return re.sub(r"\s{2,}", " ", "".join(out)).strip()


def render_setup_chart(df, setup, out_path=None):
    """
    Bloomberg / Obsidian Pro 4-Katmanlı FinTech Grafik (2027 v8):
    1) Mum + EMA20/50 Trend Bulutu + Keltner Kanalı (EMA20±2*ATR) + VWAP + Gerçek Kırılım/Destek Bantları
       + R:R Projeksiyon Kutusu + Formasyon Çağrı İşareti + 3-Başlı ML Mini Göstergeleri + Çakışmasız Fiyat Etiketleri
    2) Akıllı Hacim (1.5x+ patlamalar neon vurgulu) + MA20 + canlı RVOL etiketi
    3) Çift Momentum Paneli: RSI (14) + MACD Histogram (ikiz eksen)
    4) Çift Alt Şerit: AI Konsey Münazarası + Haber Karar Bandı (sıfır emoji-kutu hatası)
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
        date_labels = [
            idx_val.strftime("%d/%m") if hasattr(idx_val, "strftime") else str(idx_val)[:10]
            for idx_val in plot_raw.index
        ]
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
        full_h = df["high"].astype(float)
        full_l = df["low"].astype(float)
        ema20 = full_c.ewm(span=20, adjust=False).mean().tail(n).values
        ema50 = full_c.ewm(span=50, adjust=False).mean().tail(n).values
        tr_s = (full_h - full_l).combine((full_h - full_c.shift(1)).abs(), max).combine((full_l - full_c.shift(1)).abs(), max)
        atr14_arr = tr_s.rolling(14, min_periods=5).mean().bfill().tail(n).values
        kc_up = ema20 + 2.0 * atr14_arr
        kc_dn = ema20 - 2.0 * atr14_arr
        vol_ma20 = df["volume"].astype(float).rolling(20, min_periods=5).mean().bfill().tail(n).values if "volume" in df else np.zeros(n)

        delta = full_c.diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi_vals = (100 - (100 / (1 + rs))).fillna(50).tail(n).values

        ema12_s = full_c.ewm(span=12, adjust=False).mean()
        ema26_s = full_c.ewm(span=26, adjust=False).mean()
        macd_line = ema12_s - ema26_s
        macd_sig = macd_line.ewm(span=9, adjust=False).mean()
        macd_hist = (macd_line - macd_sig).fillna(0.0).tail(n).values

        # Profesyonel Koyu Obsidian Tema
        bg = "#070b13"
        panel_bg = "#0e1523"
        grid_c = "#1e293b"
        txt_c = "#f8fafc"
        muted_c = "#94a3b8"
        green = "#10b981"
        red = "#f43f5e"
        gold = "#fbbf24"
        cyan = "#38bdf8"
        purple = "#a855f7"

        fig, (ax1, ax2, ax3) = plt.subplots(
            3, 1, figsize=(13.2, 9.2),
            gridspec_kw={"height_ratios": [4.4, 1.0, 1.25], "hspace": 0.08},
            sharex=True,
        )
        fig.patch.set_facecolor(bg)
        for ax in (ax1, ax2, ax3):
            ax.set_facecolor(panel_bg)
            ax.grid(color=grid_c, linestyle="--", linewidth=0.55, alpha=0.60)
            ax.tick_params(colors=muted_c, labelsize=8.4)
            for sp in ax.spines.values():
                sp.set_color(grid_c)
                sp.set_linewidth(0.85)

        stop_p = float(setup.get("stop_loss") or 0)
        tp1_p = float(setup.get("tp1") or 0)
        tp2_p = float(setup.get("tp2") or 0)
        brk_p = float(setup.get("swing_breakout") or setup.get("breakout") or 0)
        sup_p = float(setup.get("support_1") or 0)
        vwap_p = float(setup.get("vwap") or 0)

        def _fmt_y(val):
            return f"${val:.2f}" if val >= 10 else f"${val:.3f}"

        # 1) Keltner Volatilite Kanalı + EMA20/50 Trend Bulutu
        ax1.fill_between(xs, ema20, ema50, where=(ema20 >= ema50), interpolate=True, color=green, alpha=0.10, zorder=1)
        ax1.fill_between(xs, ema20, ema50, where=(ema20 < ema50), interpolate=True, color=red, alpha=0.10, zorder=1)
        ax1.plot(xs, kc_up, color="#64748b", linestyle=":", linewidth=0.85, alpha=0.45, zorder=1)
        ax1.plot(xs, kc_dn, color="#64748b", linestyle=":", linewidth=0.85, alpha=0.45, zorder=1)

        # 2) Gerçek Kırılım (R1) ve Talep/Destek (S1) Bantları (son 25 mum)
        z_x0 = max(0, n - 25)
        if brk_p > 0:
            brk_c = green if cur_p >= brk_p else purple
            band_h = max(brk_p * 0.004, atr14_arr[-1] * 0.14)
            ax1.add_patch(patches.Rectangle((z_x0, brk_p - band_h), (n - 0.35) - z_x0, band_h * 2.0,
                                            facecolor=brk_c, edgecolor="none", alpha=0.10, zorder=2))
            ax1.plot([z_x0, n - 0.4], [brk_p, brk_p], color=brk_c, linestyle="--", linewidth=1.25, alpha=0.88, zorder=4)
            touch_idxs = [i for i in range(z_x0, n) if h[i] >= brk_p * 0.988]
            if touch_idxs:
                ax1.scatter([touch_idxs[0]], [h[touch_idxs[0]]], color=brk_c, s=30, marker="v", zorder=6)
        if sup_p > 0 and sup_p < cur_p:
            band_s = max(sup_p * 0.004, atr14_arr[-1] * 0.14)
            ax1.add_patch(patches.Rectangle((z_x0, sup_p - band_s), (n - 0.35) - z_x0, band_s * 2.0,
                                            facecolor=cyan, edgecolor="none", alpha=0.09, zorder=2))
            ax1.plot([z_x0, n - 0.4], [sup_p, sup_p], color=cyan, linestyle=":", linewidth=1.15, alpha=0.82, zorder=4)

        # 3) TradingView-Pro Risk/Ödül Projeksiyon Kutusu
        box_x0 = n - 0.35
        box_x1 = n + 5.6
        box_mid = (box_x0 + box_x1) / 2.0
        if tp1_p > cur_p:
            ax1.add_patch(patches.Rectangle((box_x0, cur_p), box_x1 - box_x0, tp1_p - cur_p,
                                            facecolor=green, edgecolor=green, linewidth=0.75, alpha=0.18, zorder=2))
            tp1_pct = (tp1_p / cur_p - 1.0) * 100.0
            rr = (tp1_p - cur_p) / max(cur_p - stop_p, 1e-6) if 0 < stop_p < cur_p else 1.6
            ax1.text(box_mid, (cur_p + tp1_p) / 2.0, f"HEDEF +{tp1_pct:.1f}%\nR:R 1:{rr:.1f}",
                     color="#6ee7b7", fontsize=8.0, fontweight="bold", ha="center", va="center",
                     bbox=dict(boxstyle="round,pad=0.25", facecolor="#064e3b", edgecolor="#10b981", linewidth=0.6, alpha=0.78), zorder=7)
        if tp2_p > tp1_p > cur_p:
            ax1.add_patch(patches.Rectangle((box_x0, tp1_p), box_x1 - box_x0, tp2_p - tp1_p,
                                            facecolor="#34d399", edgecolor="#059669", linewidth=0.55, alpha=0.09, zorder=1))
        if 0 < stop_p < cur_p:
            ax1.add_patch(patches.Rectangle((box_x0, stop_p), box_x1 - box_x0, cur_p - stop_p,
                                            facecolor=red, edgecolor=red, linewidth=0.75, alpha=0.20, zorder=2))
            st_pct = (1.0 - stop_p / cur_p) * 100.0
            ax1.text(box_mid, (cur_p + stop_p) / 2.0, f"RİSK -{st_pct:.1f}%",
                     color="#fda4af", fontsize=8.0, fontweight="bold", ha="center", va="center",
                     bbox=dict(boxstyle="round,pad=0.22", facecolor="#4c0519", edgecolor="#f43f5e", linewidth=0.6, alpha=0.80), zorder=7)

        # Mumlar (crisp wick + body)
        width = 0.64
        for i in range(n):
            col = green if c[i] >= o[i] else red
            ax1.plot([xs[i], xs[i]], [l[i], h[i]], color=col, linewidth=1.2, zorder=3)
            body_low = min(o[i], c[i])
            body_h = max(abs(c[i] - o[i]), (h[i] - l[i]) * 0.045, 1e-5)
            ax1.add_patch(patches.Rectangle((xs[i] - width / 2, body_low), width, body_h,
                                            facecolor=col, edgecolor=col, linewidth=0.4, zorder=4))

        # EMA20 / EMA50 + VWAP
        ax1.plot(xs, ema20, color=gold, linewidth=1.55, label="EMA 20", zorder=5)
        ax1.plot(xs, ema50, color=cyan, linewidth=1.55, label="EMA 50", zorder=5)
        if vwap_p > 0:
            ax1.plot([z_x0, n + 5.6], [vwap_p, vwap_p], color="#c084fc", linestyle=":", linewidth=1.35, alpha=0.92,
                     label=f"VWAP {_fmt_y(vwap_p)}", zorder=5)

        # Son mum formasyon çağrısı
        pats_clean = [_safe_chart_text(p) for p in (setup.get("candle_patterns") or []) if _safe_chart_text(p)]
        if pats_clean and n > 3:
            pat_lbl = pats_clean[0][:22]
            is_warn = ("Fitil" in pat_lbl or "Uzamış" in pat_lbl)
            p_col = "#fbbf24" if is_warn else "#34d399"
            y_anchor = h[-1] if is_warn else l[-1]
            y_off = 18 if is_warn else -22
            ax1.annotate(
                pat_lbl, xy=(xs[-1], y_anchor), xytext=(-26, y_off), textcoords="offset points",
                fontsize=7.6, fontweight="bold", color="#0f172a", ha="center",
                bbox=dict(boxstyle="round,pad=0.22", facecolor=p_col, edgecolor="none", alpha=0.92),
                arrowprops=dict(arrowstyle="->", color=p_col, lw=1.1), zorder=9,
            )

        # Y-ekseni sınırları
        y_vals = [float(np.min(l)), float(np.max(h)), cur_p]
        for lv_p in (stop_p, tp1_p, tp2_p, brk_p, sup_p):
            if lv_p > 0:
                y_vals.append(lv_p)
        y_lo = min(y_vals) * 0.982
        y_hi = max(y_vals) * 1.028
        if y_hi <= y_lo:
            y_hi = y_lo * 1.05
        ax1.set_ylim(y_lo, y_hi)

        # 4) Çakışmasız Sağ Kenar Fiyat Etiketleri
        pills = []
        if tp2_p > cur_p:
            p2 = (tp2_p / cur_p - 1.0) * 100.0
            pills.append((tp2_p, f"TP2 {_fmt_y(tp2_p)} (+%{p2:.1f})", "#059669", "#ffffff", ":"))
        if tp1_p > cur_p:
            p1 = (tp1_p / cur_p - 1.0) * 100.0
            pills.append((tp1_p, f"TP1 {_fmt_y(tp1_p)} (+%{p1:.1f})", green, "#042f2e", "--"))
        if brk_p > 0:
            b_dist = (brk_p / cur_p - 1.0) * 100.0 if cur_p > 0 else 0.0
            if cur_p >= brk_p:
                pills.append((brk_p, f"KIRILDI {_fmt_y(brk_p)}", "#0d9488", "#ffffff", "--"))
            else:
                pills.append((brk_p, f"KIRILIM {_fmt_y(brk_p)} (+%{b_dist:.1f})", purple, "#ffffff", "--"))
        pills.append((cur_p, f"ANLIK {_fmt_y(cur_p)}", "#f8fafc", "#0f172a", "-"))
        if vwap_p > 0 and abs(vwap_p - cur_p) / max(cur_p, 1e-6) > 0.012:
            pills.append((vwap_p, f"VWAP {_fmt_y(vwap_p)}", "#9333ea", "#ffffff", ":"))
        if sup_p > 0 and sup_p < cur_p and (stop_p <= 0 or abs(sup_p - stop_p) / max(cur_p, 1e-6) > 0.015):
            s_dist = (sup_p / cur_p - 1.0) * 100.0
            pills.append((sup_p, f"DESTEK {_fmt_y(sup_p)} ({s_dist:+.1f}%)", "#0284c7", "#ffffff", ":"))
        if stop_p > 0:
            r_pct = (stop_p / cur_p - 1.0) * 100.0
            pills.append((stop_p, f"STOP {_fmt_y(stop_p)} ({r_pct:+.1f}%)", red, "#ffffff", "--"))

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
            ax1.plot([box_x1, n + 6.15], [y_val, y_txt], color=bg_c, linestyle="-", linewidth=0.9, alpha=0.75, zorder=5)
            ax1.text(
                n + 6.25, y_txt, f" {label} ",
                color=fg_c, fontsize=7.6, fontweight="bold", va="center", ha="left",
                bbox=dict(boxstyle="round,pad=0.22", facecolor=bg_c, edgecolor="none", alpha=0.96),
                zorder=8,
            )

        # 5) 3-Başlı ML Mini Çubuk Göstergeleri (mum yoğunluğuna göre boş köşeye otomatik yerleşir)
        ml_dir = setup.get("ml_prob_pct")
        ml_mv = setup.get("ml_move_prob_pct")
        if ml_dir is not None or ml_mv is not None:
            left_n = max(1, min(14, n // 4))
            left_mid = float(np.mean(c[:left_n]))
            y_mid_ax = 0.5 * (y_lo + y_hi)
            gx, gw, gh = 0.012, 0.215, 0.145
            gy = 0.045 if left_mid >= y_mid_ax else 0.725
            ax1.add_patch(patches.FancyBboxPatch(
                (gx, gy), gw, gh, boxstyle="round,pad=0.008,rounding_size=0.012",
                transform=ax1.transAxes, facecolor="#0b1220", edgecolor="#334155", linewidth=0.9, alpha=0.88, zorder=10,
            ))
            rows_ml = []
            if ml_dir is not None:
                v_d = max(0.0, min(100.0, float(ml_dir)))
                rows_ml.append(("ML YÖN", v_d, green if v_d >= 54 else (gold if v_d >= 48 else red)))
            if ml_mv is not None:
                v_m = max(0.0, min(100.0, float(ml_mv)))
                rows_ml.append(("ENERJİ", v_m, cyan if v_m >= 50 else "#64748b"))
            for r_i, (r_lbl, r_val, r_col) in enumerate(rows_ml):
                ry = gy + gh - 0.045 - r_i * 0.062
                ax1.text(gx + 0.012, ry, f"{r_lbl}", transform=ax1.transAxes, color="#cbd5e1", fontsize=7.0, fontweight="bold", va="center", zorder=11)
                ax1.text(gx + gw - 0.010, ry, f"%{r_val:.0f}", transform=ax1.transAxes, color=r_col, fontsize=7.3, fontweight="bold", va="center", ha="right", zorder=11)
                bx, bw, bh = gx + 0.072, gw - 0.118, 0.022
                ax1.add_patch(patches.Rectangle((bx, ry - bh / 2), bw, bh, transform=ax1.transAxes, facecolor="#1e293b", edgecolor="none", zorder=11))
                ax1.add_patch(patches.Rectangle((bx, ry - bh / 2), bw * (r_val / 100.0), bh, transform=ax1.transAxes, facecolor=r_col, edgecolor="none", zorder=12))

        # Üst Başlık & Sağ Üst Skor/Konsey/Risk Kartı
        chg = float(setup.get("change", 0))
        chg_c = green if chg >= 0 else red
        sc = int(setup.get("score", 0))
        sc_bg = "#065f46" if sc >= 75 else ("#92400e" if sc >= 55 else "#881337")

        chips = [str(setup.get("sector", "NASDAQ"))]
        if setup.get("pead_breakout"):
            chips.append("PEAD Bilanço")
        if setup.get("orb_breakout"):
            chips.append("ORB Kırılım")
        if setup.get("rs_leader"):
            chips.append("RS Lider")
        fig.text(0.058, 0.958, f"{setup['short']}", color=txt_c, fontsize=18, fontweight="bold")
        fig.text(0.145, 0.960, " · ".join(chips[:4]), color=muted_c, fontsize=9.8, fontweight="bold")
        fig.text(
            0.058, 0.927,
            f"{_fmt_y(cur_p)}  ({chg:+.2f}%)   |   ATR: %{setup.get('atr_pct', '-')}   |   RVOL: {setup.get('vol_ratio', '-')}x   |   RS(NDX): {float(setup.get('rs_vs_ndx') or 0):+.1f}%",
            color=chg_c, fontsize=9.4, fontweight="bold",
        )

        hz = setup.get("horizons") or {}
        hz_txt = f"\nG:{hz.get('gunluk',{}).get('score','-')} · 2-3G:{hz.get('swing_2_3',{}).get('score','-')} · H:{hz.get('haftalik',{}).get('score','-')}" if hz else ""
        cv = str(setup.get("council_verdict") or "").upper()
        cc = setup.get("council_confidence")
        cv_txt = f"  |  KONSEY: {cv} %{cc}" if cv else ""
        risk_clean = _safe_chart_text(setup.get("risk_label", "")).strip()
        badge_head = f"SKOR {sc}/100{cv_txt}" + (f"  |  {risk_clean}" if risk_clean else "")
        fig.text(
            0.948, 0.943, f"{badge_head}{hz_txt}", color="#ffffff", fontsize=8.4, fontweight="bold", ha="right", va="center",
            bbox=dict(boxstyle="round,pad=0.45", facecolor=sc_bg, edgecolor="#334155", linewidth=1.0),
        )

        ax1.set_xlim(-1, n + 15.6)
        ax1.set_ylabel("Fiyat ($)", color=muted_c, fontsize=8.5)
        ax1.legend(loc="upper left", facecolor="#0b1220", edgecolor=grid_c, labelcolor=txt_c, fontsize=8.0, framealpha=0.9, ncol=3)

        # Panel 2: Akıllı Hacim (1.5x+ patlama neon vurgulu) + MA20
        vol_cols, vol_alphas = [], []
        for i in range(n):
            is_up = c[i] >= o[i]
            is_surge = (vol_ma20[i] > 0 and v[i] >= 1.5 * vol_ma20[i])
            vol_cols.append("#34d399" if (is_up and is_surge) else ("#fb7185" if (not is_up and is_surge) else (green if is_up else red)))
            vol_alphas.append(0.95 if is_surge else 0.44)
        for i in range(n):
            ax2.bar(xs[i], v[i], color=vol_cols[i], width=0.66, alpha=vol_alphas[i], zorder=2)
        if np.any(vol_ma20 > 0):
            ax2.plot(xs, vol_ma20, color=gold, linewidth=1.25, alpha=0.92, zorder=3, label="Hacim MA20")
        ax2.text(0.99, 0.84, f"RVOL {setup.get('vol_ratio', '-')}x", transform=ax2.transAxes,
                 color=gold, fontsize=7.6, fontweight="bold", ha="right", va="top",
                 bbox=dict(boxstyle="round,pad=0.20", facecolor="#0b1220", edgecolor="#334155", alpha=0.85))
        ax2.set_ylabel("Hacim", color=muted_c, fontsize=8.2)

        # Panel 3: Çift Momentum (RSI14 + MACD Histogram ikiz eksen — koyu obsidian arka plan korunur)
        ax3b = ax3.twinx()
        ax3b.set_facecolor(panel_bg)
        for sp in ax3b.spines.values():
            sp.set_color(grid_c)
            sp.set_linewidth(0.85)
        mh_cols = [green if val >= 0 else red for val in macd_hist]
        ax3b.bar(xs, macd_hist, color=mh_cols, width=0.58, alpha=0.28, zorder=1)
        ax3b.axhline(0, color="#475569", linewidth=0.7, alpha=0.5)
        m_lim = max(float(np.max(np.abs(macd_hist))) * 1.45, 0.01)
        ax3b.set_ylim(-m_lim, m_lim)
        ax3b.tick_params(colors="#64748b", labelsize=7.2)
        ax3b.spines["right"].set_color(grid_c)
        ax3b.spines["top"].set_color(grid_c)
        ax3b.set_ylabel("MACD Hist", color="#64748b", fontsize=7.6)

        ax3.plot(xs, rsi_vals, color=cyan, linewidth=1.55, zorder=4)
        ax3.axhline(70, color=red, linestyle=":", linewidth=0.9, alpha=0.75, zorder=2)
        ax3.axhline(30, color=green, linestyle=":", linewidth=0.9, alpha=0.75, zorder=2)
        ax3.fill_between(xs, rsi_vals, 70, where=(rsi_vals >= 70), color=red, alpha=0.18, zorder=2)
        ax3.fill_between(xs, rsi_vals, 30, where=(rsi_vals <= 30), color=green, alpha=0.18, zorder=2)
        ax3.set_ylim(10, 90)
        ax3.set_ylabel(f"RSI ({rsi_vals[-1]:.0f})", color=muted_c, fontsize=8.2)
        ax3.set_zorder(ax3b.get_zorder() + 1)
        ax3.patch.set_visible(False)

        tick_step = max(1, n // 8)
        tick_idxs = list(range(0, n, tick_step))
        if (n - 1) not in tick_idxs:
            tick_idxs.append(n - 1)
        ax3.set_xticks(tick_idxs)
        ax3.set_xticklabels([date_labels[idx_t] for idx_t in tick_idxs], color=muted_c, fontsize=8.0)

        # Çift Alt Şerit: Row 1 Konsey Münazarası, Row 2 Haber Kararı + Filigran
        c_bull = _safe_chart_text(setup.get("council_bull") or "")[:68]
        c_bear = _safe_chart_text(setup.get("council_bear") or "")[:68]
        if cv or c_bull or c_bear:
            cv_bg = "#052e2b" if cv == "ONAY" else "#3b0a18"
            cv_fg = "#6ee7b7" if cv == "ONAY" else "#fda4af"
            parts_c = [f"KONSEY {cv or 'INFO'}"]
            if c_bull:
                parts_c.append(f"Boğa: {c_bull}")
            if c_bear:
                parts_c.append(f"Ayı: {c_bear}")
            fig.text(
                0.058, 0.050, "  " + "  |  ".join(parts_c) + "  ",
                color=cv_fg, fontsize=7.6, fontweight="bold", va="center",
                bbox=dict(boxstyle="round,pad=0.25", facecolor=cv_bg, edgecolor="#334155", linewidth=0.75),
            )

        nv = str(setup.get("news_verdict") or "").upper()
        n_txt = _safe_chart_text(setup.get("news_reason") or setup.get("latest_news") or "Son 72 saatte öne çıkan haber yok")
        if nv == "AL":
            nb_bg, nb_fg, nb_lbl = "#064e3b", "#6ee7b7", "HABER: AL"
        elif nv == "UZAK_DUR" or setup.get("news_veto"):
            nb_bg, nb_fg, nb_lbl = "#881337", "#fda4af", "HABER: VETO"
        else:
            nb_bg, nb_fg, nb_lbl = "#1e293b", "#cbd5e1", f"HABER: {nv or 'NÖTR'}"
        fig.text(
            0.058, 0.020, f"  {nb_lbl}  |  {n_txt[:96]}  ",
            color=nb_fg, fontsize=7.9, fontweight="bold", va="center",
            bbox=dict(boxstyle="round,pad=0.26", facecolor=nb_bg, edgecolor="#334155", linewidth=0.8),
        )
        fig.text(0.948, 0.020, "NasdaqBot 2027 v8 Pro · Yatırım tavsiyesi değildir", color="#64748b", fontsize=7.6, ha="right", va="center")

        plt.subplots_adjust(left=0.058, right=0.946, top=0.896, bottom=0.105)
        if not out_path:
            fd, out_path = tempfile.mkstemp(prefix=f"chart_{setup['short']}_", suffix=".png")
            os.close(fd)
        fig.savefig(out_path, dpi=160, facecolor=bg)
        plt.close(fig)
        return out_path
    except Exception as e:
        print(f"Chart render error: {e}")
        return None


def render_portfolio_chart(dash, out_path=None):
    """
    Portföy Performans Paneli (PNG — Telegram /karne için):
    - Üst: 6 KPI kartı (Net Varlık, Getiri %, Kazanma Oranı, PF, Maks. Düşüş, Komisyon)
    - Orta: Sermaye Eğrisi (gradient dolgu + zirve yıldızı + başlangıç çizgisi)
    - Alt Sol: Underwater Drawdown % eğrisi | Alt Sağ: Son 12 kapanan işlem K/Z ($) sütun grafiği
    """
    if not isinstance(dash, dict):
        return None
    curve = dash.get("equity_curve") or []
    if len(curve) < 2:
        return None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.gridspec as gridspec
        import numpy as np
        from datetime import datetime

        vals = np.array([float(pt[1]) for pt in curve], dtype=np.float64)
        xs = np.arange(len(vals))
        labels = []
        for pt in curve:
            try:
                labels.append(datetime.fromtimestamp(float(pt[0])).strftime("%d/%m"))
            except Exception:
                labels.append(str(pt[0])[:5])
        initial = float(dash.get("initial") or vals[0] or 1000.0)
        peaks = np.maximum.accumulate(np.maximum(vals, initial))
        dd_pct = (vals / np.maximum(peaks, 1e-6) - 1.0) * 100.0
        st = dash.get("stats") or {}
        ret_pct = float(dash.get("return_pct") or ((vals[-1] / initial - 1.0) * 100.0))

        bg = "#070b13"
        panel_bg = "#0e1523"
        grid_c = "#1e293b"
        txt_c = "#f8fafc"
        muted_c = "#94a3b8"
        green = "#10b981"
        red = "#f43f5e"
        cyan = "#38bdf8"
        gold = "#fbbf24"
        eq_col = green if vals[-1] >= initial else red

        fig = plt.figure(figsize=(12.6, 7.6), facecolor=bg)
        gs = gridspec.GridSpec(2, 2, height_ratios=[2.35, 1.35], width_ratios=[1.0, 1.0], hspace=0.30, wspace=0.18)
        ax_eq = fig.add_subplot(gs[0, :])
        ax_dd = fig.add_subplot(gs[1, 0])
        ax_pn = fig.add_subplot(gs[1, 1])

        for ax in (ax_eq, ax_dd, ax_pn):
            ax.set_facecolor(panel_bg)
            ax.grid(color=grid_c, linestyle="--", linewidth=0.55, alpha=0.60)
            ax.tick_params(colors=muted_c, labelsize=8.1)
            for sp in ax.spines.values():
                sp.set_color(grid_c)
                sp.set_linewidth(0.85)

        # Header & 6 KPI Pills
        fig.text(0.055, 0.946, "NASDAQBOT 2027 v8 — PERFORMANS & RİSK KARNESİ", color=txt_c, fontsize=14.5, fontweight="bold")
        fig.text(0.945, 0.946, f"Başlangıç: ${initial:.0f}  ·  Açık: {len(dash.get('positions') or [])}  ·  Kapanan: {st.get('closed_count', 0)}",
                 color=muted_c, fontsize=9.0, ha="right", fontweight="bold")

        kpis = [
            ("NET VARLIK", f"${float(dash.get('equity') or vals[-1]):.2f}", eq_col),
            ("TOPLAM GETİRİ", f"{ret_pct:+.2f}%", eq_col),
            ("KAZANMA ORANI", f"%{st['win_rate']}" if st.get("win_rate") is not None else "-", cyan),
            ("PROFIT FACTOR", f"{st['profit_factor']}" if st.get("profit_factor") is not None else "-", gold),
            ("MAKS. DÜŞÜŞ", f"-{abs(float(st.get('max_drawdown_pct') or dd_pct.min())):.1f}%", red),
            ("KOMİSYON", f"-${float(dash.get('total_commissions_usd') or 0):.2f}", red),
        ]
        k_w = 0.142
        k_gap = 0.008
        for idx_k, (kl, kv, kc) in enumerate(kpis):
            kx = 0.055 + idx_k * (k_w + k_gap)
            fig.text(
                kx + k_w / 2.0, 0.880, f"{kl}\n{kv}", color=kc, fontsize=8.8, fontweight="bold", ha="center", va="center",
                bbox=dict(boxstyle="round,pad=0.42", facecolor="#0f172a", edgecolor="#334155", linewidth=0.9),
            )

        # Panel 1: Equity Curve
        ax_eq.axhline(initial, color="#64748b", linestyle="--", linewidth=1.0, alpha=0.85, label=f"Başlangıç ${initial:.0f}")
        ax_eq.fill_between(xs, vals, initial, where=(vals >= initial), interpolate=True, color=green, alpha=0.22)
        ax_eq.fill_between(xs, vals, initial, where=(vals < initial), interpolate=True, color=red, alpha=0.22)
        ax_eq.plot(xs, vals, color=eq_col, linewidth=2.3, zorder=4)
        peak_i = int(np.argmax(vals))
        ax_eq.scatter([peak_i], [vals[peak_i]], color=gold, s=65, marker="*", zorder=6, label=f"Zirve ${vals[peak_i]:.2f}")
        ax_eq.scatter([xs[-1]], [vals[-1]], color=eq_col, s=55, edgecolor="#ffffff", linewidth=1.2, zorder=7)
        ax_eq.set_xlim(-0.4, len(xs) + max(1.6, len(xs) * 0.10))
        ax_eq.annotate(
            f"${vals[-1]:.2f}", xy=(xs[-1], vals[-1]), xytext=(10, 0), textcoords="offset points",
            fontsize=8.6, fontweight="bold", color="#ffffff", ha="left", va="center",
            bbox=dict(boxstyle="round,pad=0.25", facecolor=eq_col, edgecolor="none"),
        )
        tick_step = max(1, len(xs) // 8)
        t_idx = list(range(0, len(xs), tick_step))
        if (len(xs) - 1) not in t_idx:
            t_idx.append(len(xs) - 1)
        ax_eq.set_xticks(t_idx)
        ax_eq.set_xticklabels([labels[i] for i in t_idx], color=muted_c, fontsize=7.9)
        ax_eq.set_ylabel("Varlık ($)", color=muted_c, fontsize=8.4)
        ax_eq.set_title("Sermaye Eğrisi", color=txt_c, fontsize=10.0, fontweight="bold", loc="left", pad=6)
        ax_eq.legend(loc="upper left", facecolor="#0b1220", edgecolor=grid_c, labelcolor=txt_c, fontsize=8.0)

        # Panel 2 Left: Underwater Drawdown %
        ax_dd.axhline(0, color="#64748b", linewidth=0.9, alpha=0.7)
        ax_dd.fill_between(xs, dd_pct, 0, color=red, alpha=0.28)
        ax_dd.plot(xs, dd_pct, color=red, linewidth=1.4)
        dd_min = float(np.min(dd_pct))
        ax_dd.set_ylim(min(dd_min * 1.25, -2.0), 0.8)
        ax_dd.set_xticks(t_idx[::max(1, len(t_idx) // 5)])
        ax_dd.set_xticklabels([labels[i] for i in t_idx[::max(1, len(t_idx) // 5)]], color=muted_c, fontsize=7.6)
        ax_dd.set_ylabel("Düşüş (%)", color=muted_c, fontsize=8.2)
        ax_dd.set_title(f"Zirveden Düşüş (Drawdown · En Dip {dd_min:.1f}%)", color=txt_c, fontsize=9.4, fontweight="bold", loc="left", pad=6)

        # Panel 2 Right: Last 12 Closed Trades P&L
        closed = list(reversed((dash.get("closed") or [])[:12]))
        if closed:
            cx = np.arange(len(closed))
            pnls = [float(tr.get("pnl_usd") or 0.0) for tr in closed]
            syms = [_safe_chart_text(str(tr.get("short") or "?").split()[0])[:6] for tr in closed]
            cols = [green if p >= 0 else red for p in pnls]
            ax_pn.axhline(0, color="#64748b", linewidth=0.9, alpha=0.8)
            ax_pn.bar(cx, pnls, color=cols, width=0.66, alpha=0.88, zorder=3)
            span = max(max(abs(p) for p in pnls), 5.0)
            ax_pn.set_ylim(-span * 1.32, span * 1.32)
            for xi, pv in zip(cx, pnls):
                ax_pn.text(xi, pv + (span * 0.07 if pv >= 0 else -span * 0.07),
                           f"{pv:+.0f}$", color="#f1f5f9", fontsize=6.9, fontweight="bold",
                           ha="center", va="bottom" if pv >= 0 else "top")
            ax_pn.set_xticks(cx)
            ax_pn.set_xticklabels(syms, color=muted_c, fontsize=7.3, rotation=28, ha="right")
        else:
            ax_pn.text(0.5, 0.5, "Henüz kapanan işlem yok", transform=ax_pn.transAxes,
                       color=muted_c, fontsize=9.5, ha="center", va="center")
            ax_pn.set_xticks([])
        ax_pn.set_ylabel("Net K/Z ($)", color=muted_c, fontsize=8.2)
        ax_pn.set_title("Son Kapanan İşlemler (K/Z)", color=txt_c, fontsize=9.4, fontweight="bold", loc="left", pad=6)

        fig.text(0.945, 0.018, "NasdaqBot 2027 v8 Pro · Sanal simülasyon, yatırım tavsiyesi değildir", color="#64748b", fontsize=7.6, ha="right")
        plt.subplots_adjust(left=0.062, right=0.945, top=0.805, bottom=0.095)

        if not out_path:
            fd, out_path = tempfile.mkstemp(prefix="portfolio_karne_", suffix=".png")
            os.close(fd)
        fig.savefig(out_path, dpi=150, facecolor=bg)
        plt.close(fig)
        return out_path
    except Exception as e:
        print(f"Portfolio chart render error: {e}")
        return None
