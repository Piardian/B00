# Dependency Audit

- **Python Executable**: `C:\Users\piard\AppData\Local\Programs\Python\Python312\python.exe`
- **Installed**: `requests`, `websockets`, `yfinance`, `python-dotenv`
- **Missing / Warnings**: `tzdata` (causes `ZoneInfoNotFoundError` in `yfinance`), `chardet`/`charset_normalizer` warning in `requests`, `curl_cffi` optional warning in `yfinance`.
