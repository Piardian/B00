# Pytest Failure Analysis

1. **Ortam / `basetemp` Sorunu**: Varsayılan `C:\Users\piard\AppData\Local\Temp\pytest-of-piard` dizininde `WinError 5 (Erişim engellendi)` hatası alınmıştır. `--basetemp=research_master/pytest_tmp` ile çözülmüştür.
2. **Import Path**: `pytest` doğrudan çağrıldığında kök dizin `sys.path`'e eklenmediği için `ModuleNotFoundError: No module named 'sfp_orb_engine'` oluşmuştur; `python -m pytest` ile çözülmüştür.
3. **Production Test Başarısızlıkları (22 passed, 6 failed)**: `tests/test_live_safety_audit.py` ve `tests/test_live_execution_policy.py` içindeki 6 test, `BinanceExecutor` mock/fixture güncellemeleri ve `MacroGateClient` `NEUTRAL_RANGE` beklentisi nedeniyle başarısızdır (mevcut kod/test uyumsuzluğu).
4. **Araştırma Bütünlüğü Testleri (`test_research_integrity.py`)**: 3/3 geçmiştir; yalnızca araştırma çıktılarının varlığını ve tutarlılığını doğrular, canlı sistemin doğruluğunu garanti etmez.
