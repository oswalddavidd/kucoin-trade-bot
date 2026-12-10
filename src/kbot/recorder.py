"""Record KuCoin Futures best bid/ask + public trades to JSONL for backtesting.

Public data only -- no API key needed.

  python -m kbot.recorder XBTUSDTM ETHUSDTM --out data/ [--duration 3600]

Writes data/<SYMBOL>-<YYYYMMDD>.jsonl in the backtester's event format.
Sizes are converted from contracts to base units using the contract multiplier.

Endpoints/topics (KuCoin Classic Futures):
  POST https://api-futures.kucoin.com/api/v1/bullet-public   -> ws token + endpoint
  GET  https://api-futures.kucoin.com/api/v1/contracts/{sym} -> multiplier, tickSize, lotSize
  topic /contractMarket/tickerV2:{sym}    -> bestBidPrice/bestAskPrice
  topic /contractMarket/execution:{sym}   -> price/size/side (taker side)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

REST = "https://api-futures.kucoin.com"


def _http(method: str, path: str) -> dict:
    req = urllib.request.Request(REST + path, method=method, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=10) as r:
        body = json.load(r)
    if body.get("code") != "200000":
        raise RuntimeError(f"{path}: {body}")
    return body["data"]


def contract_info(symbol: str) -> dict:
    d = _http("GET", f"/api/v1/contracts/{symbol}")
    return {"multiplier": float(d["multiplier"]), "tick": float(d["tickSize"]), "lot": float(d["lotSize"])}


class DailyWriter:
    def __init__(self, out: Path, symbol: str):
        self.out, self.symbol, self.day, self.fh = out, symbol, None, None

    def write(self, ev: dict) -> None:
        day = datetime.fromtimestamp(ev["t"] / 1000, tz=timezone.utc).strftime("%Y%m%d")
        if day != self.day:
            if self.fh:
                self.fh.close()
            self.day = day
            self.fh = open(self.out / f"{self.symbol}-{day}.jsonl", "a", buffering=1)
        self.fh.write(json.dumps(ev, separators=(",", ":")) + "\n")


def _ms(ts) -> int:
    ts = int(ts)
    if ts > 10**17:   # nanoseconds
        return ts // 1_000_000
    if ts > 10**14:   # microseconds
        return ts // 1000
    return ts


async def record(symbols: list[str], out: Path) -> None:
    import websockets  # pip install websockets

    out.mkdir(parents=True, exist_ok=True)
    info = {s: contract_info(s) for s in symbols}
    (out / "contracts.json").write_text(json.dumps(info, indent=2))
    writers = {s: DailyWriter(out, s) for s in symbols}
    last_book: dict[str, tuple] = {}

    while True:
        try:
            bullet = _http("POST", "/api/v1/bullet-public")
            srv = bullet["instanceServers"][0]
            url = f"{srv['endpoint']}?token={bullet['token']}&connectId={uuid.uuid4()}"
            ping_every = srv.get("pingInterval", 18000) / 1000
            async with websockets.connect(url, ping_interval=None, max_size=2**22) as ws:
                for s in symbols:
                    for topic in (f"/contractMarket/tickerV2:{s}", f"/contractMarket/execution:{s}"):
                        await ws.send(json.dumps({"id": str(uuid.uuid4()), "type": "subscribe",
                                                  "topic": topic, "response": True}))
                last_ping = time.time()
                while True:
                    if time.time() - last_ping > ping_every:
                        await ws.send(json.dumps({"id": str(uuid.uuid4()), "type": "ping"}))
                        last_ping = time.time()
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=ping_every)
                    except asyncio.TimeoutError:
                        continue
                    msg = json.loads(raw)
                    if msg.get("type") != "message":
                        continue
                    topic, d = msg.get("topic", ""), msg.get("data", {})
                    sym = topic.split(":")[-1]
                    mult = info[sym]["multiplier"]
                    if topic.startswith("/contractMarket/tickerV2"):
                        book = (float(d["bestBidPrice"]), float(d["bestAskPrice"]))
                        if last_book.get(sym) == book:
                            continue
                        last_book[sym] = book
                        writers[sym].write({"t": _ms(d.get("ts", time.time() * 1000)), "type": "book",
                                            "bid": book[0], "ask": book[1],
                                            "bsz": float(d.get("bestBidSize", 0)) * mult,
                                            "asz": float(d.get("bestAskSize", 0)) * mult})
                    elif topic.startswith("/contractMarket/execution"):
                        writers[sym].write({"t": _ms(d["ts"]), "type": "trade", "px": float(d["price"]),
                                            "qty": float(d["size"]) * mult, "side": d["side"]})
        except Exception as e:  # reconnect on anything
            print(f"[recorder] {type(e).__name__}: {e} -- reconnecting in 5s", flush=True)
            await asyncio.sleep(5)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("symbols", nargs="+", help="e.g. XBTUSDTM ETHUSDTM")
    ap.add_argument("--out", default="data")
    ap.add_argument("--duration", type=float, default=0, help="stop after N seconds (0 = run forever)")
    a = ap.parse_args(argv)
    asyncio.run(_run(a.symbols, Path(a.out), a.duration))


async def _run(symbols: list[str], out: Path, duration: float) -> None:
    if duration <= 0:
        await record(symbols, out)
        return
    try:
        await asyncio.wait_for(record(symbols, out), timeout=duration)
    except asyncio.TimeoutError:
        print(f"[recorder] duration {duration:.0f}s reached, stopping", flush=True)


if __name__ == "__main__":
    main()
