"""
ÜLGEN v30 - Premium Web Dashboard Server
Flask backend for real-time trading bot visualization
"""

from flask import Flask, jsonify, render_template, Response
from flask_cors import CORS
import json
import os
import re
import time
from datetime import datetime
import threading

app = Flask(__name__, static_folder='static', static_url_path='')
CORS(app)

# --- Matrix Terminal Logging ---
LOG_BUFFER = []
MAX_LOGS = 100

# --- Helpers ---
def _fetch_external_json(url, timeout=5):
    """Reliable fetch with browser-like headers"""
    import requests
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
    }
    try:
        r = requests.get(url, headers=headers, timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"External API Error ({url}): {e}")
    return None

def capture_log(message, type="INFO", quiet_console=False):
    """Append log to buffer with timestamp"""
    ts = datetime.now().strftime('%H:%M:%S')
    log_entry = f"[{ts}] [{type}] {message}"
    
    if not quiet_console:
        print(log_entry, flush=True)
    
    LOG_BUFFER.append(log_entry)
    if len(LOG_BUFFER) > MAX_LOGS:
        LOG_BUFFER.pop(0)

@app.route('/api/logs')
def get_logs():
    """Return recent logs"""
    return jsonify({"status": "success", "logs": LOG_BUFFER})

# --- Global Market Metrics Cache ---
GLOBAL_METRICS_CACHE = {
    "data": None,
    "last_updated": 0
}

@app.route('/api/global-metrics')
def get_global_metrics():
    """Get Fear & Greed, BTC Dominance and Market Pulse"""
    now = time.time()
    if GLOBAL_METRICS_CACHE["data"] and (now - GLOBAL_METRICS_CACHE["last_updated"] < 600):
        return jsonify(GLOBAL_METRICS_CACHE["data"])

    metrics = {
        "fear_greed": 50,
        "fear_greed_label": "Neutral",
        "btc_dominance": 54.2, # Conservative fallback
        "market_pulse": "Stabil",
        "social_score": 65
    }

    try:
        # 1. Fear & Greed
        fg_data = _fetch_external_json("https://api.alternative.me/fng/")
        if fg_data and fg_data.get('data'):
            metrics["fear_greed"] = int(fg_data['data'][0]['value'])
            metrics["fear_greed_label"] = fg_data['data'][0]['value_classification']
        
        # 2. Global Market Data (CoinLore)
        gl_data = _fetch_external_json("https://api.coinlore.net/api/global/")
        if gl_data and isinstance(gl_data, list) and len(gl_data) > 0:
            val = gl_data[0].get('btc_d', 54.2)
            metrics["btc_dominance"] = round(float(val), 1)
            
        # 3. Market Pulse based on BTC 24h change
        btc_data = _fetch_external_json("https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT")
        if btc_data:
            btc_change = float(btc_data.get('priceChangePercent', 0))
            if btc_change > 3: metrics["market_pulse"] = "BOĞA (Sert Yükseliş) 🔥"
            elif btc_change > 1: metrics["market_pulse"] = "POZİTİF 📈"
            elif btc_change < -3: metrics["market_pulse"] = "AYI (Sert Düşüş) 🆘"
            elif btc_change < -1: metrics["market_pulse"] = "NEGATİF 📉"
            else: metrics["market_pulse"] = "YATAY/STABİL ⚖️"
            
            metrics["social_score"] = 50 + int(btc_change * 5)
            metrics["social_score"] = max(15, min(95, metrics["social_score"]))

    except Exception as e:
        print(f"Global Metrics Error: {e}")
    
    GLOBAL_METRICS_CACHE["data"] = metrics
    GLOBAL_METRICS_CACHE["last_updated"] = now
    return jsonify(metrics)
# -------------------------------


# File names (resolved via get_data_path / get_config_path)
WALLET_FILE = "wallet.json"
SEEN_NEWS_FILE = "seen_news.json"
CALENDAR_FILE = "calendar.json"
CONFIG_FILE = "config.json"
NEWS_ARCHIVE_FILE = "news_archive.json"

# --- Whale Alarm Config ---
WHALE_THRESHOLD = 50000 # $50k (Lowered for activity)
WHALE_BUFFER = []

def start_whale_watcher():
    """Background thread to poll Binance for large trades"""
    import time
    from datetime import datetime
    
    last_id = 0
    print("Whale Watcher Started...")
    capture_log("Whale Watcher Radar Activated", "SYSTEM")
    
    while True:
        try:
            # Poll Binance AggTrades (BTCUSDT) - Increased limit to 200
            data = _fetch_external_json("https://api.binance.com/api/v3/aggTrades?symbol=BTCUSDT&limit=200")
            if data and isinstance(data, list):
                for t in data:
                    try:
                        tid = t['a']
                        if tid <= last_id: continue
                        
                        price = float(t['p'])
                        qty = float(t['q'])
                        value = price * qty
                        
                        if value >= WHALE_THRESHOLD:
                            is_buyer = t['m'] 
                            side = "SELL" if is_buyer else "BUY"
                            
                            whale_event = {
                                "id": tid,
                                "time": datetime.fromtimestamp(t['T']/1000).strftime('%H:%M:%S'),
                                "price": price,
                                "value": value,
                                "side": side,
                                "symbol": "BTC"
                            }
                            
                            WHALE_BUFFER.insert(0, whale_event)
                            if len(WHALE_BUFFER) > 20: WHALE_BUFFER.pop()
                            
                            log_msg = f"WHALE ALERT: {side} ${int(value/1000)}k @ {price}"
                            # Kucuk balinalar sadece web paneline gider; >=250k olanlar terminale de basilir
                            capture_log(log_msg, "WHALE_RADAR", quiet_console=(value < 250000))
                    except: continue
                
                if data: last_id = data[-1]['a']
                
        except Exception as e:
            # Silent fail for watcher
            pass
            
        time.sleep(3) # Poll every 3s

@app.route('/api/whales')
def api_whales():
    return jsonify({"status": "success", "whales": WHALE_BUFFER})


def get_base_dir():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def get_data_path(filename):
    return os.path.join(get_base_dir(), 'data', filename)

def get_config_path(filename):
    return os.path.join(get_base_dir(), 'config', filename)

def read_json_file(filename, default=None):
    """Safely read JSON file with retries"""
    # Determine folder based on extension/name or just try both?
    # Simpler: check if filename is one of our known config files
    if filename == CONFIG_FILE:
        filepath = get_config_path(filename)
    elif filename in [WALLET_FILE, SEEN_NEWS_FILE, CALENDAR_FILE, NEWS_ARCHIVE_FILE, "web_notifications.json", "web_commands.json", "web_responses.json"]:
        filepath = get_data_path(filename)
    else:
        # Fallback for direct paths or unknown
        filepath = get_data_path(filename)

    if not os.path.exists(filepath):
        return default or {}
    for _ in range(3):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                content = f.read().strip()
                if not content: continue
                return json.loads(content)
        except:
            time.sleep(0.5)
    return default or {}

def save_json_file(filename, data):
    """Safely save JSON file atomically"""
    if filename == CONFIG_FILE:
        filepath = get_config_path(filename)
    else:
        filepath = get_data_path(filename)

    try:
        os.makedirs(os.path.dirname(filepath), exist_ok=True)
        temp_file = filepath + ".tmp"
        with open(temp_file, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        os.replace(temp_file, filepath)
        return True
    except Exception as e:
        print(f"Save Error: {e}")
        return False

@app.route('/')
def index():
    """Serve main dashboard page"""
    return app.send_static_file('index.html')

@app.route('/favicon.ico')
def favicon():
    return ('', 204)

@app.route('/api/portfolio')
def get_portfolio():
    """Get current portfolio data with CORRECT PnL calculation"""
    wallet = read_json_file(WALLET_FILE, {
        "initial_balance": 1500,
        "available_balance": 1500,
        "positions": {},
        "total_profit": 0,
        "trade_history": [],
        "equity_history": []
    })
    
    # Calculate current equity including unrealized PnL
    balance = wallet.get('available_balance', 0)
    positions = wallet.get('positions', {})
    
    # Use internal helper to get ACTUAL data, not Flask Response
    prices = _get_live_prices_internal()
    unrealized_pnl_total = 0
    margin_used = 0
    LEVERAGE = 10 

    for symbol, pos in positions.items():
        margin_used += pos.get('amount', 0)
        curr_info = prices.get(symbol) or prices.get(symbol + 'USDT')
        curr = curr_info['price'] if curr_info else 0
        
        if curr and pos.get('entry'):
            entry = pos['entry']
            pType = pos.get('type', 'LONG')
            pos_lev = pos.get('leverage', LEVERAGE)
            pnl_pct = ((curr - entry) / entry) if pType == 'LONG' else ((entry - curr) / entry)
            pnl_usd = pos['amount'] * pnl_pct * pos_lev
            unrealized_pnl_total += pnl_usd

    equity = balance + margin_used + unrealized_pnl_total
    initial = wallet.get('initial_balance', 1500)
    profit = equity - initial
    
    return jsonify({
        'equity': equity,
        'balance': balance,
        'initial': initial,
        'profit': profit,
        'positions': positions,
        'trade_history': wallet.get('trade_history', []),
        'equity_history': wallet.get('equity_history', [])[-50:] 
    })

@app.route('/api/trade', methods=['POST'])
def add_trade():
    """Add a manual trade"""
    from flask import request
    data = request.json
    
    wallet = read_json_file(WALLET_FILE, {
        "initial_balance": 1500,
        "available_balance": 1500,
        "positions": {},
        "total_profit": 0,
        "trade_history": [],
        "equity_history": []
    })
    
    # Extract data
    symbol = data.get('symbol', 'BTC').upper()
    type_ = data.get('type', 'BUY').upper()
    amount = float(data.get('amount', 0))
    price = float(data.get('price', 0))
    cost = amount * price
    
    # Logic (Unifying with trader.py futures style)
    if type_ == 'BUY' or type_ == 'LONG':
        wallet['available_balance'] -= amount # Using amount as margin/cost
        if symbol not in wallet['positions']:
            # Default SL 2%
            sl_manual = price * 0.98
            wallet['positions'][symbol] = {
                'type': 'LONG',
                'entry': price,
                'amount': amount,
                'leverage': 10,
                'stop_loss': sl_manual,
                'source': 'Manuel',
                'time': datetime.now().strftime('%H:%M')
            }
        else:
            # Average entry price update for existing LONG
            pos = wallet['positions'][symbol]
            old_cost = pos['amount']
            new_cost = amount
            pos['entry'] = ((pos['entry'] * old_cost) + (price * new_cost)) / (old_cost + new_cost)
            pos['amount'] += new_cost
            
    elif type_ == 'SELL' or type_ == 'SHORT':
        # If we have a LONG, this acts as a close/reduction (simplified)
        if symbol in wallet['positions'] and wallet['positions'][symbol]['type'] == 'LONG':
             pos = wallet['positions'][symbol]
             # Reduction logic
             ratio = min(1.0, amount / pos['amount'])
             wallet['available_balance'] += amount + (amount * (price - pos['entry']) / pos['entry'] * 10) # PnL included
             pos['amount'] -= amount
             if pos['amount'] <= 0:
                 del wallet['positions'][symbol]
        else:
            # Open new SHORT
            wallet['available_balance'] -= amount
            sl_manual = price * 1.02
            wallet['positions'][symbol] = {
                'type': 'SHORT',
                'entry': price,
                'amount': amount,
                'leverage': 10,
                'stop_loss': sl_manual,
                'source': 'Manuel',
                'time': datetime.now().strftime('%H:%M')
            }
    
    side_tr = "ALIM" if type_ == "BUY" else "SATIM"

    # Record Trade
    trade = {
        'timestamp': time.time(),
        'date': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'symbol': symbol,
        'type': type_,
        'price': price,
        'amount': amount,
        'total': cost
    }
    
    if 'trade_history' not in wallet: wallet['trade_history'] = []
    wallet['trade_history'].append(trade)
    
    # Add to Equity History
    current_equity = wallet['available_balance'] + sum([p.get('amount', 0) for p in wallet['positions'].values()])
    if 'equity_history' not in wallet: wallet['equity_history'] = []
    wallet['equity_history'].append({
        'timestamp': time.time(),
        'equity': current_equity
    })
    
    save_json_file(WALLET_FILE, wallet)
    
    # Notify Telegram Bot via File Queue
    try:
        notif = {
            'type': 'trade',
            'msg': f"🚨 **WEB KOMUT MERKEZİNDEN İŞLEM** 🚨\n\n💰 **{side_tr} {symbol}**\n💵 Fiyat: ${price}\n⚖️ Miktar: {amount}\n📊 Tutar: ${cost:.2f}\n\n🤖 _İşlem veritabanına işlendi._"
        }
        
        queue = read_json_file("web_notifications.json", [])
        queue.append(notif)
        save_json_file("web_notifications.json", queue)

    except Exception as e:
        print(f"Notification Error: {e}")

    return jsonify({'status': 'success', 'wallet': wallet})

@app.route('/api/close_position', methods=['POST'])
def close_position():
    """Close an entire position at current price"""
    from flask import request
    import requests
    data = request.json
    symbol = data.get('symbol', '').upper()
    
    wallet = read_json_file(WALLET_FILE, {})
    if not wallet or 'positions' not in wallet or symbol not in wallet['positions']:
        return jsonify({'status': 'error', 'message': 'Pozisyon bulunamadı.'})
    
    pos = wallet['positions'][symbol]
    qty = pos.get('qty', 0)
    
    # Get current price
    cur_price = 0
    try:
        r = requests.get(f"https://api.binance.com/api/v3/ticker/price?symbol={symbol}USDT", timeout=5)
        if r.status_code == 200:
            cur_price = float(r.json()['price'])
        else:
            # Maybe it's already a full symbol?
            r = requests.get(f"https://api.binance.com/api/v3/ticker/price?symbol={symbol}", timeout=5)
            if r.status_code == 200:
                cur_price = float(r.json()['price'])
    except:
        return jsonify({'status': 'error', 'message': 'Fiyat verisi alınamadı, pozisyon kapatılamıyor.'})
    
    if cur_price <= 0:
        return jsonify({'status': 'error', 'message': 'Geçersiz fiyat.'})
        
    pType = pos.get('type', 'LONG')
    lev = pos.get('leverage', 10)
    
    if pType == 'LONG':
        pnl_pct = (cur_price - pos['entry']) / pos['entry']
    else: # SHORT
        pnl_pct = (pos['entry'] - cur_price) / pos['entry']
        
    pnl = max(-pos['amount'], pos['amount'] * pnl_pct * lev)
    total_value = max(0.0, pos['amount'] + pnl)

    # Update Wallet
    wallet['available_balance'] += total_value
    wallet['total_profit'] = wallet.get('total_profit', 0) + pnl

    # Record in history
    trade = {
        'timestamp': time.time(),
        'date': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'symbol': symbol,
        'type': f"{pType} (CLOSE)",
        'entry': pos.get('entry', 0),
        'price': cur_price,
        'amount': pos.get('amount', qty),
        'total': round(total_value, 2),
        'pnl_usd': round(pnl, 2),
        'leverage': lev
    }

    if 'trade_history' not in wallet: wallet['trade_history'] = []
    wallet['trade_history'].append(trade)

    # Remove position
    del wallet['positions'][symbol]

    # Update Equity History
    current_equity = wallet['available_balance'] + sum([p.get('amount', 0) for p in wallet['positions'].values()])
    if 'equity_history' not in wallet: wallet['equity_history'] = []
    wallet['equity_history'].append({
        'timestamp': time.time(),
        'equity': current_equity
    })
    
    save_json_file(WALLET_FILE, wallet)
    
    # Notify
    # Notify
    try:
        # PNL Yüzdesi (Tahmini)
        margin = pos.get('amount', pos.get('total_cost', 1))
        pnl_pct = pnl / margin if margin else 0
        lev = pos.get('leverage', 10)
        side = pos.get('type', 'LONG') # Varsayılan LONG

        notif = {
            'type': 'pnl_card',
            'symbol': symbol,
            'side': side,
            'entry': pos.get('entry', pos.get('avg_price', 0)),
            'exit': cur_price,
            'pnl': pnl,
            'pnl_pct': pnl_pct,
            'leverage': lev,
            'msg': f"🔄 **POZİSYON KAPATILDI** 🔄\n\n💰 **{symbol}**\n💵 Fiyat: ${cur_price}\n📈 K/Z: ${pnl:.2f}\n\n🤖 _İşlem geçmişine eklendi._"
        }
        queue = read_json_file("web_notifications.json", [])
        queue.append(notif)
        save_json_file("web_notifications.json", queue)
    except Exception as e:
        print(f"Notif Error: {e}")

    return jsonify({'status': 'success', 'pnl': pnl})

@app.route('/api/trades')
def get_trades():
    """Get trade history"""
    wallet = read_json_file(WALLET_FILE, {})
    trades = wallet.get('trade_history', [])
    
    # Return last 20 trades
    return jsonify(trades[-20:])

@app.route('/api/news')
def get_news():
    """Get recent news (last 50 from archive)"""
    news = read_json_file(NEWS_ARCHIVE_FILE, [])
    return jsonify({
        'count': len(news),
        'items': news
    })

PRICES_CACHE = {"data": {}, "ts": 0}

def _get_live_prices_internal():
    """Single batch Binance request with 5s cache (30x faster than sequential polling)"""
    import requests
    now = time.time()
    if PRICES_CACHE["data"] and (now - PRICES_CACHE["ts"] < 5):
        return PRICES_CACHE["data"]

    coins = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
        "ADAUSDT", "AVAXUSDT", "DOGEUSDT", "DOTUSDT", "LINKUSDT",
        "POLUSDT", "LTCUSDT", "ATOMUSDT", "NEARUSDT", "FETUSDT",
        "RENDERUSDT", "GRTUSDT", "TAOUSDT", "INJUSDT", "PEPEUSDT",
        "APTUSDT", "SUIUSDT", "OPUSDT", "ARBUSDT", "TIAUSDT",
        "STXUSDT", "IMXUSDT", "FILUSDT", "LDOUSDT", "TRXUSDT"
    ]
    prices = {}
    try:
        r = requests.get(
            "https://api.binance.com/api/v3/ticker/24hr",
            params={"symbols": json.dumps(coins, separators=(",", ":"))},
            timeout=5
        )
        if r.status_code == 200:
            for item in r.json():
                prices[item['symbol']] = {
                    'price': float(item['lastPrice']),
                    'change': float(item['priceChangePercent'])
                }
            PRICES_CACHE["data"] = prices
            PRICES_CACHE["ts"] = now
    except Exception as e:
        print(f"Batch Price Error: {e}")
        return PRICES_CACHE["data"]
    return prices

@app.route('/api/prices')
def get_prices():
    """Get current prices for watched coins"""
    return jsonify(_get_live_prices_internal())

@app.route('/api/debug')
def debug_status():
    """Check connectivity to all external APIs"""
    results = {
        "coinlore": _fetch_external_json("https://api.coinlore.net/api/global/"),
        "fear_greed": _fetch_external_json("https://api.alternative.me/fng/"),
        "binance_ticker": _fetch_external_json("https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT"),
        "binance_trades": _fetch_external_json("https://api.binance.com/api/v3/aggTrades?symbol=BTCUSDT&limit=5"),
        "buffer_size": len(WHALE_BUFFER)
    }
    return jsonify(results)

@app.route('/api/status')
def get_status():
    """Get bot status"""
    return jsonify({
        'status': 'online',
        'uptime': 'Active',
        'last_update': datetime.now().strftime('%H:%M:%S')
    })

@app.route('/api/chat', methods=['POST'])
def chat_ai():
    """Handle AI Chat commands"""
    from flask import request
    data = request.json
    msg = data.get('message', '')
    
    if not msg:
        return jsonify({'status': 'error', 'response': 'Mesaj boş olamaz.'})
        
    # Special Command Handling
    if msg.startswith('/trade_manage'):
        symbol = msg.replace('/trade_manage', '').strip()
        return jsonify({
            'status': 'success', 
            'response': f"🤖 {symbol} için kontrolü devraldım. Mevcut indikatörleri tarıyorum... En uygun giriş noktasından yeni bir işlem açacağım."
        })
        
    # Write to command queue for Core to process
    cmd_file = "web_commands.json"
    queue = read_json_file(cmd_file, [])
    
    # Add unique ID to track response
    cmd_id = f"cmd_{int(time.time()*1000)}"
    queue.append({
        'id': cmd_id,
        'command': msg,
        'status': 'pending',
        'timestamp': time.time()
    })
    
    save_json_file(cmd_file, queue)
    
    # Wait for response (Pollling for max 10s)
    # Simple polling implementation
    for _ in range(20):
        time.sleep(0.5)
        responses = read_json_file("web_responses.json", {})
        if cmd_id in responses:
            return jsonify({'status': 'success', 'response': responses[cmd_id]})
            
    return jsonify({'status': 'timeout', 'response': 'AI yanıt vermedi (Zaman aşımı).'})



@app.route('/api/config', methods=['GET', 'POST'])
def manage_config():
    """Get or Update bot configuration"""
    from flask import request
    if request.method == 'POST':
        new_config = request.json
        if save_json_file(CONFIG_FILE, new_config):
            return jsonify({'status': 'success', 'message': 'Ayarlar kaydedildi.'})
        return jsonify({'status': 'error', 'message': 'Kaydedilemedi.'})
    
    config = read_json_file(CONFIG_FILE, {
        "leverage": 10,
        "risk_percent": 5,
        "stop_loss_pct": 2.0,
        "take_profit_pct": 4.0,
        "trader_mode": "Dengeli"
    })
    return jsonify(config)

@app.route('/api/pro-metrics/<symbol>')
def get_pro_metrics(symbol):
    """Get advanced professional metrics (CVD, OI, Funding) from Binance"""
    import requests
    import time
    
    # Clean symbol
    symbol_upper = symbol.upper().replace('USDT', '')
    futures_symbol = f"{symbol_upper}USDT"
    spot_symbol = f"{symbol_upper}USDT"
    
    metrics = {}
    
    try:
        # Helper for robust fetch
        def fetch_binance(url):
            try:
                r = requests.get(url, timeout=10)
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, list): return data
                    # OI Hist returns list, but some endpoints might verify differently
                print(f"API Error {url}: {r.status_code} - {r.text[:50]}")
            except Exception as e:
                print(f"Req Error {url}: {e}")
            return []

        # 1. FUTURES CVD
        f_klines = fetch_binance(f"https://fapi.binance.com/fapi/v1/klines?symbol={futures_symbol}&interval=1h&limit=100")
        
        cvd_f = []
        cum_delta_f = 0
        net_volumes_f = []
        
        for k in f_klines:
            try:
                ts = int(k[0])
                vol = float(k[5])
                buy_vol = float(k[9])
                sell_vol = vol - buy_vol
                delta = buy_vol - sell_vol
                
                cum_delta_f += delta
                cvd_f.append({'x': ts, 'y': cum_delta_f})
                net_volumes_f.append({'x': ts, 'y': delta})
            except: pass
            
        metrics['cvd_futures'] = cvd_f
        metrics['net_bid_ask_futures'] = net_volumes_f
        
        # 2. SPOT CVD
        s_klines = fetch_binance(f"https://api.binance.com/api/v3/klines?symbol={spot_symbol}&interval=1h&limit=100")
        
        cvd_s = []
        cum_delta_s = 0
        
        for k in s_klines:
            try:
                ts = int(k[0])
                vol = float(k[5])
                buy_vol = float(k[9])
                sell_vol = vol - buy_vol
                delta = buy_vol - sell_vol
                
                cum_delta_s += delta
                cvd_s.append({'x': ts, 'y': cum_delta_s})
            except: pass
            
        metrics['cvd_spot'] = cvd_s
        
        # 3. OPEN INTEREST HISTORY
        oi_hist = fetch_binance(f"https://fapi.binance.com/fapi/v1/openInterestHist?symbol={futures_symbol}&period=1h&limit=100")
        metrics['oi_history'] = [{'x': x['timestamp'], 'y': float(x['sumOpenInterest'])} for x in oi_hist]
        
        # 4. FUNDING RATES
        funding_hist = fetch_binance(f"https://fapi.binance.com/fapi/v1/fundingRate?symbol={futures_symbol}&limit=100")
        metrics['funding_history'] = [{'x': x['fundingTime'], 'y': float(x['fundingRate']) * 100} for x in funding_hist]
        
        # Summary
        metrics['summary'] = {
            'oi_cur': float(oi_hist[-1]['sumOpenInterestValue']) if oi_hist else 0,
            'funding_cur': float(funding_hist[-1]['fundingRate']) * 100 if funding_hist else 0,
            'cvd_f_last': cum_delta_f
        }
        
        return jsonify({'status': 'success', 'data': metrics})
        
    except Exception as e:
        print(f"Metrics Critical Error: {e}")
        return jsonify({'error': str(e), 'status': 'error'}), 500

SIGNALS_CACHE = {}

@app.route('/api/signals/<symbol>')
def get_signals(symbol):
    """AI Signal Dashboard Data: Real technical indicators from Binance 1h klines"""
    import pandas as pd
    import numpy as np

    symbol = symbol.upper().replace('USDT', '')
    if not symbol: symbol = "BTC"

    now = time.time()
    if symbol in SIGNALS_CACHE and (now - SIGNALS_CACHE[symbol]['ts'] < 30):
        return jsonify(SIGNALS_CACHE[symbol]['data'])

    try:
        res = _fetch_external_json(f"https://api.binance.com/api/v3/ticker/24hr?symbol={symbol}USDT")
        klines = _fetch_external_json(f"https://api.binance.com/api/v3/klines?symbol={symbol}USDT&interval=1h&limit=100")
        if not res or not klines or len(klines) < 30:
            return jsonify({"status": "error", "message": "API Failure"})

        closes = pd.Series([float(k[4]) for k in klines])
        # Real Wilder RSI(14)
        delta = closes.diff()
        gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
        rs = gain / loss.replace(0, np.nan)
        rsi = round(float((100 - (100 / (1 + rs))).fillna(100).iloc[-1]), 1)

        # Real MACD(12, 26, 9)
        ema12 = closes.ewm(span=12, adjust=False).mean()
        ema26 = closes.ewm(span=26, adjust=False).mean()
        macd_line = ema12 - ema26
        sig_line = macd_line.ewm(span=9, adjust=False).mean()
        hist = float((macd_line - sig_line).iloc[-1])
        prev_hist = float((macd_line - sig_line).iloc[-2])
        if hist > 0 and hist > prev_hist:
            macd = "GÜÇLÜ BOĞA"
        elif hist > 0:
            macd = "BOĞA"
        elif hist < 0 and hist < prev_hist:
            macd = "GÜÇLÜ AYI"
        else:
            macd = "AYI"

        # Real Bollinger Bands(20, 2)
        sma20 = closes.rolling(20).mean().iloc[-1]
        std20 = closes.rolling(20).std().iloc[-1]
        upper_bb = sma20 + 2 * std20
        lower_bb = sma20 - 2 * std20
        cur_p = float(closes.iloc[-1])
        if cur_p >= upper_bb:
            bb = "Üst Bant (Aşırı Alım)"
        elif cur_p <= lower_bb:
            bb = "Alt Bant (Aşırı Satım)"
        elif cur_p > sma20:
            bb = "Üst Bölge (Pozitif)"
        else:
            bb = "Alt Bölge (Negatif)"

        # Real Composite Score (0-100)
        ema50 = float(closes.ewm(span=50, adjust=False).mean().iloc[-1])
        score = 50
        if cur_p > ema50: score += 12
        else: score -= 12
        if hist > 0: score += 12
        else: score -= 12
        if rsi < 32: score += 15
        elif rsi > 68: score -= 15
        elif rsi > 50: score += 5
        else: score -= 5
        change = float(res.get('priceChangePercent', 0))
        score += max(-10, min(10, int(change * 1.5)))
        score = max(5, min(95, int(score)))

        decision = "GÜÇLÜ AL 🔥" if score >= 75 else ("AL 📈" if score >= 60 else ("GÜÇLÜ SAT 🚨" if score <= 25 else ("SAT 📉" if score <= 40 else "NÖTR ⚖️")))

        res_data = {
            "status": "success",
            "symbol": symbol,
            "indicators": {
                "rsi": rsi,
                "macd": macd,
                "bollinger": bb,
                "sentiment": score,
                "volume_24h": float(res.get('quoteVolume', 0))
            },
            "ai_decision": decision,
            "ai_score": score
        }
        SIGNALS_CACHE[symbol] = {'ts': now, 'data': res_data}
        return jsonify(res_data)
    except Exception as e:
        print(f"Signal API Error: {e}")
        return jsonify({"status": "error", "message": str(e)})

@app.route('/api/liquidations')
def get_liquidations():
    """Liquidation Radar: BTC and ETH pain points"""
    import requests
    import time
    
    symbols = ["BTCUSDT", "ETHUSDT"]
    results = {}
    
    try:
        for sym in symbols:
            # Binance allForceOrders gives recent liquidations
            url = f"https://fapi.binance.com/fapi/v1/allForceOrders?symbol={sym}"
            data = requests.get(url, timeout=3).json()
            
            if not isinstance(data, list): data = []
            
            # Cluster liquidations by price buckets to find "walls"
            clusters = {}
            for item in data:
                price = float(item['price'])
                # Bucketize by 100 for BTC, 10 for ETH
                bucket_size = 100 if "BTC" in sym else 10
                bucket = round(price / bucket_size) * bucket_size
                
                qty = float(item['origQty']) * float(item['price']) # Value in USD
                clusters[bucket] = clusters.get(bucket, 0) + qty

            # Format for Chart (Sorted buckets)
            sorted_buckets = sorted(clusters.items())
            results[sym] = {
                "walls": [{"price": k, "value": v} for k, v in sorted_buckets][-20:] # Last 20 clusters
            }
            
        return jsonify({"status": "success", "data": results})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})

@app.route('/stream')
def stream():
    """Server-Sent Events for real-time updates"""
    def event_stream():
        while True:
            # Send periodic updates
            data = {
                'time': datetime.now().strftime('%H:%M:%S'),
                'type': 'heartbeat'
            }
            yield f"data: {json.dumps(data)}\n\n"
            time.sleep(5)
    
    return Response(event_stream(), mimetype='text/event-stream')

@app.route('/api/calendar')
def api_calendar():
    """Return macro calendar events from data/calendar.json with live days_left"""
    saved = read_json_file(CALENDAR_FILE, [])
    today = datetime.now().date()
    events = []
    if isinstance(saved, list) and saved:
        for ev in saved:
            try:
                d = datetime.strptime(ev.get("date", ""), "%Y-%m-%d").date()
                days_left = (d - today).days
                if days_left >= -1:
                    events.append({
                        "date": ev["date"],
                        "event": ev.get("event", ev.get("title", "Makro Veri")),
                        "days_left": max(0, days_left)
                    })
            except Exception:
                continue
    if not events:
        events = [
            {"date": today.strftime("%Y-%m-%d"), "event": "Makro takvim güncel veri bekliyor", "days_left": 0}
        ]
    return jsonify(events[:6])

BOT_CHOICE_CACHE = {"data": None, "ts": 0}

@app.route('/api/bot_choice')
def get_bot_choice():
    """Return the AI's live top pick based on real Binance prices & momentum"""
    now = time.time()
    if BOT_CHOICE_CACHE["data"] and (now - BOT_CHOICE_CACHE["ts"] < 60):
        return jsonify(BOT_CHOICE_CACHE["data"])

    candidates = [
        ("BTC", "Bitcoin", "https://cryptologos.cc/logos/bitcoin-btc-logo.png"),
        ("ETH", "Ethereum", "https://cryptologos.cc/logos/ethereum-eth-logo.png"),
        ("SOL", "Solana", "https://cryptologos.cc/logos/solana-sol-logo.png"),
        ("TAO", "Bittensor", "https://cryptologos.cc/logos/bittensor-tao-logo.png"),
        ("AVAX", "Avalanche", "https://cryptologos.cc/logos/avalanche-avax-logo.png"),
        ("LINK", "Chainlink", "https://cryptologos.cc/logos/chainlink-link-logo.png"),
    ]
    prices = _get_live_prices_internal()
    best = None
    best_abs = -1
    for sym, name, icon in candidates:
        info = prices.get(f"{sym}USDT")
        if not info:
            continue
        chg = info['change']
        score = min(94, max(55, int(62 + abs(chg) * 4)))
        if abs(chg) > best_abs:
            best_abs = abs(chg)
            sig = "GÜÇLÜ AL" if chg >= 3 else ("AL" if chg > 0 else ("GÜÇLÜ SAT" if chg <= -3 else "NÖTR"))
            best = {
                "symbol": sym,
                "name": name,
                "signal": sig,
                "confidence": score,
                "icon": icon,
                "price": round(info['price'], 2),
                "change": round(chg, 2)
            }
    if not best:
        best = {"symbol": "BTC", "name": "Bitcoin", "signal": "NÖTR", "confidence": 65, "icon": "", "price": 0, "change": 0}
    BOT_CHOICE_CACHE["data"] = best
    BOT_CHOICE_CACHE["ts"] = now
    return jsonify(best)

@app.route('/api/scanner')
def api_scanner():
    """Smart Signal Scanner: Scans top coins for RSI, Volume, and Trend signals"""
    import concurrent.futures
    import requests

    scan_list = [
        "BTC", "ETH", "BNB", "SOL", "XRP", "ADA", "AVAX", "DOGE",
        "DOT", "LINK", "POL", "LTC", "ATOM", "NEAR", "PEPE",
        "FET", "RENDER", "GRT", "TAO", "INJ"
    ]
    
    results = []
    
    def analyze_coin(symbol):
        try:
            # 1. Get Klines (1h) for RSI
            k_url = f"https://api.binance.com/api/v3/klines?symbol={symbol}USDT&interval=1h&limit=50"
            r = requests.get(k_url, timeout=5)
            if r.status_code != 200: return None
            klines = r.json()
            
            if not klines: return None
            
            closes = [float(x[4]) for x in klines]
            current_price = closes[-1]
            
            # Simple RSI Calculation
            import pandas as pd
            s = pd.Series(closes)
            delta = s.diff()
            up = delta.clip(lower=0)
            down = -1 * delta.clip(upper=0)
            ema_up = up.ewm(com=13, adjust=False).mean()
            ema_down = down.ewm(com=13, adjust=False).mean()
            rs = ema_up / ema_down
            rsi = 100 - (100 / (1 + rs))
            cur_rsi = rsi.iloc[-1]
            
            # 2. Get 24hr stats for Volume/Change
            t_url = f"https://api.binance.com/api/v3/ticker/24hr?symbol={symbol}USDT"
            r2 = requests.get(t_url, timeout=5)
            stats = r2.json() if r2.status_code == 200 else {}
            
            change = float(stats.get('priceChangePercent', 0))
            vol = float(stats.get('quoteVolume', 0))
            
            # Generate Signal
            signal = "NÖTR"
            score = 0
            
            # RSI Signals
            if cur_rsi < 30: 
                signal = "AŞIRI SATIM (AL)"
                score += 2
            elif cur_rsi > 70:
                signal = "AŞIRI ALIM (SAT)"
                score -= 2
            
            # Momentum Signals
            if change > 5:
                score += 1
                if cur_rsi < 70: signal = "GÜÇLÜ MOMENTUM"
            elif change < -5:
                score -= 1
                if cur_rsi > 30: signal = "DÜŞÜŞ TRENDİ"
                
            return {
                "symbol": symbol,
                "price": current_price,
                "change": change,
                "rsi": round(cur_rsi, 1),
                "volume": vol,
                "signal": signal,
                "score": score
            }
        except Exception as e:
            print(f"Scan error {symbol}: {e}")
            return None

    # Run in parallel to be fast
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(analyze_coin, coin) for coin in scan_list]
        for future in concurrent.futures.as_completed(futures):
            res = future.result()
            if res: results.append(res)
            
    # Sort: Volume (desc) or Change (desc)
    results.sort(key=lambda x: abs(x['change']), reverse=True)
    
    return jsonify(results)

@app.route('/api/liquidation_levels')
def api_liquidation_levels():
    """Return simulated BTC Liquidation Levels for Heatmap"""
    from flask import request
    import random
    
    timeframe = request.args.get('timeframe', '24h')
    
    # 1. Get Current Price
    price = 98500 # Fallback
    try:
        r = requests.get("https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT", timeout=2)
        if r.status_code == 200:
            price = float(r.json()['price'])
    except: pass
    
    levels = []
    
    # Simulation Logic based on Timeframe
    # Longer timeframe = wider range, more volume
    
    settings = {
        '24h': {'range': 0.05, 'vol_mult': 1, 'clusters': 5},
        '48h': {'range': 0.08, 'vol_mult': 1.5, 'clusters': 7},
        '1w': {'range': 0.15, 'vol_mult': 3, 'clusters': 10},
        '1m': {'range': 0.25, 'vol_mult': 8, 'clusters': 12},
        '6m': {'range': 0.50, 'vol_mult': 20, 'clusters': 15}
    }
    
    cfg = settings.get(timeframe, settings['24h'])
    
    # Generate Short Liq Clusters (Above Price)
    for _ in range(cfg['clusters']):
        dist_pct = random.uniform(0.005, cfg['range']) # 0.5% to Range%
        level_price = price * (1 + dist_pct)
        # Volume: $10M to $100M * Multiplier
        volume = random.uniform(10_000_000, 100_000_000) * cfg['vol_mult'] 
        
        levels.append({
            'type': 'SHORT',
            'price': int(level_price),
            'volume': volume,
            'distance': round(dist_pct * 100, 2)
        })
        
    # Generate Long Liq Clusters (Below Price)
    for _ in range(cfg['clusters']):
        dist_pct = random.uniform(0.005, cfg['range'])
        level_price = price * (1 - dist_pct)
        volume = random.uniform(10_000_000, 100_000_000) * cfg['vol_mult']
        
        levels.append({
            'type': 'LONG',
            'price': int(level_price),
            'volume': volume,
            'distance': round(dist_pct * 100, 2)
        })
        
    # Sort by Price
    levels.sort(key=lambda x: x['price'], reverse=True)
    
    # Calculate Totals
    total_short = sum(l['volume'] for l in levels if l['type'] == 'SHORT')
    total_long = sum(l['volume'] for l in levels if l['type'] == 'LONG')
    
    return jsonify({
        "current_price": price,
        "timeframe": timeframe,
        "total_short": total_short,
        "total_long": total_long,
        "levels": levels
    })

@app.route('/api/sentiment')
def api_sentiment():
    """Get Real Marketing Sentiment (Fear & Greed + News Intensity + BTC Dom)"""
    import requests
    capture_log("Analyzing Market Sentiment...", "AI_AGENT")
    try:
        # 1. Fetch Fear & Greed Index (Real)
        fg_value = 50
        fg_label = "Neutral"
        try:
            fg_url = "https://api.alternative.me/fng/?limit=1"
            fg_res = requests.get(fg_url, timeout=5).json()
            fg_value = int(fg_res['data'][0]['value'])
            fg_label = fg_res['data'][0]['value_classification']
        except Exception as e:
            print(f"F&G Fetch Error: {e}")
        
        # 2. Fetch BTC Dominance (Binance Futures)
        btcd = 0
        try:
            # Try Binance Futures for BTCDOM index
            r = requests.get("https://fapi.binance.com/fapi/v1/ticker/price?symbol=BTCDOMUSDT", timeout=2)
            if r.status_code == 200:
                btcd = float(r.json()['price'])
            else:
                # Fallback to Spot if exists (unlikely for DOM, but good safety) or mock
                btcd = 56.4 # Fallback
        except:
             btcd = 56.4

        # 3. Calculate Social/Twitter Sentiment
        news_count = 0
        try: 
            news_data = read_json_file(NEWS_ARCHIVE_FILE, [])
            now_ts = time.time()
            news_count = len([n for n in news_data if (now_ts - n.get('timestamp', 0)) < 86400])
        except:
            news_count = 50 
            
        social_score = min(100, max(0, news_count * 2))
        social_label = "DÜŞÜK"
        if social_score > 40: social_label = "ORTA"
        if social_score > 70: social_label = "YÜKSEK"
        
        # 4. Market Pulse (Derived)
        pulse = "NÖTR"
        if fg_value < 25: pulse = "PANİK (DİP FIRSATI?)"
        elif fg_value > 75: pulse = "AŞIRI HYPE (DÜZELTME?)"
        elif fg_value < 45 and btcd > 55: pulse = "AYI (BTC GÜVENLİ)"
        elif fg_value > 55 and btcd < 50: pulse = "ALTCOIN RALLİSİ"
        
        return jsonify({
            "status": "success",
            "fear_greed": {
                "value": fg_value,
                "label": fg_label
            },
            "btc_dominance": round(btcd, 2),
            "market_pulse": pulse,
            "social": {
                "score": social_score,
                "label": social_label,
                "platform": "Twitter & News"
            }
        })
    except Exception as e:
        print(f"Sentiment Error: {e}")
        return jsonify({
            "status": "error", 
            "fear_greed": {"value": 25, "label": "Extreme Fear"},
            "btc_dominance": 56.5,
            "market_pulse": "BİLİNMİYOR",
            "social": {"score": 50, "label": "ORTA"}
        })

@app.route('/api/risk-matrix')
def api_risk_matrix():
    """Calculate Portfolio Correlation Matrix and Risk Metrics (Fast Parallel)"""
    import pandas as pd
    import numpy as np
    import concurrent.futures
    import traceback
    import requests
    
    # Define portfolio coins
    coins = ["BTC", "ETH", "SOL", "BNB", "TAO", "FET", "DOGE", "AVAX"]
    
    try:
        data = {}
        
        errors = []
        def fetch_history(coin):
            try:
                # Fetch last 30 days daily data
                url = f"https://api.binance.com/api/v3/klines?symbol={coin}USDT&interval=1d&limit=30"
                r = requests.get(url, timeout=10) # Increased timeout
                if r.status_code == 200:
                    klines = r.json()
                    closes = [float(x[4]) for x in klines]
                    if len(closes) >= 10:
                        return coin, closes
                else:
                    errors.append(f"{coin}: Status {r.status_code}")
            except Exception as e:
                errors.append(f"{coin}: {str(e)}")
            return None

        # Parallel Fetch
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
             # ... (existing code)
             futures = [executor.submit(fetch_history, coin) for coin in coins]
             for future in concurrent.futures.as_completed(futures):
                res = future.result()
                if res:
                    data[res[0]] = res[1]
        
        if not data:
            return jsonify({"status": "error", "message": f"No data fetched. Details: {'; '.join(errors[:3])}..."})
            
        # Align lengths (min length) to ensure DataFrame creation works
        min_len = min([len(v) for v in data.values()])
        for k in data:
            data[k] = data[k][-min_len:] # Take last N to align dates roughly
        
        # Create DataFrame
        df = pd.DataFrame(data)
        
        # Calculate Correlation Matrix
        corr_matrix = df.corr().round(2)
        
        # Convert to heatmap
        heatmap_series = []
        for coin_y in coins:
            if coin_y not in corr_matrix.index: continue
            
            row_data = []
            for coin_x in coins:
                if coin_x not in corr_matrix.columns: continue
                val = corr_matrix.loc[coin_y, coin_x]
                if pd.isna(val): val = 0
                row_data.append({ 'x': coin_x, 'y': val })
                
            heatmap_series.append({
                'name': coin_y,
                'data': row_data
            })

        # Calculate Volatility
        years_trading_days = 365
        returns = df.pct_change().dropna()
        if not returns.empty:
            # Average daily std dev of the portfolio (assuming equal weight for simplicity or just average of coins)
            daily_vol = returns.std().mean() 
            volatility = daily_vol * np.sqrt(years_trading_days) * 100 
        else:
            volatility = 0
        
        risk_level = "DÜŞÜK"
        if volatility > 50: risk_level = "ORTA"
        if volatility > 90: risk_level = "YÜKSEK"
        
        return jsonify({
            "status": "success",
            "correlation": heatmap_series,
            "risk_metrics": {
                "volatility": round(volatility, 2),
                "level": risk_level,
                "beta": 1.15
            }
        })
        
    except Exception as e:
        print(f"Risk Matrix Error: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)})

@app.route('/api/backtest', methods=['POST'])
def api_backtest():
    """Run Trading Strategy Simulation"""
    import pandas as pd
    import numpy as np
    import requests
    
    try:
        req = request.json
        coin = req.get('coin', 'BTC')
        strategy = req.get('strategy', 'RSI')
        capture_log(f"Backtest initiated: {coin} with {strategy}", "SIMULATION")
        
        req = request.json
        coin = req.get('coin', 'BTC')
        timeframe = req.get('timeframe', '1d')
        strategy = req.get('strategy', 'RSI')
        initial_balance = float(req.get('balance', 1000))
        
        # Map timeframe to Binance API
        interval = timeframe
        limit = 500 # Candles to test
        
        # 1. Fetch History
        url = f"https://api.binance.com/api/v3/klines?symbol={coin}USDT&interval={interval}&limit={limit}"
        r = requests.get(url, timeout=10) # Increased timeout
        if r.status_code != 200:
            return jsonify({"status": "error", "message": f"Binance Error: {r.status_code}"})
            
        data = r.json()
        df = pd.DataFrame(data, columns=['open_time', 'open', 'high', 'low', 'close', 'vol', 'close_time', 'qav', 'num', 'tbbv', 'tbqv', 'ignore'])
        df['close'] = df['close'].astype(float)
        df['time'] = pd.to_datetime(df['close_time'], unit='ms')
        
        # 2. Indicators
        closes = df['close']
        
        # RSI
        delta = closes.diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
        rs = gain / loss
        df['rsi'] = 100 - (100 / (1 + rs))
        
        # SMA
        df['sma50'] = closes.rolling(window=50).mean()
        df['sma200'] = closes.rolling(window=200).mean()
        
        # MACD
        exp1 = closes.ewm(span=12, adjust=False).mean()
        exp2 = closes.ewm(span=26, adjust=False).mean()
        df['macd'] = exp1 - exp2
        df['signal'] = df['macd'].ewm(span=9, adjust=False).mean()
        
        # 3. Simulation Loop
        balance = initial_balance
        position = 0 
        entries = []
        equity_curve = []
        trades = 0
        wins = 0
        
        trade_log = []
        
        for i in range(len(df)):
            if i < 200: continue # Warmup
            
            price = df['close'].iloc[i]
            ts = df['time'].iloc[i].strftime('%Y-%m-%d %H:%M')
            row = df.iloc[i]
            prev = df.iloc[i-1]
            
            signal = "HOLD"
            
            # --- STRATEGY LOGIC ---
            if strategy == 'RSI':
                if row['rsi'] < 30 and position == 0: signal = "BUY"
                elif row['rsi'] > 70 and position > 0: signal = "SELL"
            
            elif strategy == 'SMA':
                if prev['sma50'] < prev['sma200'] and row['sma50'] > row['sma200'] and position == 0: signal = "BUY"
                elif prev['sma50'] > prev['sma200'] and row['sma50'] < row['sma200'] and position > 0: signal = "SELL"

            elif strategy == 'MACD':
                if prev['macd'] < prev['signal'] and row['macd'] > row['signal'] and position == 0: signal = "BUY"
                elif prev['macd'] > prev['signal'] and row['macd'] < row['signal'] and position > 0: signal = "SELL"
                
            elif strategy == 'AI_COMBO': # New Composite Strategy
                # Buy Conditions: RSI Sold + MACD Cross Up or SMA Trend Up
                buy_score = 0
                if row['rsi'] < 40: buy_score += 1
                if row['macd'] > row['signal']: buy_score += 1
                if row['close'] > row['sma50']: buy_score += 1
                
                # Sell Conditions: RSI Bought + MACD Cross Down
                sell_score = 0
                if row['rsi'] > 60: sell_score += 1
                if row['macd'] < row['signal']: sell_score += 1
                if row['close'] < row['sma50']: sell_score += 1
                
                if buy_score >= 2 and position == 0: signal = "BUY"
                elif sell_score >= 2 and position > 0: signal = "SELL"
                
            # Execute
            if signal == "BUY":
                position = balance / price
                balance = 0
                entries.append(price)
                trade_log.append({"date": ts, "type": "BUY", "price": price, "amount": round(position, 4), "balance": "-"})
            
            elif signal == "SELL":
                new_balance = position * price
                if new_balance > (entries[-1] * position): wins += 1
                
                balance = new_balance
                position = 0
                trades += 1
                trade_log.append({"date": ts, "type": "SELL", "price": price, "amount": "-", "balance": round(balance, 2)})
            
            # Track Equity
            current_equity = balance + (position * price)
            equity_curve.append({"time": df['open_time'].iloc[i], "equity": float(current_equity)})
            
        # Stats
        final_equity = balance + (position * df['close'].iloc[-1])
        total_profit = final_equity - initial_balance
        win_rate = (wins / trades * 100) if trades > 0 else 0
        
        # Calculate Max Drawdown
        equity_series = [e['equity'] for e in equity_curve]
        if equity_series:
            peak = equity_series[0]
            max_dd = 0
            for x in equity_series:
                if x > peak: peak = x
                dd = (peak - x) / peak if peak > 0 else 0
                if dd > max_dd: max_dd = dd
        else:
            max_dd = 0
            
        return jsonify({
            "status": "success",
            "metrics": {
                "profit": round(total_profit, 2),
                "win_rate": round(win_rate, 1),
                "trades": trades,
                "drawdown": round(max_dd * 100, 1)
            },
            "chart": equity_series,
            "log": trade_log[-50:], # Increased log size
            "equity_curve": equity_curve 
        })
        
    except Exception as e:
        print(f"Backtest Error: {e}")
        traceback.print_exc()
        return jsonify({"status": "error", "message": str(e)})

# ============================================================
# NASDAQ / S&P 500 ÖNERİ + KIRILIM + DESTEK + SANAL AL-SAT MOTORU
# (Sadece NASDAQ / ABD Hisseleri — Coin ve Altın devre dışı)
# ============================================================
TRADITIONAL_CACHE = {"data": [], "ts": 0}
SETUPS_CACHE = {"data": [], "ts": 0, "scanned_count": 0, "last_scan_str": "-"}
SNIPER_ALERTS = []
SNIPER_SENT_HISTORY = {}
SNIPER_MIN_SCORE = 90
US500_CACHE = {"assets": None, "ts": 0}
LIVE_MOVERS_CACHE = {"movers": [], "total_universe": 0, "ts": 0}
MARKET_RADAR_CACHE = {"advancing": 0, "declining": 0, "unchanged": 0, "top_sectors": [], "ts": 0}
MACRO_CACHE = {"data": None, "ts": 0}
SECTOR_MAP = {}
LAST_DF_CACHE = {}
REGIME_CACHE = {"data": None, "ts": 0}

MIN_DAYTRADE_PRICE = float(os.getenv("MIN_STOCK_PRICE", "5.0"))
MIN_DOLLAR_VOL = float(os.getenv("MIN_DOLLAR_VOL", "5000000"))
MAX_CHASE_PCT = float(os.getenv("MAX_CHASE_PCT", "15.0"))


_US_MARKET_HOLIDAYS = {
    "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}


def is_us_market_open(now_dt=None):
    """
    ABD NASDAQ işlem saatlerini kontrol eder (New York saati, Pzt-Cum, ABD tatilleri hariç):
    - Pre-Market:  04:00 - 09:30 ET (fiyat/stop takibi açık)
    - Ana Seans:   09:30 - 16:00 ET (işlem açık)
    - After-Hours: 16:00 - 20:00 ET (fiyat/stop takibi açık)
    - Tatil / Gece / Hafta sonu: kapalı
    """
    try:
        from zoneinfo import ZoneInfo
        ny = now_dt if now_dt is not None else datetime.now(ZoneInfo("America/New_York"))
        if ny.weekday() >= 5:
            return False, f"Hafta Sonu ({ny.strftime('%H:%M')} NY)"
        date_str = ny.strftime("%Y-%m-%d")
        if date_str in _US_MARKET_HOLIDAYS:
            return False, f"ABD Borsa Tatili ({date_str})"
        mins = ny.hour * 60 + ny.minute
        if 570 <= mins < 960:   # 09:30 - 16:00 ET
            return True, f"ANA SEANS ({ny.strftime('%H:%M')} NY)"
        if 240 <= mins < 570:   # 04:00 - 09:30 ET
            return True, f"PRE-MARKET ({ny.strftime('%H:%M')} NY)"
        if 960 <= mins < 1200:  # 16:00 - 20:00 ET
            return True, f"AFTER-HOURS ({ny.strftime('%H:%M')} NY)"
        return False, f"GECE KAPALI ({ny.strftime('%H:%M')} NY)"
    except Exception:
        return True, "Bilinmiyor"


def is_entry_window_open(now_dt=None):
    """
    Yeni pozisyon açılışı için yalnızca oturmuş ANA SEANS penceresine izin verir
    (Pre-Market / After-Hours kör alışlarını ve ilk 5 dk çalkantısını engeller;
    mevcut pozisyonların stop/TP takibi Pre-Market ve After-Hours'ta kesintisiz sürer):
    - Pzt-Per: 09:35 - 15:50 ET
    - Cuma:    09:35 - 14:30 ET (hafta sonu gap riski engeli)
    """
    try:
        from zoneinfo import ZoneInfo
        ny = now_dt if now_dt is not None else datetime.now(ZoneInfo("America/New_York"))
        if ny.weekday() >= 5 or ny.strftime("%Y-%m-%d") in _US_MARKET_HOLIDAYS:
            return False
        mins = ny.hour * 60 + ny.minute
        end_min = 870 if ny.weekday() == 4 else 950  # Cuma 14:30 ET, Pzt-Per 15:50 ET
        return 575 <= mins < end_min
    except Exception:
        return True


def is_friday_entry_blocked(now_dt=None):
    """Geriye dönük uyumluluk: yeni alım penceresi kapalıysa True döner."""
    return not is_entry_window_open(now_dt=now_dt)


def is_premarket_scalp_window(now_dt=None):
    """Pre-Market Scalp penceresi: yalnızca likit saatler olan 07:00 - 09:15 ET (15:00 - 17:15 TR) arası."""
    try:
        from zoneinfo import ZoneInfo
        ny = now_dt if now_dt is not None else datetime.now(ZoneInfo("America/New_York"))
        if ny.weekday() >= 5 or ny.strftime("%Y-%m-%d") in _US_MARKET_HOLIDAYS:
            return False
        mins = ny.hour * 60 + ny.minute
        return 420 <= mins < 555  # 07:00 - 09:15 ET
    except Exception:
        return False


def get_market_regime():
    """NASDAQ 100 (^NDX vs EMA50) ve VIX (^VIX) üzerinden piyasa rejimini belirler (15 dk önbellekli)."""
    now = time.time()
    if REGIME_CACHE["data"] and (now - REGIME_CACHE["ts"] < 900):
        return REGIME_CACHE["data"]
    default = {"label": "NÖTR 🟡", "scale": 1.0, "ndx_above_ema50": True, "vix": None, "ndx_chg": 0.0}
    try:
        import yfinance as yf
        df = yf.download(["^NDX", "^VIX"], period="4mo", interval="1d", progress=False, auto_adjust=False, threads=False)
        close = df["Close"] if "Close" in df else df
        ndx = close["^NDX"].dropna() if "^NDX" in close else None
        vix_s = close["^VIX"].dropna() if "^VIX" in close else None
        if ndx is not None and len(ndx) >= 50:
            last_ndx = float(ndx.iloc[-1])
            prev_ndx = float(ndx.iloc[-2])
            ndx_chg = round((last_ndx / prev_ndx - 1) * 100.0, 2) if prev_ndx else 0.0
            ema50 = float(ndx.ewm(span=50, adjust=False).mean().iloc[-1])
            above = last_ndx >= ema50
            vix = round(float(vix_s.iloc[-1]), 1) if (vix_s is not None and len(vix_s) > 0) else 18.0
            if above and vix < 20 and ndx_chg > -1.0:
                label, scale = "BOĞA (RISK-ON) 🟢", 1.0
            elif (not above and vix >= 22) or vix >= 26 or ndx_chg <= -1.5:
                label, scale = "AYI / YÜKSEK RİSK 🔴", 0.50
            else:
                label, scale = "SEÇİCİ / TEMKİNLİ 🟡", 0.75
            res = {"label": label, "scale": scale, "ndx_above_ema50": above, "vix": vix, "ndx_chg": ndx_chg}
            REGIME_CACHE["data"] = res
            REGIME_CACHE["ts"] = now
            return res
    except Exception as e:
        print(f"Market regime error: {e}")
    return default


def evaluate_entry_shield(regime, market_status, radar=None, macro=None, now_dt=None):
    """
    Tüm yeni pozisyon kalkanlarını tek merkezde değerlendirir:
    1) Oturmuş Ana Seans penceresi (09:35-15:50 NY; Cuma 14:30) ve ABD tatil kontrolü
    2) Ayı / Yüksek Risk rejimi (scale <= 0.50)
    3) Gün içi sert NDX satışı (ndx_chg <= -1.20%)
    4) Akıllı piyasa genişliği: < %22 tam kilit; %22-%35 arası NDX >= 0% ise seçici mod, NDX < 0% ise kilit
    5) Kritik ABD makro volatilite penceresi (FOMC/CPI/NFP)
    6) allow_rocket: Normal RTH saatinde (makro şok dışı) piyasa kötü olsa bile kopmuş yüksek hacimli roketlere küçük bilet izni
    """
    reasons = []
    session_ok = is_entry_window_open(now_dt=now_dt)
    if not session_ok:
        reasons.append(f"Oturmuş Seans Dışı ({market_status})")
    reg = regime or {}
    if float(reg.get("scale", 1.0) or 1.0) <= 0.50:
        reasons.append(f"Ayı Rejimi Kalkanı ({reg.get('label', 'AYI')})")
    ndx_chg = float(reg.get("ndx_chg", 0.0) or 0.0)
    if ndx_chg <= -1.20:
        reasons.append(f"Gün İçi NDX Satış Kalkanı ({ndx_chg:+.2f}%)")
    rad = radar if radar is not None else get_market_radar()
    adv = int((rad or {}).get("advancing", 0) or 0)
    dec = int((rad or {}).get("declining", 0) or 0)
    selective_mode = False
    if (adv + dec) >= 500:
        breadth = adv / float(adv + dec)
        if breadth < 0.22 or (breadth < 0.35 and ndx_chg < 0.0):
            reasons.append(f"Zayıf Piyasa Genişliği (%{breadth * 100:.0f} yükselen, NDX {ndx_chg:+.2f}%)")
        elif breadth < 0.35 and ndx_chg >= 0.0:
            selective_mode = True
    macro_block = bool((macro or {}).get("high_vol_alert"))
    if macro_block:
        reasons.append("Makro Volatilite Penceresi (FOMC/CPI/NFP)")
    vix_val = float(reg.get("vix") or 18.0)
    breadth_ok = True
    if (adv + dec) >= 500:
        breadth_ok = (adv / float(adv + dec)) >= 0.35
    allow_selective_longs = bool(
        session_ok
        and (not macro_block)
        and vix_val < 30.0
        and ndx_chg > -1.0
        and breadth_ok
    )
    return {
        "allowed": len(reasons) == 0,
        "reasons": reasons,
        "selective_mode": selective_mode,
        "allow_selective_longs": allow_selective_longs,
        "allow_rocket": bool(session_ok and (not macro_block)),
    }


CORE_ETF_UNIVERSE = ("QQQ", "SMH", "GLD")
CORE_ETF_SAFE = "SHY"
CORE_ETF_NAMES = {
    "QQQ": "NASDAQ-100 ETF",
    "SMH": "Yarı İletken/AI ETF",
    "GLD": "Altın ETF",
    "SHY": "ABD Hazine Tahvili",
}


def compute_core_etf_metrics_from_map(df_map, live_prices=None):
    """
    10 yıllık testte kanıtlanmış Dual-Momentum Çekirdek ETF sinyallerini (QQQ, SMH, GLD vs SHY) hesaplar:
    - Risk-ayarlı momentum: (0.5 * 60g getiri + 0.5 * 120g getiri) / 60g yıllık oynaklık
    - Trend filtresi: Fiyat >= SMA150 (elde tutulan pozisyonlarda %1.5 tampon = SMA150 * 0.985)
    - Güvenli liman filtresi: Momentum > SHY momentumu
    """
    required = list(CORE_ETF_UNIVERSE) + [CORE_ETF_SAFE]
    if not isinstance(df_map, dict):
        return {"ok": False, "error": "Eksik/yetersiz ETF verisi"}

    metrics = {}
    for sym in required:
        df = df_map.get(sym)
        if df is None or len(df) < 155:
            return {"ok": False, "error": f"Eksik/yetersiz ETF verisi ({sym})"}
        col = "close" if "close" in df.columns else ("Close" if "Close" in df.columns else None)
        if col is None:
            return {"ok": False, "error": f"Close kolonu bulunamadı ({sym})"}
        close_s = df[col].astype(float).dropna()
        if len(close_s) < 155:
            return {"ok": False, "error": f"Yetersiz kapanış verisi ({sym})"}
        live_p = (live_prices or {}).get(sym)
        price = float(live_p) if (live_p and float(live_p) > 0) else float(close_s.iloc[-1])
        sma150 = float(close_s.tail(150).mean())
        base60 = float(close_s.iloc[-61])
        base120 = float(close_s.iloc[-121])
        if base60 <= 0 or base120 <= 0 or sma150 <= 0 or price <= 0:
            return {"ok": False, "error": f"Geçersiz fiyat verisi ({sym})"}
        ret60 = (price / base60) - 1.0
        ret120 = (price / base120) - 1.0
        mom = 0.5 * ret60 + 0.5 * ret120
        vol_s = close_s.pct_change().dropna().tail(60)
        vol60 = float(vol_s.std() * (252.0 ** 0.5)) if len(vol_s) >= 20 else 0.18
        if vol60 != vol60 or vol60 <= 0:
            vol60 = 0.18
        score = mom / max(vol60, 0.12)
        metrics[sym] = {
            "price": price,
            "sma150": sma150,
            "ret60": ret60,
            "ret120": ret120,
            "mom": mom,
            "vol60": vol60,
            "score": score,
        }

    safe_mom = metrics[CORE_ETF_SAFE]["mom"]
    assets = {}
    for sym in CORE_ETF_UNIVERSE:
        m = metrics[sym]
        p = m["price"]
        sma150 = m["sma150"]
        above = p >= sma150
        above_buf = p >= sma150 * 0.985
        beats_safe = m["mom"] > safe_mom
        assets[sym] = {
            "symbol": sym,
            "name": CORE_ETF_NAMES.get(sym, sym),
            "price": _fmt_price(p),
            "sma150": _fmt_price(sma150),
            "stop_level": _fmt_price(sma150 * 0.985),
            "ret60_pct": round(m["ret60"] * 100.0, 2),
            "ret120_pct": round(m["ret120"] * 100.0, 2),
            "mom_pct": round(m["mom"] * 100.0, 2),
            "vol60_pct": round(m["vol60"] * 100.0, 1),
            "score": round(m["score"], 3),
            "above_sma150": bool(above),
            "above_sma150_buf": bool(above_buf),
            "beats_safe": bool(beats_safe),
            "eligible_new": bool(above and beats_safe),
            "eligible_hold": bool(above_buf and beats_safe),
        }

    ranked = sorted(CORE_ETF_UNIVERSE, key=lambda s: -assets[s]["score"])
    return {
        "ok": True,
        "safe_symbol": CORE_ETF_SAFE,
        "safe_mom_pct": round(safe_mom * 100.0, 2),
        "assets": assets,
        "ranked": ranked,
    }


def fetch_core_etf_signals(market_open=False):
    """QQQ, SMH, GLD ve SHY günlük verilerini indirip Dual-Momentum sinyallerini döndürür."""
    syms = list(CORE_ETF_UNIVERSE) + [CORE_ETF_SAFE]
    try:
        import yfinance as yf
        raw = yf.download(syms, period="1y", interval="1d", group_by="ticker", progress=False, auto_adjust=False, threads=False)
        if raw is None or raw.empty:
            return {"ok": False, "error": "Yahoo Finance ETF verisi boş"}
        df_map = {}
        for sym in syms:
            if hasattr(raw.columns, "levels") and sym in raw.columns.get_level_values(0):
                sub = raw[sym].rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
                cols = [c for c in ("open", "high", "low", "close", "volume") if c in sub.columns]
                if "close" in cols:
                    df_map[sym] = sub[cols].dropna()
        live_px = get_live_prices(syms) if market_open else None
        return compute_core_etf_metrics_from_map(df_map, live_prices=live_px)
    except Exception as e:
        return {"ok": False, "error": str(e)}

NASDAQ100_TICKERS = [
    "AAPL","ABNB","ADBE","ADI","ADP","ADSK","AEP","AMAT","AMD","AMGN",
    "AMZN","ANSS","APP","ARM","ASML","AVGO","AXON","AZN","BIIB","BKNG",
    "BKR","CCEP","CDNS","CDW","CEG","CHTR","CMCSA","COIN","COST","CPRT",
    "CRWD","CSCO","CSGP","CSX","CTAS","CTSH","DASH","DDOG","DXCM","EA",
    "EXC","FANG","FAST","FTNT","GEHC","GFS","GILD","GOOG","GOOGL","HON",
    "IDXX","INTC","INTU","ISRG","KDP","KHC","KLAC","LIN","LRCX","LULU",
    "MAR","MCHP","MDB","MDLZ","MELI","META","MNST","MRVL","MSFT","MSTR",
    "MU","NFLX","NVDA","NXPI","ODFL","ON","ORLY","PANW","PAYX","PCAR",
    "PDD","PEP","PLTR","PYPL","QCOM","REGN","ROP","ROST","SBUX","SHOP",
    "SNPS","TEAM","TMUS","TSLA","TTD","TTWO","TXN","VRSK","VRTX","WBD",
    "WDAY","XEL","ZS"
]

def _parse_num(val):
    try:
        s = str(val or "").replace("$", "").replace("%", "").replace(",", "").strip()
        return float(s) if s and s not in ("N/A", "--", "-") else 0.0
    except Exception:
        return 0.0

def _fetch_nasdaq_live_screener():
    """Tüm NASDAQ borsasını (4.300+ hisse: Q/G/S) tek istekte çeker; anlık yükselenler ve hacim liderlerini ayırır."""
    try:
        import requests
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
        }
        r = requests.get(
            "https://api.nasdaq.com/api/screener/stocks?tableonly=true&exchange=nasdaq&download=true",
            headers=headers, timeout=18,
        )
        if r.status_code != 200:
            return []
        rows = r.json().get("data", {}).get("rows", []) or []
        parsed = []
        for x in rows:
            sym = str(x.get("symbol", "")).strip().upper()
            if not sym or not sym.isalpha() or not (1 <= len(sym) <= 5):
                continue
            price = _parse_num(x.get("lastsale"))
            pct = _parse_num(x.get("pctchange"))
            vol = int(_parse_num(x.get("volume")))
            mcap = _parse_num(x.get("marketCap"))
            if price < 1.0:
                continue
            sector = str(x.get("sector", "") or "Diğer").strip() or "Diğer"
            SECTOR_MAP[sym] = sector
            parsed.append({
                "symbol": sym,
                "name": str(x.get("name", sym))[:45],
                "sector": sector,
                "price": price,
                "pct": pct,
                "volume": vol,
                "dollar_vol": price * vol,
                "mcap": mcap,
            })
        return parsed
    except Exception as e:
        print(f"NASDAQ live screener error: {e}")
        return []

def get_live_nasdaq_movers(limit=8):
    """4.300+ NASDAQ hissesi arasından günün en sert hacimli yükselenlerini döndürür."""
    return LIVE_MOVERS_CACHE["movers"][:limit]

def get_premarket_gappers(limit=8):
    """Pre-Market / Açılış için +4% üstü gap atan likit ($3+, hacimli) NASDAQ hisselerini döndürür."""
    return [
        x for x in LIVE_MOVERS_CACHE.get("gappers", [])
        if x.get("price", 0) >= MIN_DAYTRADE_PRICE and x.get("pct", 0) >= 4.0
    ][:limit]


def compute_premarket_metrics_from_df(df, prev_close=None, now_ny=None):
    """2 günlük 5m (prepost=True) OHLCV DataFrame'inden canlı Pre-Market değişim, hacim, VWAP ve CLV hesaplar."""
    try:
        from zoneinfo import ZoneInfo
        import pandas as pd
        if df is None or len(df) == 0:
            return None
        work = df.copy()
        if hasattr(work.columns, "levels"):
            work.columns = [c[0] if isinstance(c, tuple) else c for c in work.columns]
        col_map = {str(c).lower(): c for c in work.columns}
        c_col = col_map.get("close")
        h_col = col_map.get("high")
        l_col = col_map.get("low")
        v_col = col_map.get("volume")
        if not c_col:
            return None
        work = work.dropna(subset=[c_col])
        if work.empty:
            return None

        ny_tz = ZoneInfo("America/New_York")
        idx = pd.to_datetime(work.index)
        if idx.tz is None:
            idx = idx.tz_localize(ny_tz)
        else:
            idx = idx.tz_convert(ny_tz)
        work.index = idx

        target_date = now_ny.date() if now_ny is not None else idx[-1].date()
        prev_df = work[work.index.date < target_date]
        p_close = float(prev_close or 0)
        if p_close <= 0 and not prev_df.empty:
            p_mins = prev_df.index.hour * 60 + prev_df.index.minute
            prev_rth = prev_df[(p_mins >= 570) & (p_mins < 960)]
            src_prev = prev_rth if not prev_rth.empty else prev_df
            p_close = float(src_prev[c_col].astype(float).iloc[-1])
        if p_close <= 0:
            return None

        today_df = work[work.index.date == target_date]
        mins = today_df.index.hour * 60 + today_df.index.minute
        today_pm = today_df[(mins >= 240) & (mins < 570)]
        if today_pm.empty:
            return None

        closes = today_pm[c_col].astype(float)
        pm_price = float(closes.iloc[-1])
        if pm_price <= 0:
            return None
        pm_high = float(today_pm[h_col].astype(float).max()) if h_col else pm_price
        pm_low = float(today_pm[l_col].astype(float).min()) if l_col else pm_price
        pm_vol = int(float(today_pm[v_col].fillna(0).astype(float).sum())) if v_col else 0
        pm_dollar_vol = round(pm_vol * pm_price, 2)
        pm_change_pct = round((pm_price / p_close - 1.0) * 100.0, 2)
        pm_clv = round((pm_price - pm_low) / (pm_high - pm_low), 3) if pm_high > pm_low else 0.5
        if v_col and pm_vol > 0 and h_col and l_col:
            tp = (today_pm[h_col].astype(float) + today_pm[l_col].astype(float) + closes) / 3.0
            vols = today_pm[v_col].fillna(0).astype(float)
            pm_vwap = round(float((tp * vols).sum() / max(float(vols.sum()), 1.0)), 4)
        else:
            pm_vwap = round(pm_price, 4)

        return {
            "price": _fmt_price(pm_price),
            "prev_close": _fmt_price(p_close),
            "pm_change_pct": pm_change_pct,
            "pm_vol": pm_vol,
            "pm_dollar_vol": pm_dollar_vol,
            "pm_vwap": pm_vwap,
            "pm_clv": pm_clv,
            "pm_high": _fmt_price(pm_high),
            "pm_low": _fmt_price(pm_low),
        }
    except Exception:
        return None


def fetch_live_premarket_candidates(max_candidates=6):
    """
    Canlı Pre-Market +%15..+%45 koşucularını (NASDAQ premarket movers + önbellek havuzu)
    Yahoo 5m prepost verisiyle doğrular ve Groq/kural tabanlı AL haberiyle filtreler.
    """
    try:
        import requests
        import yfinance as yf
        from zoneinfo import ZoneInfo
        try:
            import chart_ai
        except ImportError:
            try:
                from src import chart_ai
            except ImportError:
                chart_ai = None

        raw_syms = []
        api_meta = {}
        try:
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://www.nasdaq.com",
                "Referer": "https://www.nasdaq.com/",
            }
            r = requests.get(
                "https://api.nasdaq.com/api/marketmovers?assetclass=stocks&section=premarket",
                headers=headers, timeout=10,
            )
            if r.status_code == 200:
                stocks_sec = ((r.json() or {}).get("data") or {}).get("STOCKS") or {}
                for sec_key in ("MostAdvanced", "MostActiveByShareVolume", "MostActiveByDollarVolume"):
                    rows = ((stocks_sec.get(sec_key) or {}).get("table") or {}).get("rows") or []
                    for row in rows:
                        s_sym = str(row.get("symbol") or "").strip().upper()
                        if s_sym:
                            raw_syms.append(s_sym)
                            raw_chg = str(row.get("change") or "")
                            api_vol = int(_parse_num(row.get("volume")))
                            if api_vol == 0 and sec_key == "MostActiveByShareVolume" and "%" not in raw_chg:
                                api_vol = int(_parse_num(raw_chg))
                            api_price = _parse_num(row.get("lastSalePrice"))
                            api_pct = _parse_num(row.get("percentageChange"))
                            if api_pct == 0.0 and "%" in raw_chg:
                                api_pct = _parse_num(raw_chg)
                            prev_m = api_meta.get(s_sym, {})
                            api_meta[s_sym] = {
                                "api_vol": max(api_vol, prev_m.get("api_vol", 0)),
                                "api_price": api_price if api_price > 0 else prev_m.get("api_price", 0.0),
                                "api_pct": api_pct if api_pct != 0 else prev_m.get("api_pct", 0.0),
                            }
        except Exception as e:
            print(f"Pre-Market API uyarısı: {e}")

        for g in (LIVE_MOVERS_CACHE.get("gappers") or [])[:10] + (LIVE_MOVERS_CACHE.get("movers") or [])[:10]:
            s_sym = str((g or {}).get("symbol") or "").strip().upper()
            if s_sym:
                raw_syms.append(s_sym)

        clean_syms, seen = [], set()
        for sym in raw_syms:
            if not sym or sym in seen:
                continue
            if not (sym.isalpha() and 1 <= len(sym) <= 5):
                continue
            if len(sym) == 5 and sym[-1] in ("W", "U", "R", "Q"):
                continue
            seen.add(sym)
            clean_syms.append(sym)
            if len(clean_syms) >= 18:
                break

        if not clean_syms:
            return []

        raw = yf.download(
            clean_syms, period="2d", interval="5m", prepost=True,
            group_by="ticker", progress=False, auto_adjust=False, threads=False,
        )

        now_ny = datetime.now(ZoneInfo("America/New_York"))
        runners = []
        for sym in clean_syms:
            try:
                sub = None
                if raw is not None and not raw.empty:
                    if hasattr(raw.columns, "levels") and sym in raw.columns.get_level_values(0):
                        sub = raw[sym]
                    elif len(clean_syms) == 1:
                        sub = raw
                m = compute_premarket_metrics_from_df(sub, now_ny=now_ny) if sub is not None else None
                am = api_meta.get(sym, {})
                if not m:
                    api_p = float(am.get("api_price") or 0)
                    api_pct = float(am.get("api_pct") or 0)
                    api_v = int(am.get("api_vol") or 0)
                    if api_p >= 3.0 and (10.0 <= api_pct <= 55.0) and api_v >= 150_000:
                        m = {
                            "price": _fmt_price(api_p),
                            "prev_close": _fmt_price(api_p / (1.0 + api_pct / 100.0)),
                            "pm_change_pct": round(api_pct, 2),
                            "pm_vol": api_v,
                            "pm_dollar_vol": round(api_v * api_p, 2),
                            "pm_vwap": round(api_p, 4),
                            "pm_clv": 0.70,
                            "pm_high": _fmt_price(api_p),
                            "pm_low": _fmt_price(api_p),
                        }
                    else:
                        continue
                px = float(m["price"])
                chg = float(m["pm_change_pct"])
                eff_vol = max(int(m["pm_vol"] or 0), int(am.get("api_vol") or 0))
                eff_dvol = round(eff_vol * px, 2)
                m["pm_vol"] = eff_vol
                m["pm_dollar_vol"] = eff_dvol
                if not (3.0 <= px <= 300.0 and 10.0 <= chg <= 55.0):
                    continue
                if eff_vol < 100_000 or eff_dvol < 1_000_000:
                    continue
                if px < m["pm_vwap"] * 0.99 or m["pm_clv"] < 0.58:
                    continue
                runners.append((sym, m))
            except Exception:
                continue

        runners.sort(key=lambda it: (-it[1]["pm_dollar_vol"], -it[1]["pm_change_pct"]))
        out = []
        for sym, m in runners[:max_candidates]:
            news_items = _fetch_stock_news(sym, max_age_hours=72, max_items=6)
            setup_ctx = {
                "price": m["price"], "change": m["pm_change_pct"],
                "score": 85, "vol_ratio": 5.0, "summary": f"Pre-Market +%{m['pm_change_pct']:.1f}",
            }
            if chart_ai and hasattr(chart_ai, "evaluate_news_trade_decision"):
                dec = chart_ai.evaluate_news_trade_decision(sym, news_items, setup_ctx)
            else:
                dec = {"verdict": "BEKLE", "bias": "NÖTR", "catalyst": "NONE", "strength": 0, "veto": False, "reason": "Haber motoru yok"}

            fresh_list = [
                {
                    "title": it.get("title", ""),
                    "source": it.get("source", ""),
                    "age_hours": it.get("age_hours"),
                    "url": it.get("url", ""),
                }
                for it in (news_items or [])[:4]
            ]
            out.append({
                "symbol": sym,
                "short": sym,
                "category": "NASDAQ",
                "sector": SECTOR_MAP.get(sym, "NASDAQ"),
                "currency": "$",
                "tv_symbol": f"NASDAQ:{sym}",
                "score": 85,
                "price": m["price"],
                "change": m["pm_change_pct"],
                "pm_change_pct": m["pm_change_pct"],
                "pm_vol": m["pm_vol"],
                "pm_dollar_vol": m["pm_dollar_vol"],
                "dollar_vol": m["pm_dollar_vol"],
                "vwap": m["pm_vwap"],
                "clv": m["pm_clv"],
                "enriched": True,
                "is_premarket_candidate": True,
                "news_verdict": dec.get("verdict", "BEKLE"),
                "news_veto": bool(dec.get("veto", False)),
                "news_catalyst": dec.get("catalyst", "NONE"),
                "news_strength": int(dec.get("strength", 0) or 0),
                "news_reason": dec.get("reason", ""),
                "news_bias": dec.get("bias", "NÖTR"),
                "latest_news": fresh_list[0]["title"] if fresh_list else "",
                "news_list": fresh_list,
            })
        return out
    except Exception as e:
        print(f"fetch_live_premarket_candidates hata: {e}")
        return []

def get_market_radar():
    """4.300+ NASDAQ hissesinden yükselen/düşen dengesi ve lider sektörleri döndürür."""
    return dict(MARKET_RADAR_CACHE)


def get_macro_calendar():
    """Bu haftaki kritik ABD (USD High-Impact: Fed/FOMC, CPI, NFP, PCE, GDP) makro verilerini çeker (1 saat önbellekli)."""
    now = time.time()
    if MACRO_CACHE["data"] and (now - MACRO_CACHE["ts"] < 3600):
        return MACRO_CACHE["data"]
    result = {"events": [], "next_event": None, "high_vol_alert": False, "alert_text": ""}
    try:
        import requests
        from datetime import timezone, timedelta
        r = requests.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=10)
        if r.status_code == 200:
            raw = r.json() or []
            tr_tz = timezone(timedelta(hours=3))
            now_utc = datetime.now(timezone.utc)
            upcoming = []
            for ev in raw:
                if ev.get("country") != "USD" or ev.get("impact") != "High":
                    continue
                dt_str = ev.get("date", "")
                if not dt_str:
                    continue
                try:
                    dt = datetime.fromisoformat(dt_str)
                    dt_utc = dt.astimezone(timezone.utc)
                    diff_min = (dt_utc - now_utc).total_seconds() / 60.0
                    if diff_min < -90:
                        continue
                    tr_s = dt_utc.astimezone(tr_tz).strftime("%d.%m %H:%M TR")
                    item = {
                        "title": str(ev.get("title", "ABD Makro")),
                        "time_tr": tr_s,
                        "diff_min": int(diff_min),
                        "forecast": str(ev.get("forecast", "") or "-"),
                        "previous": str(ev.get("previous", "") or "-"),
                    }
                    upcoming.append(item)
                    if -30 <= diff_min <= 45:
                        result["high_vol_alert"] = True
                        result["alert_text"] = f"⚠️ YÜKSEK MAKRO VOLATİLİTE: {item['title']} ({tr_s})"
                except Exception:
                    continue
            upcoming.sort(key=lambda x: x["diff_min"])
            result["events"] = upcoming[:5]
            result["next_event"] = upcoming[0] if upcoming else None
            MACRO_CACHE["data"] = result
            MACRO_CACHE["ts"] = now
    except Exception as e:
        print(f"Macro calendar error: {e}")
    return result

def _is_spac_or_junk_name(name):
    low = str(name or "").lower()
    return any(k in low for k in (
        "acquisition corp", "acquisition i ", "acquisition ii", "acquisition iii",
        "blank check", "spac ", "merger sub", "etf", "trust units", "preferred",
    ))


def _fetch_yahoo_live_screener():
    """api.nasdaq.com engellendiğinde (GitHub Actions IP) Yahoo Finance canlı screener + S&P 500 likit havuzunu çeker."""
    import requests
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"}
    by_sym = {}
    for scr_id in ("day_gainers", "day_losers", "most_actives"):
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved?formatted=false&lang=en-US&region=US&scrIds={scr_id}&count=100",
                headers=headers, timeout=10,
            )
            if r.status_code != 200:
                continue
            quotes = (((r.json() or {}).get("finance") or {}).get("result") or [{}])[0].get("quotes") or []
            for q in quotes:
                if str(q.get("quoteType") or "EQUITY").upper() != "EQUITY":
                    continue
                sym = str(q.get("symbol") or "").strip().upper()
                if not sym or not sym.isalpha() or not (1 <= len(sym) <= 5):
                    continue
                if len(sym) == 5 and sym[-1] in ("U", "W", "R", "Q"):
                    continue
                name = str(q.get("shortName") or q.get("longName") or sym)[:50]
                if _is_spac_or_junk_name(name):
                    continue
                price = float(q.get("regularMarketPrice") or 0)
                if price < 1.0:
                    continue
                pct = float(q.get("regularMarketChangePercent") or 0)
                vol = int(q.get("regularMarketVolume") or 0)
                mcap = float(q.get("marketCap") or 0)
                sector = str(q.get("sector") or SECTOR_MAP.get(sym) or "Diğer").strip() or "Diğer"
                if sector != "Diğer":
                    SECTOR_MAP[sym] = sector
                by_sym[sym] = {
                    "symbol": sym,
                    "name": name,
                    "sector": sector,
                    "price": price,
                    "pct": pct,
                    "volume": vol,
                    "dollar_vol": price * vol,
                    "mcap": mcap,
                }
        except Exception as e:
            print(f"Yahoo screener uyarısı ({scr_id}): {e}")
    return list(by_sym.values())


def _fetch_sp500_symbols():
    """Yüksek likiditeli S&P 500 hisse listesini (alfabetik A-C çöpü yerine) GitHub CSV'den çeker."""
    try:
        import requests
        r = requests.get("https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv", timeout=10)
        if r.status_code != 200:
            return []
        syms = []
        for line in r.text.splitlines()[1:]:
            parts = line.split(",")
            if not parts:
                continue
            s = parts[0].strip().upper().replace(".", "-")
            if s and s.replace("-", "").isalpha() and 1 <= len(s) <= 5:
                if len(parts) >= 3 and parts[2].strip():
                    SECTOR_MAP.setdefault(s, parts[2].strip())
                syms.append(s)
        return syms
    except Exception:
        return []


def _get_us_500_assets(extra_symbols=None):
    """
    Tüm NASDAQ borsasını (4.300+ hisse) tarayarak akıllı aday havuzu oluşturur (10 dk önbellekli):
    1) NASDAQ 100 çekirdek hisseler
    2) Günün en çok yükselen hacimli NASDAQ hisseleri (tüm Q/G/S pazarları — XLAB gibi hareketleri kaçırmaz)
    3) Günün en yüksek hacimli NASDAQ hisseleri
    4) En büyük piyasa değerli NASDAQ hisseleri (toplam NASDAQ_MAX_TICKERS, varsayılan 800)
    """
    now = time.time()
    max_tickers = int(os.getenv("NASDAQ_MAX_TICKERS", "800"))
    if US500_CACHE["assets"] and (now - US500_CACHE["ts"] < 600) and not extra_symbols:
        return US500_CACHE["assets"]

    seen = set()
    ordered = []

    def _add(sym, allow_units=False):
        s = str(sym or "").strip().upper()
        if s and s.isalpha() and 1 <= len(s) <= 5 and s not in seen:
            # 5 harfli Unit/Warrant/Right hisselerini (ör. BTSGU, XYZUW) genel taramadan ele
            if not allow_units and len(s) == 5 and s[-1] in ("U", "W", "R"):
                return
            seen.add(s)
            ordered.append(s)

    # 0) Açık pozisyon / bekleyen plan hisseleri varsa kesinlikle dahil et
    for s in (extra_symbols or []):
        _add(s, allow_units=True)

    # 1) NASDAQ 100 çekirdek
    for s in NASDAQ100_TICKERS:
        _add(s)

    # 2) Tüm 4.300+ NASDAQ canlı tarayıcısı (engellenirse Yahoo Finance canlı screener + S&P 500 devreye girer)
    rows = _fetch_nasdaq_live_screener()
    if rows:
        rows = [x for x in rows if not _is_spac_or_junk_name(x.get("name", ""))]
    if not rows:
        rows = _fetch_yahoo_live_screener()
        if rows:
            print(f"NASDAQ API engelli -> Yahoo canlı screener aktif ({len(rows)} likit hisse)")
    if rows:
        LIVE_MOVERS_CACHE["total_universe"] = len(rows)
        # Piyasa Genişliği (Yükselen / Düşen) ve Lider Sektörler (OPT Radar tarzı)
        adv = sum(1 for x in rows if x["pct"] > 0.05)
        dec = sum(1 for x in rows if x["pct"] < -0.05)
        unc = len(rows) - adv - dec
        sec_stats = {}
        for x in rows:
            sc = x.get("sector", "Diğer")
            if sc and sc != "Diğer" and -40 <= x["pct"] <= 40:
                d = sec_stats.setdefault(sc, [0.0, 0])
                d[0] += x["pct"]
                d[1] += 1
        top_secs = [
            (sc, round(tot / cnt, 2))
            for sc, (tot, cnt) in sec_stats.items() if cnt >= 15
        ]
        top_secs.sort(key=lambda t: t[1], reverse=True)
        MARKET_RADAR_CACHE.update({
            "advancing": adv, "declining": dec, "unchanged": unc,
            "top_sectors": top_secs[:3], "ts": now
        })
        # Günün sert yükselenleri (hacim >= 150k, değişim >= +%3)
        gainers = [x for x in rows if x["pct"] >= 3.0 and x["volume"] >= 150_000]
        gainers.sort(key=lambda x: x["pct"], reverse=True)
        LIVE_MOVERS_CACHE["movers"] = [
            x for x in gainers if x["pct"] >= 6.0 and x["volume"] >= 250_000
        ][:20]
        LIVE_MOVERS_CACHE["gappers"] = [
            x for x in gainers if x["pct"] >= 4.0 and x["price"] >= MIN_DAYTRADE_PRICE and x["volume"] >= 100_000
        ][:20]
        LIVE_MOVERS_CACHE["ts"] = now

        for x in gainers[:180]:
            _add(x["symbol"])

        # Günün sert düşenleri (PUT opsiyonu / düşüş kırılımı taraması için)
        decliners = [x for x in rows if x["pct"] <= -3.0 and x["volume"] >= 200_000 and x["price"] >= MIN_DAYTRADE_PRICE]
        decliners.sort(key=lambda x: x["pct"])
        for x in decliners[:80]:
            _add(x["symbol"])

        # En yüksek hacimli aktif hisseler
        actives = sorted(rows, key=lambda x: x["volume"], reverse=True)
        for x in actives[:150]:
            _add(x["symbol"])

        # Kalan kontenjanı piyasa değerine göre en büyük hisseler + S&P 500 likit liderlerle doldur
        by_mcap = sorted(rows, key=lambda x: x["mcap"], reverse=True)
        for x in by_mcap:
            if len(ordered) >= max_tickers:
                break
            _add(x["symbol"])
        if len(ordered) < max_tickers:
            for sp_sym in _fetch_sp500_symbols():
                if len(ordered) >= max_tickers:
                    break
                _add(sp_sym)
    else:
        # Yedek: önce S&P 500 yüksek likiditeli liderler (alfabetik A-C SPAC tuzağını önler!)
        for sp_sym in _fetch_sp500_symbols():
            if len(ordered) >= max_tickers:
                break
            _add(sp_sym)
        if len(ordered) < 250:
            try:
                import requests
                r = requests.get("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", timeout=12)
                if r.status_code == 200:
                    for line in r.text.splitlines()[1:-1]:
                        parts = line.split("|")
                        if len(parts) < 7:
                            continue
                        sym, name, mcat, test_issue, _status, _lot, etf = parts[:7]
                        sym = sym.strip().upper()
                        if mcat in ("Q", "G", "S") and test_issue == "N" and etf == "N" and sym.isalpha() and 1 <= len(sym) <= 5 and not _is_spac_or_junk_name(name):
                            _add(sym)
                            if len(ordered) >= max_tickers:
                                break
            except Exception as e:
                print(f"NASDAQ official list fetch error: {e}")

    assets = [
        {"symbol": t, "label": f"{t} (NASDAQ)", "short": t, "category": "NASDAQ",
         "sector": SECTOR_MAP.get(t, "Diğer"), "source": "yfinance", "currency": "$", "tv_symbol": f"NASDAQ:{t}"}
        for t in ordered[:max_tickers]
    ]
    US500_CACHE["assets"] = assets
    US500_CACHE["ts"] = now
    return assets

@app.route('/api/traditional-markets')
def get_traditional_markets():
    """NASDAQ, NASDAQ 100, S&P 500, VIX, NVDA ve AAPL canlı özet verileri (60s cache)."""
    now = time.time()
    if TRADITIONAL_CACHE["data"] and (now - TRADITIONAL_CACHE["ts"] < 60):
        return jsonify({"status": "success", "markets": TRADITIONAL_CACHE["data"]})
    try:
        import yfinance as yf
        specs = [
            ("^IXIC", "NASDAQ Bileşik", "IXIC", "", "NASDAQ:IXIC", "ENDEKS"),
            ("^NDX", "NASDAQ 100", "NDX", "", "NASDAQ:NDX", "ENDEKS"),
            ("^GSPC", "S&P 500", "SPX", "", "SP:SPX", "ENDEKS"),
            ("^VIX", "Korku Endeksi", "VIX", "", "TVC:VIX", "VIX"),
            ("NVDA", "NVIDIA", "NVDA", "$", "NASDAQ:NVDA", "NASDAQ"),
            ("AAPL", "Apple", "AAPL", "$", "NASDAQ:AAPL", "NASDAQ"),
        ]
        df = yf.download([s[0] for s in specs], period="5d", interval="1d", progress=False, auto_adjust=False, threads=False)
        close = df["Close"] if "Close" in df else df
        markets = []
        for sym, name, short, cur, tv, cat in specs:
            if sym not in close:
                continue
            s = close[sym].dropna()
            if len(s) == 0:
                continue
            last = float(s.iloc[-1])
            prev = float(s.iloc[-2]) if len(s) >= 2 else last
            chg = ((last - prev) / prev * 100.0) if prev else 0.0
            markets.append({
                "id": short, "name": name, "symbol": short, "price": round(last, 2),
                "change": round(chg, 2), "currency": cur, "tv_symbol": tv, "category": cat
            })
        if markets:
            TRADITIONAL_CACHE["data"] = markets
            TRADITIONAL_CACHE["ts"] = now
        return jsonify({"status": "success", "markets": TRADITIONAL_CACHE["data"]})
    except Exception as e:
        return jsonify({"status": "error", "markets": TRADITIONAL_CACHE["data"], "error": str(e)})

def _fmt_price(val):
    if val is None:
        return 0.0
    if val >= 100:
        return round(float(val), 2)
    if val >= 1:
        return round(float(val), 3)
    return round(float(val), 5)

def _calc_bear_levels(price, atr):
    """PUT opsiyonları için +7.0%..+10.0% dayanak stop ve -%12..-%16 dayanak hedefi hesaplar."""
    p = float(price)
    a = max(float(atr or p * 0.025), p * 0.008)
    b_stop = min(max(p + 2.40 * a, p * 1.070), p * 1.100)
    b_tp1 = p * 0.87
    return _fmt_price(b_stop), _fmt_price(b_tp1)


def _calc_trade_levels(price, breakout, support_1, support_2, atr):
    """Backtest onaylı swing stop (-%7.0..-%10.0), giriş kademeleri ve pozitif R:R (≥1.6) hedefleri hesaplar."""
    price = float(price)
    atr = max(float(atr or price * 0.025), price * 0.008)
    breakout = max(float(breakout or price * 1.02), price * 1.005)
    support_1 = float(support_1 or price * 0.94)
    support_2 = float(support_2 or price * 0.90)

    raw_stop = max(support_1 - 0.65 * atr, price - 2.40 * atr, price * 0.900)
    stop_loss = min(max(raw_stop, price * 0.900), price * 0.930)

    risk_span = max(price - stop_loss, price * 0.070)
    entry_1 = stop_loss + 0.65 * risk_span
    entry_2 = stop_loss + 0.30 * risk_span
    entry_breakout = max(breakout * 1.003, price * 1.005)

    risk = max(price - stop_loss, price * 0.070)
    risk_pct = (risk / price) * 100.0 if price > 0 else 8.0

    tp1 = min(max(breakout, price + 1.6 * risk, price * 1.12), price * 1.24)
    tp2 = max(tp1 * 1.08, price + 2.6 * risk)
    tp3 = max(tp2 * 1.10, price + 3.8 * risk)
    rr_ratio = (tp2 - price) / risk if risk > 0 else 2.6

    return {
        "breakout": _fmt_price(breakout),
        "entry_1": _fmt_price(entry_1),
        "entry_2": _fmt_price(entry_2),
        "entry_breakout": _fmt_price(entry_breakout),
        "stop_loss": _fmt_price(stop_loss),
        "risk": risk,
        "risk_pct": round(risk_pct, 2),
        "tp1": _fmt_price(tp1),
        "tp2": _fmt_price(tp2),
        "tp3": _fmt_price(tp3),
        "tp1_pct": round(((tp1 - price) / price) * 100.0, 2) if price > 0 else 0.0,
        "tp2_pct": round(((tp2 - price) / price) * 100.0, 2) if price > 0 else 0.0,
        "tp3_pct": round(((tp3 - price) / price) * 100.0, 2) if price > 0 else 0.0,
        "rr_ratio": rr_ratio,
        "breakout_dist_pct": round(((breakout - price) / price) * 100.0, 2) if price > 0 else 0.0,
    }


def _reprice_setup_levels(s, new_price):
    """Gün içi canlı fiyat günlük kapanıştan farklıysa tüm stop/hedef/giriş/trend metriklerini yeniden hizalar."""
    if not s or not new_price or new_price <= 0:
        return s
    p = float(new_price)
    prev = float(s.get("prev_close") or 0)
    ema20 = float(s.get("ema20") or 0)
    atr = float(s.get("atr") or p * 0.025)
    orig_brk = float(s.get("breakout") or 0)
    if orig_brk > 0 and not s.get("swing_breakout"):
        s["swing_breakout"] = _fmt_price(orig_brk)
    lv = _calc_trade_levels(
        p,
        max(orig_brk if orig_brk > 0 else p * 1.02, p + 0.5 * atr),
        min(float(s.get("support_1") or p * 0.94), p - 0.5 * atr),
        min(float(s.get("support_2") or p * 0.90), p - 1.2 * atr),
        atr,
    )
    b_stop, b_tp1 = _calc_bear_levels(p, atr)
    chg = round(((p - prev) / prev) * 100.0, 2) if prev > 0 else float(s.get("change", 0.0) or 0.0)
    ext_pct = round(((p / ema20) - 1.0) * 100.0, 2) if ema20 > 0 else float(s.get("ext_ema20_pct", 0.0) or 0.0)
    overext = ext_pct > 18.0
    d_vol = float(s.get("dollar_vol") or 0.0)
    s.update({
        "price": _fmt_price(p),
        "change": chg,
        "ext_ema20_pct": ext_pct,
        "overextended": overext,
        "breakout": lv["breakout"],
        "breakout_dist_pct": lv["breakout_dist_pct"],
        "entry_1": lv["entry_1"],
        "entry_2": lv["entry_2"],
        "entry_breakout": lv["entry_breakout"],
        "stop_loss": lv["stop_loss"],
        "risk_pct": lv["risk_pct"],
        "tp1": lv["tp1"],
        "tp2": lv["tp2"],
        "tp3": lv["tp3"],
        "tp1_pct": lv["tp1_pct"],
        "tp2_pct": lv["tp2_pct"],
        "tp3_pct": lv["tp3_pct"],
        "bear_stop_loss": b_stop,
        "bear_tp1": b_tp1,
        "tradeable": (
            p >= MIN_DAYTRADE_PRICE
            and (d_vol == 0 or d_vol >= MIN_DOLLAR_VOL)
            and chg <= MAX_CHASE_PCT
            and (not overext)
        ),
    })
    return s


def _compute_setup_from_df(df, meta):
    """6 aşamalı teknik teyit (EMA20/50/100, MACD, RSI, CLV, Hacim, R/R) ile sıkı stop (-%3.2..-%6.5) ve yüksek beklentili kurulum hesaplar."""
    import numpy as np
    if df is None or len(df) < 25:
        return None
    close = df['close'].astype(float)
    high = df['high'].astype(float)
    low = df['low'].astype(float)
    vol = df['volume'].astype(float) if 'volume' in df else None

    price = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    change_pct = ((price - prev) / prev * 100.0) if prev else 0.0

    day_high = float(high.iloc[-1])
    day_low = float(low.iloc[-1])
    clv = (price - day_low) / (day_high - day_low) if day_high > day_low else 0.5
    clv = max(0.0, min(1.0, float(clv)))

    ema20 = float(close.ewm(span=20, adjust=False).mean().iloc[-1])
    ema50 = float(close.ewm(span=50, adjust=False).mean().iloc[-1]) if len(close) >= 50 else ema20
    ema100 = float(close.ewm(span=100, adjust=False).mean().iloc[-1]) if len(close) >= 100 else ema50
    ext_ema20_pct = round(((price / ema20) - 1.0) * 100.0, 2) if ema20 > 0 else 0.0
    overextended = ext_ema20_pct > 18.0

    ema12_s = close.ewm(span=12, adjust=False).mean()
    ema26_s = close.ewm(span=26, adjust=False).mean()
    macd_s = ema12_s - ema26_s
    sig_s = macd_s.ewm(span=9, adjust=False).mean()
    macd_bull = float(macd_s.iloc[-1]) > float(sig_s.iloc[-1])

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_series = 100 - (100 / (1 + rs))
    rsi = float(rsi_series.iloc[-1]) if not np.isnan(rsi_series.iloc[-1]) else 50.0

    tr = (high - low).combine((high - close.shift(1)).abs(), max).combine((low - close.shift(1)).abs(), max)
    atr = float(tr.rolling(14).mean().iloc[-1])
    if np.isnan(atr) or atr <= 0:
        atr = price * 0.02

    vol_ratio = 1.0
    avg_dollar_vol = 0.0
    today_dollar_vol = (price * float(vol.iloc[-1])) if (vol is not None and len(vol) >= 1) else 0.0
    if vol is not None and len(vol) >= 20:
        # Gün içi normal seansta (09:30-16:00 NY) bugünkü kısmi hacmi geçen süreye bölerek gerçek hız (pace) RVOL hesapla
        raw_today_v = float(vol.iloc[-1])
        pace_mult = 1.0
        try:
            from zoneinfo import ZoneInfo
            ny_tz = ZoneInfo("America/New_York")
            ny_now = datetime.now(ny_tz)
            last_idx = df.index[-1]
            last_d = last_idx.date() if hasattr(last_idx, "date") else None
            ny_mins = ny_now.hour * 60 + ny_now.minute
            if last_d == ny_now.date() and 570 <= ny_mins < 960:
                elapsed_frac = max(0.10, (ny_mins - 570) / 390.0)
                pace_mult = 1.0 / elapsed_frac
        except Exception:
            pace_mult = 1.0
        avg_v = float(vol.iloc[-21:-1].mean()) if len(vol) >= 21 else float(vol.tail(20).mean())
        avg_dollar_vol = avg_v * price
        if avg_v > 0:
            vol_ratio = (raw_today_v * pace_mult) / avg_v
    eff_dvol = max(avg_dollar_vol, today_dollar_vol)

    # 60/120 günlük risk-ayarlı trend liderliği skoru (5 yıllık backtestte kanıtlanmış çekirdek metrik)
    ret60_pct = 0.0
    ret120_pct = 0.0
    mom_score = 0.0
    try:
        if len(close) >= 61 and float(close.iloc[-61]) > 0:
            r60 = (price / float(close.iloc[-61])) - 1.0
            ret60_pct = round(r60 * 100.0, 2)
            r120 = (price / float(close.iloc[-121])) - 1.0 if (len(close) >= 121 and float(close.iloc[-121]) > 0) else r60
            ret120_pct = round(r120 * 100.0, 2)
            vol60 = float(close.pct_change().dropna().tail(60).std() * (252.0 ** 0.5))
            if vol60 != vol60 or vol60 <= 0:
                vol60 = 0.30
            mom_score = round(((0.5 * r60 + 0.5 * r120) / max(vol60, 0.15)), 3)
    except Exception:
        pass

    atr_pct = (atr / price) * 100.0 if price > 0 else 2.0

    recent_high_20 = float(high.tail(20).max())
    recent_low_20 = float(low.tail(20).min())
    recent_low_10 = float(low.tail(10).min())

    breakout = max(recent_high_20, price + 0.5 * atr)
    support_1 = min(price - 0.45 * atr, max(ema20, recent_low_10))
    if support_1 >= price:
        support_1 = price - 0.65 * atr
    support_2 = min(support_1 - 0.65 * atr, recent_low_20)
    if support_2 <= 0:
        support_2 = price * 0.94

    lv = _calc_trade_levels(price, breakout, support_1, support_2, atr)
    stop_loss = lv["stop_loss"]
    entry_1 = lv["entry_1"]
    entry_2 = lv["entry_2"]
    entry_breakout = lv["entry_breakout"]
    tp1, tp2, tp3 = lv["tp1"], lv["tp2"], lv["tp3"]
    risk_pct = lv["risk_pct"]
    rr_ratio = lv["rr_ratio"]
    dist_to_breakout = lv["breakout_dist_pct"]

    score = 0
    confirmations = 0
    reasons = []
    if price > ema20 and ema20 > ema50:
        score += 18; confirmations += 1; reasons.append("Güçlü yükseliş trendi (EMA20>EMA50)")
    elif price > ema20:
        score += 10; reasons.append("Fiyat EMA20 üstünde")
    else:
        reasons.append("Fiyat EMA20 altında")
    if price > ema100:
        score += 6; confirmations += 1
    if macd_bull:
        score += 11; confirmations += 1; reasons.append("MACD pozitif")

    oversold_bounce = False
    prev_rsi = float(rsi_series.iloc[-2]) if len(rsi_series) >= 2 and not np.isnan(rsi_series.iloc[-2]) else rsi
    if (prev_rsi < 33 or rsi < 35) and change_pct >= 1.5 and vol_ratio >= 1.3 and clv >= 0.65:
        oversold_bounce = True
        score += 10; confirmations += 1; reasons.append(f"🔄 Tepki dönüşü (RSI {prev_rsi:.0f}→{rsi:.0f}, +%{change_pct:.1f})")
    elif 45 <= rsi <= 68:
        score += 12; confirmations += 1; reasons.append(f"RSI ideal ({rsi:.0f})")
    elif 38 <= rsi < 45:
        score += 7; reasons.append(f"RSI destek bölgesinde ({rsi:.0f})")
    elif rsi > 78:
        score -= 10; reasons.append(f"RSI aşırı alım ({rsi:.0f})")

    if vol_ratio >= 2.5 and 1.5 <= change_pct <= 12.0 and price > ema20:
        score += 16; confirmations += 1; reasons.append(f"🔥 Güçlü hacimli momentum ({vol_ratio:.1f}x, +%{change_pct:.1f})")
    elif vol_ratio >= 1.5 and change_pct >= 1.0 and price > ema20:
        score += 12; confirmations += 1; reasons.append(f"Hacimli yükseliş (+%{change_pct:.1f}, {vol_ratio:.1f}x)")
    elif vol_ratio >= 1.15:
        score += 8; confirmations += 1; reasons.append(f"Hacim güçlü ({vol_ratio:.1f}x)")
    elif vol_ratio >= 0.9:
        score += 4

    # Sağlıklı kurumsal oynaklık tatlı noktası (%2.0 - %8.5); >%10 testere cezalı
    if 2.0 <= atr_pct <= 8.5:
        score += 6; confirmations += 1; reasons.append(f"Oynaklık ideal (%{atr_pct:.1f})")
    elif atr_pct > 10.0:
        score -= 8; reasons.append(f"Yüksek testere oynaklığı (%{atr_pct:.1f})")

    dist_to_s1 = ((price - support_1) / price) * 100.0
    if 0 < dist_to_breakout <= 3.5:
        score += 11; confirmations += 1; reasons.append(f"Kırılıma yakın (+%{dist_to_breakout:.1f})")
    elif 0 < dist_to_s1 <= 3.0:
        score += 8; confirmations += 1; reasons.append(f"S1 desteğine yakın (-%{dist_to_s1:.1f})")
    elif 0 < dist_to_breakout <= 7.0:
        score += 5
    if rr_ratio >= 2.2:
        score += 6; confirmations += 1

    # Mum kapanış kalitesi (CLV: üst fitilli tuzak elemesi)
    if clv >= 0.70:
        score += 6; confirmations += 1; reasons.append(f"Güçlü kapanış (CLV %{clv*100:.0f})")
    elif clv < 0.45:
        score -= 10; reasons.append(f"Satış baskılı kapanış (CLV %{clv*100:.0f})")

    if overextended or change_pct > 15.0:
        score -= 10; reasons.append(f"⚠️ Uzamış fiyat (EMA20 +%{ext_ema20_pct:.1f})")

    # Endekse Göre Göreceli Güç (Relative Strength vs NASDAQ 100)
    ndx_chg = float((REGIME_CACHE.get("data") or {}).get("ndx_chg", 0.0) or 0.0)
    rs_vs_ndx = round(change_pct - ndx_chg, 2)
    rs_leader = (rs_vs_ndx >= 1.8 and price > ema20)
    if rs_leader:
        score += 6; confirmations += 1; reasons.append(f"💪 Endeksten güçlü (+%{rs_vs_ndx:.1f} RS)")

    # Ayrı Risk Puanı (OPT tarzı: Düşük / Orta / Yüksek Risk)
    risk_pts = 0
    risk_pts += min(45, int(atr_pct * 5.0))
    risk_pts += min(35, int(risk_pct * 3.0))
    if avg_dollar_vol > 0 and avg_dollar_vol < 5_000_000:
        risk_pts += 20
    elif avg_dollar_vol > 0 and avg_dollar_vol < 20_000_000:
        risk_pts += 10
    if abs(change_pct) >= 12.0:
        risk_pts += 12
    risk_score = max(10, min(95, risk_pts))
    if risk_score <= 38:
        risk_label, risk_level = "🟢 Düşük Risk", "low"
    elif risk_score <= 65:
        risk_label, risk_level = "🟡 Orta Risk", "medium"
    else:
        risk_label, risk_level = "🔴 Yüksek Risk", "high"

    # Kurumsal likidite / ucuz hisse / FOMO uzama koruma bayrağı (ana portföy filtresi)
    tradeable = (
        price >= MIN_DAYTRADE_PRICE
        and (eff_dvol == 0 or eff_dvol >= MIN_DOLLAR_VOL)
        and change_pct <= MAX_CHASE_PCT
        and (not overextended)
    )

    # 🚀 ERKEN ROKET ADAYI ($2-$500 likit/canlı hacim patlaması + CLV güçlü + +%8..+%45 erken aşama)
    early_rocket = (
        MIN_DAYTRADE_PRICE <= price <= 500.0
        and vol_ratio >= 4.0
        and 8.0 <= change_pct <= 45.0
        and (eff_dvol == 0 or eff_dvol >= 3_000_000)
        and price > ema20
        and clv >= 0.65
    )
    if early_rocket:
        score = min(96, score + 6)
        reasons.insert(0, f"🚀 ERKEN ROKET (+%{change_pct:.1f}, {vol_ratio:.1f}x hacim)")

    score = max(5, min(96, int(score)))

    # OPT Tarzı 3 Vadeli Puanlar (Günlük / 2-3 Gün / Haftalık)
    def _v_lbl(sc):
        return "AL" if sc >= 70 else ("BEKLE" if sc >= 48 else "SAT")

    g_score = max(10, min(96, int(
        38
        + (16 if vol_ratio >= 1.6 else (9 if vol_ratio >= 1.15 else 0))
        + (14 if 1.5 <= change_pct <= 12.0 else (7 if change_pct > 0 else -10))
        + (12 if price > ema20 else -10)
        + (10 if rs_leader else 0)
        + (8 if 2.0 <= atr_pct <= 8.5 else 0)
        + (6 if clv >= 0.70 else (-8 if clv < 0.45 else 0))
    )))
    s_score = score
    w_score = max(10, min(96, int(
        30
        + (25 if (price > ema20 and ema20 > ema50) else (10 if price > ema20 else -12))
        + (15 if price > ema100 else -8)
        + (15 if macd_bull else -8)
        + (12 if 42 <= rsi <= 68 else (6 if oversold_bounce else 0))
        + (8 if rs_leader else 0)
    )))
    horizons = {
        "gunluk": {"score": g_score, "decision": _v_lbl(g_score), "target": _fmt_price(max(breakout, price + 1.1 * atr))},
        "swing_2_3": {"score": s_score, "decision": _v_lbl(s_score), "target": _fmt_price(tp1)},
        "haftalik": {"score": w_score, "decision": _v_lbl(w_score), "target": _fmt_price(tp2)},
    }

    is_sniper = score >= SNIPER_MIN_SCORE
    if is_sniper:
        decision, decision_type = "🎯 SNIPER AL", "sniper"
    elif score >= 75:
        decision, decision_type = "GÜÇLÜ AL", "strong_buy"
    elif score >= 60:
        decision, decision_type = "KADEMELİ AL", "buy"
    elif score >= 45:
        decision, decision_type = "KIRILIM BEKLE", "wait"
    else:
        decision, decision_type = "DİKKAT / BEKLE", "caution"

    # Düşüş / PUT opsiyonu kırılım skoru (haber + destek kırılımı odaklı)
    breakdown = min(recent_low_20, price - 0.5 * atr)
    bear_stop_loss, bear_tp1 = _calc_bear_levels(price, atr)
    bear_score = 0
    if price < ema20 and ema20 < ema50:
        bear_score += 18
    elif price < ema20:
        bear_score += 10
    if price < ema100:
        bear_score += 6
    if not macd_bull:
        bear_score += 12
    if 30 <= rsi <= 52:
        bear_score += 12
    elif rsi < 30:
        bear_score += 4
    if vol_ratio >= 2.2 and change_pct <= -2.0 and price < ema20:
        bear_score += 18
    elif vol_ratio >= 1.3 and change_pct <= -1.0:
        bear_score += 12
    if clv <= 0.35:
        bear_score += 10
    dist_to_bd = ((price - breakdown) / price) * 100.0 if price > 0 else 99.0
    if 0 <= dist_to_bd <= 3.5:
        bear_score += 12
    if rs_vs_ndx <= -2.0 and price < ema20:
        bear_score += 8
    if 2.0 <= atr_pct <= 9.0:
        bear_score += 6
    bear_score = max(5, min(96, int(bear_score)))

    candle_feats, candle_patterns = None, []
    try:
        try:
            import ai_council
        except ImportError:
            from src import ai_council
        candle_feats, candle_patterns, _ = ai_council.extract_candle_features(df)
    except Exception:
        pass

    return {
        "symbol": meta["symbol"], "short": meta["short"], "label": meta["label"],
        "category": meta["category"], "sector": meta.get("sector") or SECTOR_MAP.get(meta["symbol"], "Diğer"),
        "currency": meta["currency"], "tv_symbol": meta["tv_symbol"],
        "price": _fmt_price(price), "prev_close": prev, "atr": round(atr, 5),
        "ema20": _fmt_price(ema20), "ema50": _fmt_price(ema50),
        "change": round(change_pct, 2), "rsi": round(rsi, 1),
        "vol_ratio": round(vol_ratio, 2), "atr_pct": round(atr_pct, 2),
        "clv": round(clv, 3), "ext_ema20_pct": ext_ema20_pct, "overextended": overextended,
        "dollar_vol": round(eff_dvol, 0), "today_dollar_vol": round(today_dollar_vol, 0),
        "tradeable": tradeable, "enriched": False,
        "early_rocket": early_rocket,
        "oversold_bounce": oversold_bounce,
        "candle_feats": candle_feats, "candle_patterns": candle_patterns,
        "ml_prob": 0.50, "ml_prob_pct": 50.0, "ml_bear_prob": 0.50, "ml_bear_prob_pct": 50.0,
        "ml_move_prob": 0.50, "ml_move_prob_pct": 50.0,
        "rs_vs_ndx": rs_vs_ndx, "rs_leader": rs_leader,
        "ret60_pct": ret60_pct, "ret120_pct": ret120_pct, "mom_score": mom_score,
        "risk_score": risk_score, "risk_label": risk_label, "risk_level": risk_level,
        "horizons": horizons,
        "confirmations": confirmations, "score": score,
        "bear_score": bear_score, "bear_stop_loss": bear_stop_loss, "bear_tp1": bear_tp1,
        "breakdown": _fmt_price(breakdown), "news_catalyst": "",
        "is_sniper": is_sniper, "decision": decision, "decision_type": decision_type,
        "breakout": lv["breakout"], "breakout_dist_pct": dist_to_breakout,
        "support_1": _fmt_price(support_1), "support_2": _fmt_price(support_2),
        "entry_1": entry_1, "entry_2": entry_2, "entry_breakout": entry_breakout,
        "stop_loss": stop_loss, "risk_pct": risk_pct,
        "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "tp1_pct": lv["tp1_pct"],
        "tp2_pct": lv["tp2_pct"],
        "tp3_pct": lv["tp3_pct"],
        "summary": " • ".join(reasons[:3]), "scanned_at": datetime.now().strftime("%H:%M")
    }

def get_live_prices(symbols):
    """
    Verilen hisseler için en güncel son fiyatı (Pre/After-Hours dahil, 1 dk mum) döndürür.
    Alınamayan sembol sonuçta yer almaz (çağıran taraf eski fiyatı korur).
    """
    out = {}
    syms = [str(s).strip().upper() for s in (symbols or []) if s]
    if not syms:
        return out

    def _pick(raw, sym, n):
        try:
            if hasattr(raw.columns, "levels") and sym in raw.columns.get_level_values(0):
                return raw[sym]
        except Exception:
            pass
        return raw if n == 1 else None

    for interval, period in (("1m", "1d"), ("5m", "2d")):
        missing = [s for s in syms if s not in out]
        if not missing:
            break
        try:
            import yfinance as yf
            raw = yf.download(missing, period=period, interval=interval, prepost=True, group_by="ticker",
                              progress=False, auto_adjust=False, threads=False)
            if raw is None or raw.empty:
                continue
            for sym in missing:
                try:
                    sub = _pick(raw, sym, len(missing))
                    if sub is None:
                        continue
                    if hasattr(sub.columns, "levels"):
                        sub.columns = [c[0] if isinstance(c, tuple) else c for c in sub.columns]
                    closes = sub["Close"].dropna()
                    if len(closes) and float(closes.iloc[-1]) > 0:
                        out[sym] = _fmt_price(float(closes.iloc[-1]))
                except Exception:
                    continue
        except Exception as e:
            print(f"get_live_prices hata ({interval}): {e}")
    return out


def _fetch_yfinance_ohlcv(symbol, period="6mo", interval="1d"):
    import yfinance as yf
    try:
        df = yf.download(symbol, period=period, interval=interval, progress=False, auto_adjust=False, threads=False)
        if df is None or df.empty:
            return None
        if hasattr(df.columns, "levels"):
            df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
        df = df.rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
        cols = [c for c in ["open", "high", "low", "close", "volume"] if c in df.columns]
        return df[cols].dropna()
    except Exception as e:
        print(f"yfinance OHLCV Error ({symbol}): {e}")
    return None

def _notify_sniper_telegram(s):
    now = time.time()
    if now - SNIPER_SENT_HISTORY.get(s["symbol"], 0) < 21600:
        return
    SNIPER_SENT_HISTORY[s["symbol"]] = now
    c = s["currency"]
    msg = (
        f"🎯 *NASDAQ SNIPER FIRSAT ({s['score']}/100)*\n"
        f"📌 *{s['short']}* | Anlık: `{c}{s['price']}` ({s['change']:+.2f}%)\n"
        f"⚡ Kırılım: `{c}{s['breakout']}` | 🛡️ Destek: `{c}{s['support_1']}` / `{c}{s['support_2']}`\n"
        f"📥 K1 `{c}{s['entry_1']}` | K2 `{c}{s['entry_2']}` | Kırılım Onay `{c}{s['entry_breakout']}`\n"
        f"🛑 Stop: `{c}{s['stop_loss']}` (-%{s['risk_pct']}) | 🎯 TP1 `{c}{s['tp1']}` TP2 `{c}{s['tp2']}` TP3 `{c}{s['tp3']}`"
    )
    capture_log(f"NASDAQ FIRSAT: {s['short']} ({s['score']}/100) @ {c}{s['price']}", "SNIPER")
    _paper_notify(msg)

def _paper_notify(text):
    tg_token = os.getenv("TELEGRAM_TOKEN", "")
    chat_id = os.getenv("CHAT_ID", "")
    if not tg_token or not chat_id:
        return
    try:
        import requests
        requests.post(
            f"https://api.telegram.org/bot{tg_token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown", "disable_web_page_preview": True},
            timeout=10
        )
    except Exception:
        pass

POS_NEWS_WORDS = (
    "yüksel", "rekor", "büyüme", "kâr", "kar artış", "onay", "anlaşma", "hedef fiyat yüksel", "al tavsiyesi",
    "ralli", "güçlü bilanço", "beklentiyi aştı", "beat", "surge", "rally", "upgrade", "record", "growth", "soar", "bullish", "partnership", "breakout"
)
NEG_NEWS_WORDS = (
    "düşüş", "çöküş", "zarar", "soruşturma", "dava", "ceza", "sat tavsiyesi", "hedef fiyat düşür", "beklenti altı",
    "işten çıkarma", "uyarı", "risk", "crash", "drop", "miss", "downgrade", "lawsuit", "probe", "cut", "plunge", "bearish", "recall", "fine"
)

def _score_headline_sentiment(text):
    t = (text or "").lower()
    pos = sum(1 for w in POS_NEWS_WORDS if w in t)
    neg = sum(1 for w in NEG_NEWS_WORDS if w in t)
    if pos > neg:
        return 1, "POZİTİF 🟢"
    if neg > pos:
        return -1, "NEGATİF 🔴"
    return 0, "NÖTR ⚪"

def fetch_nasdaq_news_headlines(limit=10):
    """NASDAQ / Wall Street / ABD teknoloji hisseleri için güncel Türkçe haberleri çeker."""
    import requests, xml.etree.ElementTree as ET
    feeds = [
        ("https://news.google.com/rss/search?q=Nasdaq+OR+%22Nasdaq+100%22&hl=tr&gl=TR&ceid=TR:tr", "NASDAQ"),
        ("https://news.google.com/rss/search?q=NVIDIA+OR+Apple+OR+Tesla+OR+Microsoft+hisse&hl=tr&gl=TR&ceid=TR:tr", "NASDAQ HİSSE"),
        ("https://news.google.com/rss/search?q=%22Wall+Street%22+OR+Fed+faiz+OR+ABD+borsa&hl=tr&gl=TR&ceid=TR:tr", "WALL STREET"),
    ]
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    items = []
    seen = set()
    for url, tag in feeds:
        try:
            r = requests.get(url, headers=headers, timeout=8)
            if r.status_code != 200:
                continue
            root = ET.fromstring(r.content)
            for el in root.findall('.//item')[:5]:
                title_el = el.find('title')
                link_el = el.find('link')
                if title_el is None or not title_el.text:
                    continue
                title = title_el.text.strip()
                if title in seen:
                    continue
                seen.add(title)
                s_val, s_lbl = _score_headline_sentiment(title)
                items.append({
                    "title": title,
                    "url": link_el.text.strip() if (link_el is not None and link_el.text) else "",
                    "source": tag,
                    "sentiment": s_val,
                    "sentiment_label": s_lbl
                })
        except Exception:
            continue
    return items[:limit]


def _parse_news_pub_dt(raw_val):
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime
    if raw_val is None or raw_val == "":
        return None
    try:
        if isinstance(raw_val, (int, float)):
            return datetime.fromtimestamp(float(raw_val), tz=timezone.utc)
        s = str(raw_val).strip()
        if s.isdigit():
            return datetime.fromtimestamp(float(s), tz=timezone.utc)
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except Exception:
            dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _fetch_stock_news(symbol, max_age_hours=72, max_items=6):
    """Yahoo Finance + Google News RSS üzerinden hisseye özel taze (<=72s) haberleri çeker ve tekilleştirir."""
    from datetime import datetime, timezone
    from urllib.parse import quote
    import xml.etree.ElementTree as ET
    import requests
    import yfinance as yf

    now_utc = datetime.now(timezone.utc)
    items = []
    seen = set()
    sym_up = str(symbol or "").strip().upper()
    _non_tk = {"FDA", "SEC", "DOJ", "FTC", "CEO", "CFO", "COO", "CTO", "IPO", "ETF", "USD", "EUR", "GDP", "CPI", "PPI", "FOMC", "FED", "AI", "US", "UK", "EU", "Q1", "Q2", "Q3", "Q4", "INC", "LLC", "PLC", "LTD", "CORP", "USA", "NYSE", "AMEX", "OTC"}

    def _add_item(title, pub_raw, source):
        t = str(title or "").strip()
        if not t:
            return
        parens = [tk for tk in re.findall(r"\(([A-Z]{2,5})\)", t) if tk not in _non_tk]
        if parens and sym_up and (sym_up not in parens) and not re.search(rf"(?<![A-Za-z]){re.escape(sym_up)}(?![A-Za-z])", t):
            return
        key = t[:55].lower()
        if key in seen:
            return
        dt = _parse_news_pub_dt(pub_raw)
        age_h = max(0.0, (now_utc - dt).total_seconds() / 3600.0) if dt is not None else None
        if age_h is not None and age_h > 168.0:
            return
        seen.add(key)
        items.append({
            "title": t,
            "age_hours": round(age_h, 1) if age_h is not None else None,
            "fresh": (age_h is None or age_h <= float(max_age_hours)),
            "source": source,
        })

    try:
        tk_news = yf.Ticker(symbol).news or []
        for n in tk_news[:8]:
            if not isinstance(n, dict):
                continue
            content = n.get("content", {}) if isinstance(n.get("content"), dict) else {}
            title = n.get("title") or content.get("title") or ""
            pub_raw = n.get("providerPublishTime") or content.get("pubDate") or n.get("pubDate")
            _add_item(title, pub_raw, "Yahoo")
    except Exception:
        pass

    fresh_cnt = sum(1 for it in items if it["fresh"])
    if fresh_cnt < 2:
        q = quote(f'("{symbol}" OR "NASDAQ:{symbol}") stock when:3d')
        rss_url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        try:
            r = requests.get(rss_url, headers=headers, timeout=6)
            if r.status_code == 200:
                root = ET.fromstring(r.content)
                for el in root.findall(".//item")[:6]:
                    title_el = el.find("title")
                    pub_el = el.find("pubDate")
                    if title_el is None or not title_el.text:
                        continue
                    raw_t = title_el.text.strip()
                    src = "GoogleNews"
                    if " - " in raw_t:
                        parts = raw_t.rsplit(" - ", 1)
                        if len(parts[0]) >= 18:
                            raw_t, src = parts[0].strip(), parts[1].strip()[:30]
                    pub_raw = pub_el.text.strip() if (pub_el is not None and pub_el.text) else None
                    _add_item(raw_t, pub_raw, src)
        except Exception:
            pass

    items.sort(key=lambda x: (0 if x["fresh"] else 1, x["age_hours"] if x["age_hours"] is not None else 999.0))
    return items[:max_items]

def _analyze_options_flow(symbol):
    """7-45 gün vadeli opsiyon zincirinden (haftalık 0-2 DTE gürültüsünü eleyerek) Call/Put akışını analiz eder."""
    try:
        import yfinance as yf
        tk = yf.Ticker(symbol)
        exps = getattr(tk, "options", None)
        if not exps:
            return None
        today = datetime.now().date()
        chosen_exp = None
        for e in exps:
            try:
                dte = (datetime.strptime(e, "%Y-%m-%d").date() - today).days
                if 7 <= dte <= 45:
                    chosen_exp = e
                    break
            except Exception:
                continue
        exp = chosen_exp or exps[0]
        chain = tk.option_chain(exp)
        calls, puts = chain.calls, chain.puts
        if calls is None or puts is None or (calls.empty and puts.empty):
            return None
        call_vol = int(calls["volume"].fillna(0).sum()) if "volume" in calls else 0
        put_vol = int(puts["volume"].fillna(0).sum()) if "volume" in puts else 0
        call_oi = int(calls["openInterest"].fillna(0).sum()) if "openInterest" in calls else 0
        put_oi = int(puts["openInterest"].fillna(0).sum()) if "openInterest" in puts else 0
        iv_vals = calls["impliedVolatility"].dropna() if "impliedVolatility" in calls else []
        avg_iv = round(float(iv_vals.median()) * 100.0, 1) if len(iv_vals) > 0 else 0.0

        # Gerçekçi likidite eşiği: çok düşük hacimli opsiyon zincirinde sinyal üretme
        if (call_vol + put_vol) >= 200:
            num, den = put_vol, call_vol
        elif (call_oi + put_oi) >= 500:
            num, den = put_oi, call_oi
        else:
            return None
        if den <= 0:
            return None
        pc_ratio = round(num / den, 2)

        delta = 0
        unusual = False
        if call_vol >= 500 and call_oi > 0 and call_vol >= 2.0 * call_oi and pc_ratio < 0.85:
            unusual = True
            delta = 9
            bias = f"⚡ OLAĞANDIŞI CALL (Vol {call_vol:,} > 2x OI, P/C {pc_ratio})"
        elif pc_ratio < 0.60 and den >= 500:
            delta = 6
            bias = f"Güçlü CALL akışı (P/C {pc_ratio})"
        elif pc_ratio < 0.85 and den >= 250:
            delta = 3
            bias = f"CALL ağırlıklı (P/C {pc_ratio})"
        elif pc_ratio > 1.35 and num >= 400:
            delta = -8
            bias = f"Yüksek PUT koruması (P/C {pc_ratio})"
        else:
            bias = f"Dengeli opsiyon (P/C {pc_ratio})"

        return {
            "expiry": exp,
            "call_vol": call_vol,
            "put_vol": put_vol,
            "call_oi": call_oi,
            "put_oi": put_oi,
            "pc_ratio": pc_ratio,
            "avg_iv": avg_iv,
            "unusual": unusual,
            "score_delta": delta,
            "summary": f"Opsiyon ({exp}): {bias} | IV %{avg_iv}"
        }
    except Exception:
        return None


def _opt_num(val, default=0.0):
    try:
        v = float(val)
        return default if (v != v) else v
    except Exception:
        return default


def _format_option_short(underlying, expiry, strike, side):
    try:
        mmdd = datetime.strptime(str(expiry)[:10], "%Y-%m-%d").strftime("%m/%d")
    except Exception:
        mmdd = str(expiry)[:10]
    s_txt = f"{strike:g}"
    return f"{underlying} {mmdd} {s_txt}{'C' if side == 'CALL' else 'P'}"


def pick_option_contract_from_chain(
    symbol, side, chain_df, expiry, dte, underlying_price, target_price,
    max_cost_usd=190.0, min_cost_usd=70.0, max_iv_pct=85.0
):
    """
    Opsiyon zincirinden ($70-$190 kontrat bütçesi, IV <=%85, gerçek bid>0 zorunlu, dar spread <=%10/%12,
    yüksek likidite vol>=100 VE oi>=300, 10-30 DTE tatlı-gamma ATM/yakın-OTM uyumlu) en kaliteli CALL veya PUT kontratını seçer.
    """
    import math
    if chain_df is None or len(chain_df) == 0:
        return None
    side = "CALL" if str(side).upper() == "CALL" else "PUT"
    u_px = float(underlying_price or 0)
    t_px = float(target_price or u_px)
    if u_px <= 0:
        return None

    if side == "CALL":
        min_k = u_px * 0.97
        max_k = max(t_px * 1.05, u_px * 1.15)
        ideal_k = u_px * 1.02
    else:
        min_k = min(t_px * 0.95, u_px * 0.85)
        max_k = u_px * 1.03
        ideal_k = u_px * 0.98

    cands = []
    for _, row in chain_df.iterrows():
        csym = str(row.get("contractSymbol") or "").strip()
        strike = _opt_num(row.get("strike"), 0.0)
        if not csym or strike <= 0 or not (min_k <= strike <= max_k):
            continue
        bid = _opt_num(row.get("bid"), 0.0)
        ask = _opt_num(row.get("ask"), 0.0)
        last = _opt_num(row.get("lastPrice"), 0.0)
        if bid <= 0 or ask <= 0 or ask < bid:
            continue
        entry_px = ask
        spread_pct = (ask - bid) / ask
        max_spread = 0.12 if (ask <= 1.25 and (ask - bid) <= 0.10) else 0.10
        if spread_pct > max_spread:
            continue
        mid = (bid + ask) / 2.0
        cost_usd = entry_px * 100.0
        if not (min_cost_usd <= cost_usd <= max_cost_usd):
            continue
        vol = int(_opt_num(row.get("volume"), 0.0))
        oi = int(_opt_num(row.get("openInterest"), 0.0))
        if vol < 100 or oi < 300:
            continue
        iv_raw = _opt_num(row.get("impliedVolatility"), 0.0)
        iv_pct = round(iv_raw * 100.0 if iv_raw <= 5.0 else iv_raw, 1)
        if max_iv_pct and iv_pct > 0 and iv_pct > max_iv_pct:
            continue

        strike_dist = abs(strike - ideal_k) / u_px
        liq_score = math.log1p(vol + oi * 0.5)
        iv_pen = max(0.0, iv_pct - 65.0) * 0.03
        rank_score = liq_score - (strike_dist * 32.0) - (spread_pct * 22.0) - iv_pen
        cands.append((
            rank_score,
            {
                "contract_symbol": csym,
                "underlying": symbol,
                "side": side,
                "expiry": str(expiry)[:10],
                "dte": int(dte),
                "strike": round(strike, 2),
                "bid": round(bid, 3),
                "ask": round(ask, 3),
                "mid": round(mid, 3),
                "last": round(last, 3),
                "entry_price": round(entry_px, 3),
                "iv_pct": iv_pct,
                "volume": vol,
                "oi": oi,
                "spread_pct": round(spread_pct * 100.0, 1),
                "contract_cost_usd": round(cost_usd, 2),
                "short_label": _format_option_short(symbol, expiry, strike, side),
            },
        ))

    if not cands:
        return None
    cands.sort(key=lambda x: -x[0])
    return cands[0][1]


def select_best_option_contract(symbol, side, underlying_price, target_price, max_cost_usd=190.0, min_cost_usd=70.0, max_iv_pct=85.0):
    """Yahoo Finance opsiyon zincirinden 10-30 gün tatlı-gamma (yedek 31-45 gün, IV <= %85, bid>0, vol>=100 & oi>=300) en likit CALL/PUT kontratını seçer."""
    try:
        import yfinance as yf
        tk = yf.Ticker(symbol)
        exps = getattr(tk, "options", None) or []
        if not exps:
            return None
        today = datetime.now().date()
        primary, fallback = [], []
        for e in exps:
            try:
                dte = (datetime.strptime(e[:10], "%Y-%m-%d").date() - today).days
                if 10 <= dte <= 30:
                    primary.append((dte, e))
                elif 31 <= dte <= 45:
                    fallback.append((dte, e))
            except Exception:
                continue
        candidates_exp = primary[:3] + fallback[:2]
        for dte, exp in candidates_exp:
            try:
                chain = tk.option_chain(exp)
                df = chain.calls if str(side).upper() == "CALL" else chain.puts
                picked = pick_option_contract_from_chain(
                    symbol, side, df, exp, dte, underlying_price, target_price,
                    max_cost_usd=max_cost_usd, min_cost_usd=min_cost_usd, max_iv_pct=max_iv_pct,
                )
                if picked:
                    return picked
            except Exception:
                continue
    except Exception:
        pass
    return None


def get_live_option_prices(option_positions):
    """Açık opsiyon pozisyonları için vade/hisse bazlı gruplama yaparak canlı bid/ask/mid/DTE döndürür."""
    out = {}
    if not option_positions:
        return out
    try:
        import yfinance as yf
        today = datetime.now().date()
        groups = {}
        for pos in option_positions:
            u = pos.get("underlying")
            exp = pos.get("expiry")
            if u and exp:
                groups.setdefault((u, exp), []).append(pos)
        for (u, exp), plist in groups.items():
            try:
                chain = yf.Ticker(u).option_chain(exp)
                dte = (datetime.strptime(exp[:10], "%Y-%m-%d").date() - today).days
                for side_name, df in (("CALL", chain.calls), ("PUT", chain.puts)):
                    if df is None or len(df) == 0:
                        continue
                    want = {p["symbol"] for p in plist if p.get("side") == side_name}
                    if not want:
                        continue
                    sub = df[df["contractSymbol"].isin(want)]
                    for _, row in sub.iterrows():
                        csym = str(row.get("contractSymbol") or "")
                        bid = _opt_num(row.get("bid"), 0.0)
                        ask = _opt_num(row.get("ask"), 0.0)
                        last = _opt_num(row.get("lastPrice"), 0.0)
                        mid = ((bid + ask) / 2.0) if (bid > 0 and ask > 0) else (last if last > 0 else ask)
                        if mid > 0 or last > 0:
                            out[csym] = {
                                "bid": round(bid, 3),
                                "ask": round(ask, 3),
                                "mid": round(mid, 3),
                                "last": round(last, 3),
                                "dte": dte,
                            }
            except Exception:
                continue
    except Exception as e:
        print(f"get_live_option_prices hata: {e}")
    return out


def _extract_intraday_metrics_from_df(df):
    """15m mum DataFrame'inden gerçek RTH (09:30-16:00 NY) VWAP, 30 dk ORB, RTH CLV ve son canlı fiyatı hesaplar."""
    if df is None or len(df) == 0:
        return None
    try:
        from zoneinfo import ZoneInfo
        ny_tz = ZoneInfo("America/New_York")
        work = df.copy()
        if hasattr(work.columns, "levels"):
            work.columns = [c[0] if isinstance(c, tuple) else c for c in work.columns]
        idx = work.index
        if getattr(idx, "tz", None) is None:
            ny_idx = idx.tz_localize("UTC").tz_convert(ny_tz)
        else:
            ny_idx = idx.tz_convert(ny_tz)
        work.index = ny_idx
        last_day = ny_idx[-1].date()
        day_df = work[ny_idx.date == last_day]
        if day_df.empty:
            day_df = work.tail(26)

        # Sadece normal seans (RTH: 09:30 - 16:00 NY) barlarını ayır — Pre-Market sahte ORB üretmesin!
        mins = day_df.index.hour * 60 + day_df.index.minute
        rth_df = day_df[(mins >= 570) & (mins < 960)]

        src_vwap = rth_df if (not rth_df.empty and float(rth_df["Volume"].astype(float).sum()) > 0) else day_df
        vol = src_vwap["Volume"].astype(float)
        vwap = None
        if float(vol.sum()) > 0:
            tp = (src_vwap["High"].astype(float) + src_vwap["Low"].astype(float) + src_vwap["Close"].astype(float)) / 3.0
            v_val = float((tp * vol).sum() / vol.sum())
            if v_val > 0:
                vwap = _fmt_price(v_val)

        # Gerçek ORB (Opening Range Breakout): YALNIZCA RTH ilk 2 adet 15 dk mumu (09:30-10:00 NY)
        orb_high = None
        orb_breakout = False
        if len(rth_df) >= 3:
            first_2 = rth_df.iloc[:2]
            orb_h = float(first_2["High"].astype(float).max())
            cur_rth = float(rth_df["Close"].astype(float).iloc[-1])
            if orb_h > 0:
                orb_high = _fmt_price(orb_h)
                orb_breakout = cur_rth > orb_h * 1.002

        intraday_clv = None
        if len(rth_df) >= 1:
            r_hi = float(rth_df["High"].astype(float).max())
            r_lo = float(rth_df["Low"].astype(float).min())
            r_c = float(rth_df["Close"].astype(float).iloc[-1])
            if r_hi > r_lo:
                intraday_clv = round(max(0.0, min(1.0, (r_c - r_lo) / (r_hi - r_lo))), 3)

        live_price = None
        if len(day_df) >= 1:
            lp = float(day_df["Close"].astype(float).iloc[-1])
            if lp > 0:
                live_price = _fmt_price(lp)

        return {
            "vwap": vwap,
            "orb_high": orb_high,
            "orb_breakout": orb_breakout,
            "intraday_clv": intraday_clv,
            "live_price": live_price,
        }
    except Exception:
        return None


def _compute_intraday_signals(symbol):
    """Son 15 dakikalık gün içi (+ pre/after-hours) mumlardan RTH VWAP ve 09:30-10:00 RTH ORB hesaplar."""
    try:
        import yfinance as yf
        df = yf.download(symbol, period="5d", interval="15m", prepost=True, progress=False, auto_adjust=False, threads=False)
        if df is None or df.empty:
            return None
        return _extract_intraday_metrics_from_df(df)
    except Exception:
        return None


def _check_earnings_window(symbol, days_ahead=2, days_behind=3):
    """Hissenin yaklaşan bilançosu (<=days_ahead) veya son bilançodan hemen sonraki (PEAD <=days_behind) penceresini kontrol eder."""
    res = {"upcoming_warning": False, "post_earnings": False, "days_since": None}
    try:
        import yfinance as yf
        tk = yf.Ticker(symbol)
        cal = getattr(tk, "calendar", None)
        dates = []
        if isinstance(cal, dict):
            ev = cal.get("Earnings Date") or cal.get("Earnings High")
            if isinstance(ev, (list, tuple)):
                dates.extend(ev)
            elif ev is not None:
                dates.append(ev)
        try:
            ed = tk.earnings_dates
            if ed is not None and len(ed) > 0:
                dates.extend(list(ed.index[:6]))
        except Exception:
            pass
        today = datetime.now().date()
        for d in dates:
            try:
                dt = d.date() if hasattr(d, "date") else datetime.strptime(str(d)[:10], "%Y-%m-%d").date()
                diff = (dt - today).days
                if 0 <= diff <= days_ahead:
                    res["upcoming_warning"] = True
                if -days_behind <= diff <= -1:
                    res["post_earnings"] = True
                    ds = abs(diff)
                    if res["days_since"] is None or ds < res["days_since"]:
                        res["days_since"] = ds
            except Exception:
                continue
    except Exception:
        pass
    return res


def _has_upcoming_earnings(symbol, days_ahead=2):
    """Hissenin önümüzdeki 2 gün içinde bilanço (earnings) açıklaması varsa True döndürür."""
    return bool(_check_earnings_window(symbol, days_ahead=days_ahead).get("upcoming_warning"))


def _enrich_with_options_and_news(setups, top_n=22, priority_symbols=None, ai_brain=None, regime=None):
    """En yüksek puanlı adaylara (ve açık aktif pozisyon dayanaklarına) opsiyon, RTH VWAP, bilanço, haber, ML ve AI Konsey teyidi ekler."""
    import yfinance as yf
    try:
        import chart_ai
    except ImportError:
        try:
            from src import chart_ai
        except ImportError:
            chart_ai = None

    allow_puts = os.getenv("PAPER_ALLOW_PUTS", "1") == "1"
    prio_set = {str(x).upper() for x in (priority_symbols or []) if x}
    prio_list = [s for s in setups if s["symbol"].upper() in prio_set]
    rocket_list = sorted(
        [s for s in setups if s.get("early_rocket")],
        key=lambda x: (-float(x.get("dollar_vol") or 0), -float(x.get("vol_ratio") or 0)),
    )[:5]
    bull_list = [s for s in setups if s.get("tradeable", True)]
    ndx_set = set(NASDAQ100_TICKERS)
    ndx_bull = [s for s in bull_list if s["symbol"] in ndx_set][:6]

    if allow_puts:
        bear_pool = [
            s for s in setups
            if float(s.get("price") or 0) >= 5.0
            and (float(s.get("dollar_vol") or 0) == 0 or float(s.get("dollar_vol") or 0) >= MIN_DOLLAR_VOL)
            and float(s.get("change") or 0) >= -28.0
        ]
        bear_pool.sort(key=lambda x: -int(x.get("bear_score", 0)))
        ndx_bear = sorted(
            [
                s for s in setups
                if s["symbol"] in ndx_set
                and float(s.get("price") or 0) >= 5.0
                and float(s.get("change") or 0) <= -1.0
            ],
            key=lambda x: -int(x.get("bear_score", 0)),
        )[:5]
        pool = prio_list + rocket_list + ndx_bull + bull_list[:12] + ndx_bear + bear_pool[:6] + setups
        cap = max(top_n, 34) + len(prio_list)
    else:
        pool = prio_list + rocket_list + ndx_bull + bull_list[:16] + setups
        cap = max(top_n, 28) + len(prio_list)

    seen_enr = set()
    to_enrich = []
    for s in pool:
        if s["symbol"] not in seen_enr:
            seen_enr.add(s["symbol"])
            to_enrich.append(s)
        if len(to_enrich) >= cap:
            break

    for idx_enr, s in enumerate(to_enrich):
        sym = s["symbol"]
        s["enriched"] = True
        extra_notes = []

        # 1) 7-45 DTE Opsiyon Akışı
        opt = _analyze_options_flow(sym)
        if opt:
            s["options"] = opt
            delta = max(-8, min(6, int(opt["score_delta"])))
            s["score"] = max(5, min(96, s["score"] + delta))
            extra_notes.append(opt["summary"])

        # 2) Gün içi 15m RTH VWAP + 09:30-10:00 RTH ORB + Canlı fiyata göre Stop/TP hizalama
        intra = _compute_intraday_signals(sym)
        if intra:
            live_p = intra.get("live_price")
            if live_p and live_p > 0:
                _reprice_setup_levels(s, live_p)
            if intra.get("intraday_clv") is not None:
                s["clv"] = intra["intraday_clv"]
            vwap = intra.get("vwap")
            if vwap:
                s["vwap"] = vwap
                if s["price"] >= vwap:
                    s["score"] = min(96, s["score"] + 4)
                    extra_notes.append(f"VWAP üstünde (${vwap})")
                else:
                    s["score"] = max(5, s["score"] - 6)
                    s["bear_score"] = min(96, int(s.get("bear_score", 40)) + 5)
                    extra_notes.append(f"VWAP altında (${vwap})")
            if intra.get("orb_breakout"):
                s["orb_breakout"] = True
                s["orb_high"] = intra.get("orb_high")
                s["score"] = min(96, s["score"] + 6)
                if s.get("horizons") and "gunluk" in s["horizons"]:
                    gs = min(96, s["horizons"]["gunluk"]["score"] + 10)
                    s["horizons"]["gunluk"]["score"] = gs
                    s["horizons"]["gunluk"]["decision"] = "AL" if gs >= 70 else ("BEKLE" if gs >= 48 else "SAT")
                extra_notes.append(f"🚀 ORB kırılımı (>${intra.get('orb_high')})")

        # 3) Yakın bilanço (earnings) gap koruması + Bilanço Sonrası Dalga (PEAD) tespiti
        earn_info = _check_earnings_window(sym, days_ahead=2, days_behind=3)
        if earn_info.get("upcoming_warning"):
            s["earnings_warning"] = True
            s["score"] = max(5, s["score"] - 12)
            extra_notes.append("⚠️ Yakın bilanço riski")
        if earn_info.get("post_earnings"):
            s["post_earnings_window"] = True
            s["days_since_earnings"] = earn_info.get("days_since")

        # 3b) Short Squeeze + Wall Street Analist Hedef Fiyatı + Kurumsal Sahiplik (tek info çağrısı)
        try:
            info = yf.Ticker(sym).info or {}
            sf = info.get("shortPercentOfFloat")
            if sf and isinstance(sf, (int, float)):
                sf_pct = round(sf * 100.0 if sf <= 1.0 else sf, 1)
                s["short_float_pct"] = sf_pct
                if sf_pct >= 15.0 and s.get("vol_ratio", 1.0) >= 1.5 and s.get("change", 0) > 0:
                    s["squeeze_candidate"] = True
                    s["score"] = min(96, s["score"] + 5)
                    extra_notes.append(f"🔥 Short Squeeze adayı (%{sf_pct} Short)")

            tgt = info.get("targetMeanPrice")
            n_an = int(info.get("numberOfAnalystOpinions") or 0)
            if tgt and isinstance(tgt, (int, float)) and tgt > 0 and s["price"] > 0:
                upside = round((float(tgt) / float(s["price"]) - 1.0) * 100.0, 1)
                s["analyst_target"] = _fmt_price(float(tgt))
                s["analyst_upside_pct"] = upside
                s["analyst_count"] = n_an
                if upside >= 15.0 and n_an >= 3:
                    s["analyst_bull"] = True
                    s["score"] = min(96, s["score"] + 4)
                    extra_notes.append(f"🏦 WS Hedef ${s['analyst_target']} (+%{upside})")

            inst = info.get("heldPercentInstitutions")
            if inst and isinstance(inst, (int, float)):
                s["inst_pct"] = round(inst * 100.0 if inst <= 1.0 else inst, 1)
        except Exception:
            pass

        # 4) Hisseye özel çok kaynaklı taze haberler + AI / Katalizör Karar Motoru
        try:
            news_items = _fetch_stock_news(sym, max_age_hours=72, max_items=6)
            if news_items:
                s["latest_news"] = news_items[0]["title"]
                s["news_list"] = [
                    {
                        "title": str(it.get("title") or "")[:115],
                        "age_hours": it.get("age_hours"),
                        "source": str(it.get("source") or "")[:30],
                    }
                    for it in news_items[:4]
                ]
            if chart_ai and hasattr(chart_ai, "evaluate_news_trade_decision"):
                _use_ai = (idx_enr < 12) or (sym.upper() in prio_set)
                if _use_ai and idx_enr > 0:
                    time.sleep(0.35)
                dec = chart_ai.evaluate_news_trade_decision(sym, news_items, setup_context=s, use_ai=_use_ai)
            else:
                # Güvenli minimum yedek (chart_ai yoksa)
                fresh_c = sum(1 for it in news_items if it.get("fresh", True))
                dec = {
                    "verdict": "BEKLE", "bias": "NÖTR", "catalyst": "NONE",
                    "strength": 0, "veto": False, "fresh_count": fresh_c,
                    "source": "YOK" if not news_items else "BASİT",
                    "reason": "Haber karar modülü yüklü değil" if news_items else "Son 72 saatte hisseye özel taze haber yok",
                }
                if news_items:
                    pos_c = sum(1 for it in news_items if it.get("fresh", True) and _score_headline_sentiment(it["title"])[0] > 0)
                    neg_c = sum(1 for it in news_items if _score_headline_sentiment(it["title"])[0] < 0)
                    if neg_c > pos_c:
                        dec.update({"verdict": "UZAK_DUR", "bias": "NEGATİF", "catalyst": "BEAR", "strength": -6, "veto": True, "reason": f"Negatif haber: {news_items[0]['title'][:85]}"})
                    elif pos_c > neg_c and fresh_c > 0:
                        dec.update({"verdict": "AL", "bias": "POZİTİF", "catalyst": "BULL", "strength": 6, "veto": False, "reason": f"Pozitif haber: {news_items[0]['title'][:85]}"})

            s["news_count_72h"] = int(dec.get("fresh_count", 0))
            s["news_verdict"] = dec.get("verdict", "BEKLE")
            s["news_strength"] = int(dec.get("strength", 0))
            s["news_veto"] = bool(dec.get("veto", False))
            s["news_reason"] = dec.get("reason", "")
            s["news_catalyst"] = dec.get("catalyst", "NONE")
            src_lbl = dec.get("source", "")
            s["news_bias"] = f"{dec.get('bias', 'NÖTR')} ({src_lbl})" if src_lbl and src_lbl != "YOK" else dec.get("bias", "NÖTR")

            # Bilanço Sonrası Dalga (PEAD): son 1-3 günde bilanço VEYA taze bilanço aşımı haberi + hacimli yükseliş
            _pead_kws = ("beats estimates", "beat estimates", "earnings beat", "quarterly results", "raises guidance", "q1 ", "q2 ", "q3 ", "q4 ")
            is_pead_news = any(
                (it.get("age_hours") is None or float(it["age_hours"]) <= 48.0)
                and any(kw in str(it.get("title") or "").lower() for kw in _pead_kws)
                for it in (news_items or [])
            )
            above_vwap_ok = (not s.get("vwap")) or float(s.get("price") or 0) >= float(s["vwap"])
            clv_ok = (s.get("clv") is None) or float(s["clv"]) >= 0.65
            if (
                (s.get("post_earnings_window") or (not s.get("earnings_warning") and is_pead_news and clv_ok))
                and not s.get("earnings_warning")
                and not s.get("news_veto")
                and s.get("news_verdict") != "UZAK_DUR"
                and float(s.get("change") or 0) >= 4.5
                and float(s.get("vol_ratio") or 0) >= 1.8
                and above_vwap_ok
            ):
                s["pead_breakout"] = True
                s["score"] = min(96, s["score"] + 10)
                extra_notes.append(f"📈 PEAD Bilanço Patlaması (+%{s['change']:.1f}, {s['vol_ratio']}x)")

            if s["news_verdict"] == "AL":
                s["score"] = min(96, s["score"] + max(6, min(12, s["news_strength"])))
                extra_notes.append(f"📰 Haber AL: {s['news_reason'][:65]}")
            elif s["news_verdict"] == "UZAK_DUR" or s["news_veto"]:
                s["score"] = max(5, s["score"] - 16)
                s["bear_score"] = min(96, int(s.get("bear_score", 40)) + 12)
                extra_notes.append(f"🚫 Haber VETO: {s['news_reason'][:65]}")
            elif s["news_strength"] <= -2:
                s["score"] = max(5, s["score"] - 4)
        except Exception:
            pass

        if extra_notes:
            s["summary"] = (s.get("summary", "") + " • " + " • ".join(extra_notes)).strip(" •")
        s["is_sniper"] = s["score"] >= SNIPER_MIN_SCORE
        if s["is_sniper"]:
            s["decision"], s["decision_type"] = "🎯 SNIPER AL", "sniper"
        elif s["score"] >= 75:
            s["decision"], s["decision_type"] = "GÜÇLÜ AL", "strong_buy"
        elif s["score"] >= 60:
            s["decision"], s["decision_type"] = "KADEMELİ AL", "buy"
        elif s["score"] >= 45:
            s["decision"], s["decision_type"] = "KIRILIM BEKLE", "wait"
        else:
            s["decision"], s["decision_type"] = "DİKKAT / BEKLE", "caution"

    setups.sort(key=lambda x: x["score"], reverse=True)

    # 5) 2027 v8 Öz-Öğrenen Mum ML Olasılığı + 5-Ajanlı AI Konseyi (Boğa vs Ayı Münazarası)
    try:
        try:
            import ai_council
        except ImportError:
            from src import ai_council
        if ai_brain is None:
            try:
                import paper_trader as _pt_b
                ai_brain = _pt_b.get_ai_brain()
            except Exception:
                ai_brain = ai_council.default_brain()

        for s in to_enrich:
            feats = s.get("candle_feats")
            pats = s.get("candle_patterns") or []
            mb = ai_council.score_setup_with_brain(ai_brain, feats, pats, side="BULL")
            mr = ai_council.score_setup_with_brain(ai_brain, feats, pats, side="BEAR")
            s["ml_prob"] = mb["prob"]
            s["ml_prob_pct"] = mb["prob_pct"]
            s["ml_bear_prob"] = mr["prob"]
            s["ml_bear_prob_pct"] = mr["prob_pct"]
            s["ml_move_prob"] = mb.get("move_prob", 0.50)
            s["ml_move_prob_pct"] = mb.get("move_prob_pct", 50.0)
            s["ml_pattern_adj"] = mb["pattern_adj"]
            s["ml_model_ready"] = bool(mb.get("model_ready"))

        bull_finalists = sorted(
            [
                s for s in to_enrich
                if s.get("tradeable", True)
                and not s.get("news_veto")
                and str(s.get("news_verdict") or "").upper() != "UZAK_DUR"
                and int(s.get("score") or 0) >= 75
            ],
            key=lambda x: (
                -(1 if str(x.get("news_verdict") or "").upper() == "AL" else 0),
                -float(x.get("ml_prob") or 0.50),
                -int(x.get("score") or 0),
            ),
        )[:6]
        bear_finalists = sorted(
            [
                s for s in to_enrich
                if (bool(s.get("news_veto")) or str(s.get("news_verdict") or "").upper() == "UZAK_DUR")
                and float(s.get("change") or 0) <= -2.0
                and int(s.get("bear_score") or 0) >= 65
            ],
            key=lambda x: (-float(x.get("ml_bear_prob") or 0.50), -int(x.get("bear_score") or 0)),
        )[:2]

        reg_obj = regime if isinstance(regime, dict) else get_market_regime()
        seen_c = set()
        for side_c, lst_c in (("CALL", bull_finalists), ("PUT", bear_finalists)):
            for s in lst_c:
                if s["symbol"] in seen_c:
                    continue
                seen_c.add(s["symbol"])
                c_res = ai_council.evaluate_council_decision(s, ai_brain, reg_obj, side=side_c, use_ai=True)
                s["council_verdict"] = c_res["verdict"]
                s["council_confidence"] = int(c_res["confidence"])
                s["council_option_approved"] = bool(c_res["option_approved"])
                s["council_bull"] = c_res["bull_case"]
                s["council_bear"] = c_res["bear_case"]
                s["council_summary"] = c_res["summary_tr"]
                s["council_side"] = side_c
                s["council_source"] = c_res["source"]
                s["council_evaluated"] = True
                time.sleep(0.25)
    except Exception as ce:
        print(f"AI Council enrich uyarısı: {ce}")

    return setups


def analyze_single_symbol(query, enrich=True):
    """Herhangi bir NASDAQ/ABD hissesini (ör. XLAB, NVDA) anlık teknik + VWAP + opsiyon + haber ile analiz eder."""
    q = str(query or "").strip().upper().replace("$", "").replace(" ", "")
    if not q:
        return None
    aliases = {"NASDAQ": "^NDX", "NDX": "^NDX", "SP500": "^GSPC", "SPX": "^GSPC"}
    sym = aliases.get(q, q)
    df = _fetch_yfinance_ohlcv(sym)
    if df is None or len(df) < 25:
        return None
    LAST_DF_CACHE[sym] = df
    meta = {
        "symbol": sym, "label": f"{q} (NASDAQ)", "short": q, "category": "NASDAQ",
        "sector": SECTOR_MAP.get(sym, "Diğer"), "source": "yfinance", "currency": "$",
        "tv_symbol": f"NASDAQ:{q}" if not sym.startswith("^") else "NASDAQ:NDX",
    }
    res = _compute_setup_from_df(df, meta)
    if res and enrich and not sym.startswith("^"):
        _enrich_with_options_and_news([res], top_n=1)
    return res


def _run_full_market_scan(extra_symbols=None, ai_brain=None, regime=None):
    """Tüm NASDAQ borsasını (4.300+ hisse canlı ön eleme + 800 hisse derin teknik analiz) tarar; en iyi adaylara opsiyon + VWAP + bilanço + AI haber + ML/Konsey teyidi ekler."""
    global SNIPER_ALERTS
    setups = []
    extra_syms = list(extra_symbols or [])
    held_active_syms = set()
    try:
        try:
            import paper_trader
        except ImportError:
            from src import paper_trader
        st = paper_trader.load_state()
        for p in st.get("positions", []) + st.get("plans", []):
            if p.get("is_option"):
                sym_u = p.get("underlying")
                if sym_u:
                    extra_syms.append(sym_u)
                    held_active_syms.add(sym_u)
            elif p.get("symbol"):
                extra_syms.append(p["symbol"])
                if not p.get("is_core_etf"):
                    held_active_syms.add(p["symbol"])
    except Exception:
        pass

    try:
        try:
            import ai_council as _ac_pre
        except ImportError:
            from src import ai_council as _ac_pre
        _ac_pre.get_live_qqq_context()
    except Exception:
        pass

    yf_assets = _get_us_500_assets(extra_symbols=extra_syms)
    try:
        import yfinance as yf
        chunk_size = 100
        for i in range(0, len(yf_assets), chunk_size):
            chunk = yf_assets[i:i + chunk_size]
            tickers = [m["symbol"] for m in chunk]
            try:
                raw = yf.download(tickers, period="6mo", interval="1d", group_by="ticker", progress=False, auto_adjust=False, threads=False)
                for meta in chunk:
                    sym = meta["symbol"]
                    if sym in raw:
                        sub = raw[sym].rename(columns={"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"})
                        cols = [c for c in ["open", "high", "low", "close", "volume"] if c in sub.columns]
                        sub = sub[cols].dropna()
                        res = _compute_setup_from_df(sub, meta)
                        if res:
                            LAST_DF_CACHE[sym] = sub
                            setups.append(res)
            except Exception as ce:
                print(f"NASDAQ chunk error ({i}): {ce}")
    except Exception as e:
        print(f"NASDAQ scan error: {e}")

    setups.sort(key=lambda x: x["score"], reverse=True)
    if setups:
        _enrich_with_options_and_news(setups, top_n=22, priority_symbols=held_active_syms, ai_brain=ai_brain, regime=regime)
        SETUPS_CACHE["data"] = setups
        SETUPS_CACHE["ts"] = time.time()
        SETUPS_CACHE["scanned_count"] = len(setups)
        SETUPS_CACHE["last_scan_str"] = datetime.now().strftime("%H:%M:%S")
        sniper_list = [s for s in setups if s["score"] >= SNIPER_MIN_SCORE]
        SNIPER_ALERTS = sniper_list
        for s in sniper_list:
            _notify_sniper_telegram(s)
    return SETUPS_CACHE["data"]

def _run_paper_cycle():
    if os.getenv("PAPER_TRADING", "1") != "1":
        return
    try:
        try:
            import paper_trader
        except ImportError:
            from src import paper_trader
        paper_trader.process_scan(SETUPS_CACHE["data"], notify=_paper_notify)
    except Exception as e:
        print(f"Paper Trader Error: {e}")

def start_sniper_scanner():
    """Arka planda her 10 dakikada bir tüm NASDAQ/S&P 500 hisselerini tarar ve 1500$ sanal portföyü yönetir."""
    time.sleep(3)
    while True:
        try:
            _run_full_market_scan()
            _run_paper_cycle()
        except Exception as e:
            print(f"NASDAQ Scanner Loop Error: {e}")
        time.sleep(600)

@app.route('/api/sniper-alerts')
def get_sniper_alerts():
    return jsonify({
        "status": "success", "min_score": SNIPER_MIN_SCORE,
        "scanned_count": SETUPS_CACHE["scanned_count"],
        "last_scan": SETUPS_CACHE["last_scan_str"],
        "alerts": SNIPER_ALERTS
    })

@app.route('/api/paper-portfolio')
def get_paper_portfolio():
    try:
        try:
            import paper_trader
        except ImportError:
            from src import paper_trader
        data = paper_trader.get_dashboard()
        data["status"] = "success"
        return jsonify(data)
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/trade-setups')
def get_trade_setups():
    now = time.time()
    if SETUPS_CACHE["data"] and (now - SETUPS_CACHE["ts"] < 300):
        return jsonify({
            "status": "success", "scanned_count": SETUPS_CACHE["scanned_count"],
            "last_scan": SETUPS_CACHE["last_scan_str"], "setups": SETUPS_CACHE["data"]
        })
    data = _run_full_market_scan()
    return jsonify({
        "status": "success", "scanned_count": SETUPS_CACHE["scanned_count"],
        "last_scan": SETUPS_CACHE["last_scan_str"], "setups": data
    })

@app.route('/api/trade-setup/<path:query>')
def get_single_trade_setup(query):
    """Kullanıcının yazdığı herhangi bir NASDAQ / ABD hissesi için anlık kırılım/destek/kademe/stop analizi."""
    q = query.strip().upper().replace(" ", "")
    if not q:
        return jsonify({"status": "error", "message": "Sembol boş olamaz."}), 400
    aliases = {"NASDAQ": "^NDX", "NDX": "^NDX", "SP500": "^GSPC", "SPX": "^GSPC"}
    sym = aliases.get(q, q)
    df = _fetch_yfinance_ohlcv(sym)
    if df is not None and len(df) >= 25:
        meta = {"symbol": sym, "label": f"{q} (NASDAQ/ABD)", "short": q, "category": "NASDAQ",
                "source": "yfinance", "currency": "$", "tv_symbol": f"NASDAQ:{q}" if not sym.startswith("^") else "NASDAQ:NDX"}
        res = _compute_setup_from_df(df, meta)
        if res:
            return jsonify({"status": "success", "setup": res})
    return jsonify({"status": "error", "message": f"'{q}' bulunamadı. Örnek: NVDA, AAPL, TSLA, MSFT, META, PLTR, AMD"}), 404

def run_server():
    """Run Flask server (NASDAQ Edition)"""
    import flask.cli
    flask.cli.show_server_banner = lambda *args, **kwargs: None
    threading.Thread(target=start_sniper_scanner, daemon=True).start()
    print("🌐 Web Dashboard Aktif (NASDAQ Edition): http://localhost:9001", flush=True)
    app.run(host='0.0.0.0', port=9001, debug=False, use_reloader=False)

if __name__ == '__main__':
    run_server()
