#!/usr/bin/env python3
"""NEO Trading — BOT paper trading 24/7 con precios reales de Binance.
Estrategia: cruce SMA 9/21 sobre velas de 1 minuto (cierre confirmado).
  - Cruce al alza y sin posición: compra el 25 % del efectivo (mín. 10 €).
  - Cruce a la baja con posición: vende todo.
  - Stop loss −2 % / take profit +3 % sobre el precio medio de entrada.
Comisión simulada 0,1 %. Estado en bot/state.json; se publica state.json en GitHub
para que la web lo muestre.
"""
import json, os, subprocess, sys, time, urllib.request
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
STATE = os.path.join(BASE, "state.json")
SYMS = ["BTC", "ETH", "SOL", "XRP", "BNB", "ADA"]
FEE = 0.001
START = 200.0
GOAL = 240.0
PUSH_EVERY = 900  # segundos entre publicaciones si no hay operación


def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}

def save(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, STATE)


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "neotrading-bot/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def fetch_klines(sym, interval="1m", limit=60):
    d = get_json(f"https://api.binance.com/api/v3/klines?symbol={sym}EUR&interval={interval}&limit={limit}")
    return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])) for k in d]


def sma(closes, n):
    if len(closes) < n:
        return None
    return sum(closes[-n:]) / n


def now_ms():
    return int(time.time() * 1000)


def buy(s, sym, eur, price, reason):
    eur = min(eur, s["cash"])
    if eur < 10 or price <= 0:
        return False
    q = eur * (1 - FEE) / price
    s["cash"] -= eur
    p = s["pos"].get(sym, {"q": 0.0, "avg": 0.0})
    p["avg"] = (p["avg"] * p["q"] + price * q) / (p["q"] + q)
    p["q"] += q
    s["pos"][sym] = p
    s["trades"].insert(0, {"t": now_ms(), "symbol": sym, "side": "COMPRA", "qty": round(q, 8),
                           "price": price, "eur": round(eur, 2), "reason": reason})
    del s["trades"][200:]
    return True


def sell_all(s, sym, price, reason):
    p = s["pos"].get(sym)
    if not p or p["q"] <= 0 or price <= 0:
        return False
    bruto = p["q"] * price
    neto = bruto * (1 - FEE)
    s["cash"] += neto
    pnl = neto - p["q"] * p["avg"]
    s["trades"].insert(0, {"t": now_ms(), "symbol": sym, "side": "VENTA", "qty": round(p["q"], 8),
                           "price": price, "eur": round(neto, 2), "pnl": round(pnl, 2), "reason": reason})
    del s["trades"][200:]
    del s["pos"][sym]
    return True


def tick():
    s = load()
    if not s:
        s = {"start": START, "goal": GOAL, "cash": START, "pos": {}, "trades": [], "eq": [],
             "acted": {}, "bot": True, "server": True, "created": now_ms(), "last_push": 0, "ticks": 0}
    px = {}
    for sym in SYMS:
        try:
            k = fetch_klines(sym)
        except Exception as e:
            print(f"{sym}: error {e}", file=sys.stderr)
            continue
        if len(k) < 25:
            continue
        live = k[-1][4]           # precio actual (vela en curso)
        closed = [x[4] for x in k[:-1]]  # solo velas cerradas
        px[sym] = live
        t_candle = k[-2][0]
        f, sl = sma(closed, 9), sma(closed, 21)
        f0, sl0 = sma(closed[:-1], 9), sma(closed[:-1], 21)
        if None in (f, sl, f0, sl0):
            continue
        pos = s["pos"].get(sym)
        acted_trade = False
        if pos:
            avg = pos["avg"]
            res = (live - avg) / avg
            if res <= -0.02:
                acted_trade = sell_all(s, sym, live, f"STOP {res*100:.2f}%")
            elif res >= 0.03:
                acted_trade = sell_all(s, sym, live, f"OBJETIVO +{res*100:.2f}%")
        pos = s["pos"].get(sym)
        cross_up = f0 <= sl0 and f > sl
        cross_dn = f0 >= sl0 and f < sl
        if cross_up and not pos and s["acted"].get(sym + "_up") != t_candle:
            s["acted"][sym + "_up"] = t_candle
            if s["cash"] >= 10:
                if buy(s, sym, s["cash"] * 0.25, live, "cruce SMA al alza"):
                    acted_trade = True
        elif cross_dn and pos and s["acted"].get(sym + "_dn") != t_candle:
            s["acted"][sym + "_dn"] = t_candle
            if sell_all(s, sym, live, "cruce SMA a la baja"):
                acted_trade = True
    if not px:
        print("sin precios; no hago nada", file=sys.stderr)
        return
    eq = s["cash"] + sum(p["q"] * px.get(sym, p["avg"]) for sym, p in s["pos"].items())
    s["px"] = px
    s["tick"] = now_ms()
    s["ticks"] = s.get("ticks", 0) + 1
    s["last_push"] = s.get("last_push", 0)
    s["eq"].append({"t": now_ms(), "v": round(eq, 4)})
    del s["eq"][:-2000]
    save(s)
    do_push = acted_trade or (time.time() - s["last_push"] > PUSH_EVERY)
    if do_push:
        publish(s)
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}Z] eq={eq:.2f} cash={s['cash']:.2f} pos={list(s['pos'])} trades={len(s['trades'])} push={do_push}")


def publish(s):
    dst = os.path.join(ROOT, "state.json")
    with open(dst + ".tmp", "w") as f:
        json.dump(s, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(dst + ".tmp", dst)
    def git(*args):
        return subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True)
    git("add", "state.json")
    r = git("commit", "-m", "bot: estado")
    if r.returncode == 0:
        p = git("push", "origin", "HEAD")
        if p.returncode != 0:
            print("push fallo:", p.stderr[-200:], file=sys.stderr)
            return
    s["last_push"] = int(time.time())
    save(s)


if __name__ == "__main__":
    tick()
