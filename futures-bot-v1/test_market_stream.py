import json
import unittest
from unittest.mock import patch
from market_stream import MarketStream


class MarketStreamTests(unittest.TestCase):
    def test_default_url_uses_binance_market_route_for_market_streams(self):
        stream = MarketStream()
        self.assertEqual(stream.url, "wss://fstream.binance.com/market/stream?streams=btcusdc@markPrice@1s/btcusdc@aggTrade")

    def test_mark_price_and_aggressive_trade_side(self):
        stream = MarketStream()
        stream._on_message(None, json.dumps({"stream":"btcusdc@markPrice@1s","data":{
            "e":"markPriceUpdate","E":int(__import__("time").time()*1000),"p":"65000.5"}}))
        stream._on_message(None, json.dumps({"stream":"btcusdc@aggTrade","data":{
            "e":"aggTrade","T":int(__import__("time").time()*1000),"p":"65001","q":"0.2","m":False}}))
        stream._on_message(None, json.dumps({"stream":"btcusdc@aggTrade","data":{
            "e":"aggTrade","T":int(__import__("time").time()*1000),"p":"65000","q":"0.1","m":True}}))
        self.assertEqual(stream.latest_mark(),65000.5)
        snap=stream.snapshot()
        self.assertEqual(snap["aggTradeCountSinceConnect"],2)
        self.assertAlmostEqual(snap["aggressiveBuyQtySinceConnect"],0.2)
        self.assertAlmostEqual(snap["aggressiveSellQtySinceConnect"],0.1)
        self.assertTrue(snap["fresh"])

    def test_stale_mark_is_not_used_even_when_trade_stream_is_active(self):
        stream=MarketStream()
        stream.mark_price=65000
        stream.mark_event_at=1
        stream.last_message_at=__import__("time").time()
        self.assertIsNone(stream.latest_mark(max_age=3))

    def test_invalid_payload_is_ignored_and_reported(self):
        stream=MarketStream()
        stream._on_message(None,"not-json")
        self.assertEqual(stream.last_error,"invalid_stream_payload")


if __name__=="__main__":
    unittest.main()
