import asyncio
import json
import yfinance as yf


async def test_ws(sym):
    import websockets
    url = f"wss://fstream.binance.com/ws/{sym.lower()}@kline_1m"
    try:
        async with websockets.connect(url, open_timeout=10) as ws:
            msg = await asyncio.wait_for(ws.recv(), timeout=10)
            d = json.loads(msg)
            k = d.get('k', {})
            return True, f"s={d.get('s')}, t={k.get('t')}, c={k.get('c')}, x={k.get('x')}"
    except Exception as e:
        return False, repr(e)


def main():
    for sym in ['BTCUSDT', 'ETHUSDT', 'SOLUSDT']:
        ok, info = asyncio.run(test_ws(sym))
        print(f"WS {sym}: ok={ok} | {info}")

    for sym, tkr in [('EUR/USD', 'EURUSD=X'), ('GBP/USD', 'GBPUSD=X'), ('USD/JPY', 'JPY=X'), ('XAU/USD', 'GC=F')]:
        try:
            df = yf.download(tkr, period='1d', interval='1m', progress=False, threads=False)
            print(f"YF {sym} ({tkr}): rows={len(df)}, last={df.index[-1] if len(df) else None}")
        except Exception as e:
            print(f"YF {sym} ({tkr}): ERR={repr(e)}")


if __name__ == '__main__':
    main()
