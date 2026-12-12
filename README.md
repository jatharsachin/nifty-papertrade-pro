# PaperTrade Pro

Windows paper trading terminal for Indian stocks, derivatives and commodities. FYERS supplies market data. Orders and positions stay in the local paper engine.

## Start manually on Windows

1. Install Python 3.11 or newer with the `python` command on PATH. Download or clone the repository and extract it to a writable folder.
2. Double-click **NIFTY_PaperTrade_Pro.vbs**. You can create a desktop shortcut to this file. If Windows disables VBScript, double-click **start.bat**.
3. Allow time for the first launch to download dependencies. The launcher opens [PaperTrade](http://127.0.0.1:8000) when the server is ready. Running the shortcut again reuses the server.
4. Use **Settings → Fyers setup** for market data or **Replay** for simulated practice.

Closing the browser leaves the server running. To stop it, first finish your paper session and then double-click **Stop_PaperTrade.vbs**. Alerts and automatic exits only run while the server and feed are active.

If startup fails, use **start.bat** to see the error. Check `data/launcher-8000.log` locally. Keep `.env`, logs, and the database private.

[मराठी वापर मार्गदर्शिका](PROJECT_REVIEW.md) · [Sample replay CSV](app/static/example-session.csv)
