"""
NIFTY F&O 3-Candle Scanner — AliceBlue Cloud Backend
=====================================================
Deploy this FREE on Render.com (render.com)
Your Android phone calls it directly — no PC needed ever.

All credentials are set as Environment Variables on Render
(never hardcode secrets in code).
"""

from flask import Flask, jsonify, request
from flask_cors import CORS
from pya3 import Aliceblue
import datetime
import pytz
import threading
import time
import os
import logging

# ─────────────────────────────────────────────────────────────────────────────
# LOGGING
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# APP
# ─────────────────────────────────────────────────────────────────────────────
app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG — read from Render Environment Variables (never hardcode here)
# ─────────────────────────────────────────────────────────────────────────────
ALICE_USER_ID = os.environ.get("ALICE_USER_ID", "")
ALICE_API_KEY = os.environ.get("ALICE_API_KEY", "")
APP_SECRET    = os.environ.get("APP_SECRET",    "changeme123")  # your private password

IST = pytz.timezone("Asia/Kolkata")

# ─────────────────────────────────────────────────────────────────────────────
# STOCK UNIVERSE
# ─────────────────────────────────────────────────────────────────────────────
FO_STOCKS = [
    "RELIANCE","TCS","HDFCBANK","INFY","ICICIBANK","KOTAKBANK",
    "HINDUNILVR","SBIN","BAJFINANCE","BHARTIARTL","AXISBANK","WIPRO",
    "ASIANPAINT","MARUTI","HCLTECH","LTIM","TATAMOTORS","SUNPHARMA",
    "TITAN","ADANIENT","NESTLEIND","POWERGRID","NTPC","ONGC","COALINDIA",
    "DIVISLAB","DRREDDY","CIPLA","EICHERMOT","TECHM","INDUSINDBK",
    "BAJAJFINSV","GRASIM","BRITANNIA","UPL","HINDALCO","TATASTEEL",
    "JSWSTEEL","BPCL","HEROMOTOCO","APOLLOHOSP","TATACONSUM","ADANIPORTS",
    "LT","M&M","ULTRACEMCO","VEDL","PIDILITIND","BAJAJ-AUTO","NAUKRI"
]

SECTOR_MAP = {
    "RELIANCE":"ENERGY","TCS":"IT","HDFCBANK":"BANKING","INFY":"IT",
    "ICICIBANK":"BANKING","KOTAKBANK":"BANKING","HINDUNILVR":"FMCG",
    "SBIN":"BANKING","BAJFINANCE":"FINANCE","BHARTIARTL":"TELECOM",
    "AXISBANK":"BANKING","WIPRO":"IT","ASIANPAINT":"PAINTS",
    "MARUTI":"AUTO","HCLTECH":"IT","LTIM":"IT","TATAMOTORS":"AUTO",
    "SUNPHARMA":"PHARMA","TITAN":"CONSUMER","ADANIENT":"CONGLOMERATE",
    "NESTLEIND":"FMCG","POWERGRID":"UTILITIES","NTPC":"UTILITIES",
    "ONGC":"ENERGY","COALINDIA":"MINING","DIVISLAB":"PHARMA",
    "DRREDDY":"PHARMA","CIPLA":"PHARMA","EICHERMOT":"AUTO","TECHM":"IT",
    "INDUSINDBK":"BANKING","BAJAJFINSV":"FINANCE","GRASIM":"DIVERSIFIED",
    "BRITANNIA":"FMCG","UPL":"AGROCHEM","HINDALCO":"METALS",
    "TATASTEEL":"METALS","JSWSTEEL":"METALS","BPCL":"ENERGY",
    "HEROMOTOCO":"AUTO","APOLLOHOSP":"HEALTHCARE","TATACONSUM":"FMCG",
    "ADANIPORTS":"LOGISTICS","LT":"INFRA","M&M":"AUTO",
    "ULTRACEMCO":"CEMENT","VEDL":"METALS","PIDILITIND":"CHEMICALS",
    "BAJAJ-AUTO":"AUTO","NAUKRI":"IT"
}

# ─────────────────────────────────────────────────────────────────────────────
# STATE
# ─────────────────────────────────────────────────────────────────────────────
alice        = None
scan_results = []
last_scan_at = None
is_scanning  = False
login_error  = ""

# ─────────────────────────────────────────────────────────────────────────────
# AUTH DECORATOR
# ─────────────────────────────────────────────────────────────────────────────
def require_secret(f):
    """Protect endpoints with APP_SECRET header or query param"""
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get("X-App-Secret") or request.args.get("secret")
        if token != APP_SECRET:
            return jsonify({"error": "Unauthorized. Pass correct secret."}), 401
        return f(*args, **kwargs)
    return decorated

# ─────────────────────────────────────────────────────────────────────────────
# IST TIME HELPER
# ─────────────────────────────────────────────────────────────────────────────
def now_ist():
    return datetime.datetime.now(IST)

def is_after_930():
    t = now_ist()
    return t.hour > 9 or (t.hour == 9 and t.minute >= 30)

def is_market_open():
    t = now_ist()
    total = t.hour * 60 + t.minute
    return 9*60+15 <= total < 15*60+30

def is_weekday():
    return now_ist().weekday() < 5   # Mon–Fri only

# ─────────────────────────────────────────────────────────────────────────────
# ALICEBLUE LOGIN
# ─────────────────────────────────────────────────────────────────────────────
def login():
    global alice, login_error
    if not ALICE_USER_ID or not ALICE_API_KEY:
        login_error = "ALICE_USER_ID or ALICE_API_KEY env vars not set."
        log.error(login_error)
        return False
    try:
        alice = Aliceblue(user_id=ALICE_USER_ID, api_key=ALICE_API_KEY)
        sid   = alice.get_session_id()
        log.info(f"✅ AliceBlue login OK. Session: {str(sid)[:10]}...")
        login_error = ""
        return True
    except Exception as e:
        login_error = str(e)
        log.error(f"❌ Login failed: {e}")
        alice = None
        return False

# ─────────────────────────────────────────────────────────────────────────────
# FETCH 5-MIN CANDLES
# ─────────────────────────────────────────────────────────────────────────────
def get_candles(symbol):
    try:
        instrument = alice.get_instrument_by_symbol("NSE", symbol)
        if instrument is None:
            return None

        today   = now_ist().date()
        from_dt = datetime.datetime.combine(today, datetime.time(9, 15))
        to_dt   = datetime.datetime.combine(today, datetime.time(9, 35))

        history = alice.get_historical(
            instrument,
            from_datetime = from_dt,
            to_datetime   = to_dt,
            interval      = "5"
        )

        if not history:
            return None

        candles = []
        for bar in history[:3]:
            candles.append({
                "time"  : str(bar.get("time",   "")),
                "open"  : float(bar.get("open",   0)),
                "high"  : float(bar.get("high",   0)),
                "low"   : float(bar.get("low",    0)),
                "close" : float(bar.get("close",  0)),
                "volume": int(bar.get("volume",   0)),
            })
        return candles if len(candles) >= 3 else None

    except Exception as e:
        log.warning(f"  ⚠ {symbol}: {e}")
        return None

# ─────────────────────────────────────────────────────────────────────────────
# ANALYSE CANDLES
# ─────────────────────────────────────────────────────────────────────────────
def analyse(symbol, candles):
    colors = []
    for c in candles:
        if   c["close"] > c["open"]: colors.append("g")
        elif c["close"] < c["open"]: colors.append("r")
        else:                        colors.append("n")

    if   all(x == "g" for x in colors): signal = "bullish"
    elif all(x == "r" for x in colors): signal = "bearish"
    else:                                signal = "neutral"

    orb_high = max(c["high"] for c in candles)
    orb_low  = min(c["low"]  for c in candles)
    risk     = orb_high - orb_low

    if signal == "bullish":
        entry, sl = orb_high, orb_low
        t1 = entry + risk * 1.5
        t2 = entry + risk * 3.0
    elif signal == "bearish":
        entry, sl = orb_low, orb_high
        t1 = entry - risk * 1.5
        t2 = entry - risk * 3.0
    else:
        entry = sl = t1 = t2 = None

    return {
        "sym"     : symbol,
        "sector"  : SECTOR_MAP.get(symbol, "OTHER"),
        "signal"  : signal,
        "candles" : colors,
        "orb_high": round(orb_high, 2),
        "orb_low" : round(orb_low,  2),
        "entry"   : round(entry, 2) if entry else None,
        "sl"      : round(sl,    2) if sl    else None,
        "t1"      : round(t1,    2) if t1    else None,
        "t2"      : round(t2,    2) if t2    else None,
        "c1"      : candles[0],
        "c2"      : candles[1],
        "c3"      : candles[2],
    }

# ─────────────────────────────────────────────────────────────────────────────
# FULL SCAN
# ─────────────────────────────────────────────────────────────────────────────
def run_scan():
    global scan_results, last_scan_at, is_scanning

    if alice is None:
        log.warning("Scan attempted but not logged in — trying re-login...")
        if not login():
            return

    is_scanning  = True
    results      = []
    log.info(f"🔍 Starting scan of {len(FO_STOCKS)} stocks...")

    for i, sym in enumerate(FO_STOCKS):
        candles = get_candles(sym)
        if candles:
            r = analyse(sym, candles)
            if r:
                results.append(r)
                log.info(f"  [{i+1}/{len(FO_STOCKS)}] {sym} → {r['signal'].upper()}")
        time.sleep(0.15)  # respect rate limits (1800 req / 15 min)

    scan_results = results
    last_scan_at = now_ist().strftime("%H:%M:%S IST")
    is_scanning  = False

    bulls   = sum(1 for r in results if r["signal"] == "bullish")
    bears   = sum(1 for r in results if r["signal"] == "bearish")
    neutral = sum(1 for r in results if r["signal"] == "neutral")
    log.info(f"✅ Scan complete at {last_scan_at} → Bull:{bulls} Bear:{bears} Mixed:{neutral}")

# ─────────────────────────────────────────────────────────────────────────────
# AUTO SCAN SCHEDULER (runs in background thread)
# Fires at 9:31 AM IST every weekday
# Also re-logins at 8:00 AM to refresh session
# ─────────────────────────────────────────────────────────────────────────────
def scheduler():
    scanned_today  = False
    relogged_today = False

    while True:
        t = now_ist()

        # Reset flags at midnight
        if t.hour == 0 and t.minute == 0:
            scanned_today  = False
            relogged_today = False

        # Re-login at 8:00 AM to get fresh session
        if t.hour == 8 and t.minute == 0 and not relogged_today and is_weekday():
            log.info("🔄 8:00 AM re-login...")
            login()
            relogged_today = True

        # Auto-scan at 9:31 AM
        if t.hour == 9 and t.minute == 31 and not scanned_today and not is_scanning and is_weekday():
            log.info("⏰ 9:31 AM auto-scan triggered!")
            thread = threading.Thread(target=run_scan, daemon=True)
            thread.start()
            scanned_today = True

        time.sleep(30)

# ─────────────────────────────────────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/")
def root():
    return jsonify({
        "service" : "NIFTY F&O 3-Candle Scanner",
        "status"  : "running",
        "message" : "Use /health to check, /scan and /results need secret"
    })

@app.route("/health")
def health():
    """Public health check — HTML app uses this to verify connection"""
    return jsonify({
        "ok"          : True,
        "logged_in"   : alice is not None,
        "ist_time"    : now_ist().strftime("%H:%M:%S"),
        "market_open" : is_market_open(),
        "after_930"   : is_after_930(),
    })

@app.route("/scan")
@require_secret
def scan_endpoint():
    """Trigger a scan (protected)"""
    if is_scanning:
        return jsonify({"status": "already_scanning"})
    if alice is None:
        return jsonify({"status": "error", "message": "Not logged in to AliceBlue"}), 503

    thread = threading.Thread(target=run_scan, daemon=True)
    thread.start()
    return jsonify({"status": "started"})

@app.route("/results")
@require_secret
def results():
    """Return scan results (protected)"""
    return jsonify({
        "status"      : "scanning" if is_scanning else "done",
        "last_scan_at": last_scan_at,
        "count"       : len(scan_results),
        "results"     : scan_results,
    })

@app.route("/status")
@require_secret
def status():
    """Full server status (protected)"""
    return jsonify({
        "logged_in"   : alice is not None,
        "login_error" : login_error,
        "is_scanning" : is_scanning,
        "last_scan_at": last_scan_at,
        "result_count": len(scan_results),
        "ist_time"    : now_ist().strftime("%H:%M:%S"),
        "market_open" : is_market_open(),
        "after_930"   : is_after_930(),
        "is_weekday"  : is_weekday(),
    })

@app.route("/relogin")
@require_secret
def relogin():
    """Force a fresh AliceBlue login (call if session expired)"""
    ok = login()
    return jsonify({"ok": ok, "error": login_error if not ok else ""})

# ─────────────────────────────────────────────────────────────────────────────
# STARTUP
# ─────────────────────────────────────────────────────────────────────────────
def startup():
    log.info("🚀 Starting NIFTY F&O Scanner backend...")
    login()
    t = threading.Thread(target=scheduler, daemon=True)
    t.start()
    log.info("⏰ Scheduler started — auto-scan at 9:31 AM IST weekdays")

startup()

# For local testing only (Render uses gunicorn)
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
