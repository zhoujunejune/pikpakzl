"""Low-latency Binance USD-M market stream; read-only and fail-safe."""
import json
import threading
import time

import websocket

BASE = "wss://fstream.binance.com/market/stream?streams=btcusdc@markPrice@1s/btcusdc@aggTrade"


class MarketStream:
    def __init__(self, url=BASE, stale_after=3.0):
        self.url = url
        self.stale_after = stale_after
        self.lock = threading.Lock()
        self.connected = False
        self.started_at = None
        self.last_message_at = None
        self.mark_price = None
        self.mark_event_at = None
        self.last_trade_price = None
        self.last_trade_at = None
        self.buy_qty = 0.0
        self.sell_qty = 0.0
        self.trade_count = 0
        self.last_error = None
        self.app = None
        self.thread = None
        self.stop_event = threading.Event()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.started_at = int(time.time())
        self.thread = threading.Thread(target=self._run, name="binance-market-ws", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.app:
            try:
                self.app.close()
            except Exception:
                pass

    def _on_open(self, ws):
        with self.lock:
            self.connected = True
            self.last_error = None

    def _on_close(self, ws, code, reason):
        with self.lock:
            self.connected = False

    def _on_error(self, ws, error):
        with self.lock:
            self.connected = False
            self.last_error = type(error).__name__

    def _on_message(self, ws, raw):
        now = time.time()
        try:
            packet = json.loads(raw)
            data = packet.get("data", packet)
            event = data.get("e")
            with self.lock:
                self.last_message_at = now
                if event == "markPriceUpdate":
                    self.mark_price = float(data["p"])
                    self.mark_event_at = int(data.get("E", 0))
                elif event == "aggTrade":
                    price = float(data["p"])
                    qty = float(data["q"])
                    self.last_trade_price = price
                    self.last_trade_at = int(data.get("T", 0))
                    # m=true means the buyer was maker, i.e. aggressive seller.
                    if data.get("m", False):
                        self.sell_qty += qty
                    else:
                        self.buy_qty += qty
                    self.trade_count += 1
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            with self.lock:
                self.last_error = "invalid_stream_payload"

    def _run(self):
        delay = 1
        while not self.stop_event.is_set():
            self.app = websocket.WebSocketApp(
                self.url, on_open=self._on_open, on_close=self._on_close,
                on_error=self._on_error, on_message=self._on_message)
            try:
                self.app.run_forever(ping_interval=20, ping_timeout=10, reconnect=0)
            except Exception as exc:
                with self.lock:
                    self.connected = False
                    self.last_error = type(exc).__name__
            if self.stop_event.wait(delay):
                break
            delay = min(delay * 2, 30)

    def latest_mark(self, max_age=None):
        with self.lock:
            if self.mark_price is None or self.mark_event_at is None:
                return None
            if time.time() - (self.mark_event_at / 1000.0) > (self.stale_after if max_age is None else max_age):
                return None
            return self.mark_price

    def snapshot(self):
        now = time.time()
        with self.lock:
            age = None if self.last_message_at is None else round(now - self.last_message_at, 3)
            mark_age = None if self.mark_event_at is None else max(0, int(time.time() * 1000) - self.mark_event_at)
            trade_age = None if self.last_trade_at is None else max(0, int(time.time() * 1000) - self.last_trade_at)
            return {
                "provider": "Binance USD-M WebSocket",
                "connected": self.connected,
                "fresh": bool(mark_age is not None and mark_age <= self.stale_after * 1000 and self.mark_price is not None),
                "messageAgeSeconds": age,
                "markPrice": self.mark_price,
                "markEventAgeMs": mark_age,
                "lastAggTradePrice": self.last_trade_price,
                "lastAggTradeAgeMs": trade_age,
                "aggressiveBuyQtySinceConnect": round(self.buy_qty, 8),
                "aggressiveSellQtySinceConnect": round(self.sell_qty, 8),
                "aggTradeCountSinceConnect": self.trade_count,
                "lastError": self.last_error,
            }
