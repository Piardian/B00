# Begonya00 güncel canlı işlem güvenliği incelemesi — 13 Kasım 2026

**Sonuç: Canlı emir yaşam döngüsünde önemli açıklar sürüyor. Bu sürüm için gözetimsiz gerçek sermaye kullanımına güvenli onayı veremem.** Düzeltilebilir sorunlar var; çözüm, borsa teyidine bağlı kalıcı emir durum makinesi ve hata/çökme testleri.

Bu çalışma bir incelemedir. Bu incelemede üretim Python dosyaları, canlı ayarlar ve borsa emirleri değiştirilmedi. İnceleme sırasında başka bir süreç üretim dosyalarını ve yeni bir test dosyasını değiştirdiği için ilk sonuçlar güncel kaynak üzerinden tekrar değerlendirildi. Güncel kaynakların kopyası ve SHA256 listesi `evidence/live_execution_audit_20261113/reviewed_source/` ve `latest_source_manifest.json` içindedir. Çalışan worker'ın hangi kod sürümünü yüklediği kanıtlanmadı; dosya değişmesi çalışan Python sürecine otomatik yüklenme anlamına gelmez.

## Kapsam ve doğrulama

- Başlatma/singleton, veri kaynağı, SFP/ORB giriş doğrulama, makro/haber/risk kapıları, Binance giriş/SL/TP, kısmi dolum, BE/trailing, kapanış, mutabakat, kayıt, bildirim, test/replay ve CI yolları incelendi.
- İlk kaynak durumunda 827 Python dosya yolu ayrıştırma taramasından geçti; sözdizimi hatası bulunmadı. Tüm araştırma sonuçlarının veya her satırın anlamsal doğrulaması yapıldığı iddia edilmiyor.
- İlk sürümde 14 hatalı davranış sahte borsa yanıtlarıyla üretildi. Güncel sürümde ayrı bir yeniden inceleme **12 sorun senaryosunu** doğruladı. Bunlar 12 bağımsız kök neden sayısı değildir; bazıları aynı sorunun farklı yollarıdır.
- Yeniden üretimler ağsızdır: gerçek executor başlatılmaz, üretim kayıtları yazılmaz, Telegram gönderilmez. Kanıt: `latest_defect_witnesses.json`; çalıştırıcı: `recheck_latest.py`.
- Mevcut testler özel yalıtılmış çalıştırıcıyla yürütüldü. İlk test paketi sonucu 367 geçti / 3 kaldı (370 test). Güncel ana test paketi: **94 geçti / 1 kaldı (95 test)**; yeni eklenen 9 güvenlik testi de geçti. Kanıt: `latest_core_tests.xml`. Test geçişleri canlı borsa entegrasyonu kanıtı değildir.
- Güncel makro paketi: **282 geçti / 2 kaldı (284 test)**. Son toplam **376 geçti / 3 kaldı (379 test)**. Kanıt: `latest_macro_tests.xml`, `latest_test_summary.json`. Kalan testler EURUSD NEUTRAL_RANGE izni, uzak FVG midpoint seçimi ve başarısız Telegram teslimatında günlük kilit beklentisinde mevcut kurallarla uyuşmuyor. Bunlar tek başına canlı emir hatası kanıtı sayılmadı; yukarıdaki 12 karşı senaryo ayrı üretildi. İlk pytest geçici klasör erişim hataları incelemeye özel basetemp yollarıyla giderildi; son çalışmada kurulum hatası yok.
- Son salt okuma Binance kontrolü **13 Kasım 02:18:13–02:18:17 TRT**: canlı ayar açık, testnet kapalı, One-way mod; açık pozisyon, normal emir ve algo emir listeleri boştu. Bu yalnızca o anın durumudur. Kanıt: `exchange_snapshot.json`; ilk 02:02 kontrolü `exchange_snapshot_initial.json` içindedir.

## Son değişikliklerde iyileşen noktalar

Güncel kodda marjin/kaldıraç başarısızlığında girişin kesilmesi, ilk SL yanıtının kontrolü, limit dolmadan TP1 göndermenin ertelenmesi, Decimal ile fiyat/miktar adımı, zararlı/kanıtsız miktar azalmasının TP1 sayılmaması, bekleyen canlı işlemin spot OHLC ile dolmuş sayılmaması ve mükerrer kapanış kimliği kontrolü eklendi. Stop kaybı taraması ve stop geri yükleme denemeleri de var.

Bu değişiklikler faydalı; ancak acil kapatma, limitin iptal sırasında dolması ve başarısız BE'nin yeniden denenmesi gibi hata yollarını tamamlamıyor. Aşağıdaki bulgular güncel kaynak içindir.

## Sermayeyi doğrudan etkileyen açıklar

### 1. Acil kapatma doğrulanmadan başarılı bildirilebiliyor

Kaynak: `sfp_orb_engine/binance_executor.py:1079`.

`_emergency_flatten` pozisyon sorgusu `None` dönerse kapatma göndermez; buna rağmen bütün açık emirleri iptal edip “ACİL POZİSYON KAPATILDI” bildirimi çağırır. Kapatma POST'u reddedilirse de yanıtı yalnızca loglar; pozisyonun sıfırlandığını kontrol etmeden korumaları silebilir. Böylece stop onarımı için eklenen son çare de pozisyonu korumasız bırakabilir.

Kanıt: `check_emergency_read_failure`. Sahte pozisyon sorgusu başarısız; kapatma POST sayısı sıfır, iptal ve başarı bildirimi çağrılmış.

Gerekli düzeltme: `CLOSE_REQUESTED`/`CLOSE_UNCERTAIN` durumları, gerçek pozisyon yönü/miktarı, emir sorgusu ve sıfır pozisyon teyidi. Başarı yalnızca teyitten sonra bildirilmeli; koruma bilinmeyen durumda kaldırılmamalı.

### 2. Normal kapanışta da önce koruma siliniyor; takip erken bırakılıyor

Kaynak: `sfp_orb_engine/binance_executor.py:1326`; `sfp_orb_engine/outcome_tracker.py:368`.

`EVENT_CLOSED` önce bütün emirleri siler. Sonraki pozisyon sorgusu başarısızsa kapatma gönderilmez ve yine `True` döner. Gönderilen kapatma yanıtı da doğrulanmaz. Tracker, kapanışı daha önce kapalı deftere yazmıştır; borsada kalan pozisyon yerel aktif takipten düşebilir.

Kanıt: `check_close_read_failure`.

Gerekli düzeltme: Bekleyen girişin iptali, açık miktarın kapatılması ve çıkış teyidi ayrı kalıcı adımlar olmalı. Borsadaki kapanış bilinmiyorsa aktif mutabakat devam etmeli.

### 3. Limit giriş dolarken stop kurulamazsa açık miktar gözden kaçıyor

Kaynak: `sfp_orb_engine/binance_executor.py:797`; `sfp_orb_engine/outcome_tracker.py:162`.

İlk SL iki kez reddedilirse MARKET girişte acil kapatma deneniyor. LIMIT girişte yalnızca normal emirler iptal edilip `ENTRY_FAILED` dönüyor. Limit, iptalden önce kısmen/tamamen dolmuş olabilir. Bu dal gerçekleşmiş miktarı sorgulamıyor. Tracker da canlı giriş başarısızlığını aktif listeden çıkarıyor. Sonuç: borsada pozisyon var, stop yok, yerel takip yok.

Kanıt: `check_limit_sl_failure`. Giriş yanıtında gerçekleşen miktar varken SL reddi sonrasında pozisyon sorgusu/acil kapatma yapılmadı.

Gerekli düzeltme: İptal-dolum yarışı kapatılmalı; iptal sonrası entry status, executedQty ve açık pozisyon yeniden sorgulanmalı. Gerçekleşen miktar doğrulanmış biçimde korunmalı/kapatılmalı.

### 4. Timeout/503 belirsizliği gerçekleşmiş emri unutabilir veya tekrar gönderebilir

Kaynak: `sfp_orb_engine/binance_executor.py:140`, `:752`, `:755`; `sfp_orb_engine/outcome_tracker.py:162`.

Yanıt kaybından sonra POST, borsa sonucu sorgulanmadan yeniden gönderiliyor. Kesinleşmeyen sonuç sonunda `ENTRY_FAILED` sayılıp takipten çıkarılabilir. İstemci emir kimliği mevcut olsa da kalıcı niyet + emir sorgusuyla idempotency uygulanmıyor; algo stoplarında kalıcı `clientAlgoId` yok.

Kanıt: `check_retry`: timeout sonrası iki POST, sıfır emir sorgusu. Binance'in [resmî API belgesi](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/general-info), belirsiz 503'ün gerçekleşmiş olabileceğini ve tekrar öncesi sorgu/WebSocket doğrulamasını belirtir.

Gerekli düzeltme: `UNKNOWN` durumunu koru; aynı istemci kimliğiyle sonucu uzlaştır; kesinleşene kadar yeni giriş açma. HTTP hatalarını kesin başarısızlık ile belirsiz gerçekleşme olarak ayır.

### 5. Stop değişiminde hâlâ korumasız pencere var

Kaynak: `sfp_orb_engine/binance_executor.py:1105`, özellikle `:1131`.

Yeni fonksiyon artık yeni SL'i kontrol edip eski stopu geri koymayı deniyor; bu önceki sürümden daha iyi. Ancak yine önce eski stop iptal ediliyor. Ardından ağ kopması/süreç çökmesi olursa geri yükleme kodu çalışamaz. Son çare `_emergency_flatten` de 1. bulgudaki açığı taşıyor.

Kanıt: `check_replace_gap`, işlem sırasının hâlâ CANCEL_OLD → PLACE_NEW olduğunu doğruluyor.

Gerekli düzeltme: Borsanın izin verdiği korumayı kesintisiz sürdüren emir değişim protokolü testnet üzerinde doğrulanmalı. Her adım dayanıklı kayda alınmalı; eski/yeni emirlerin hangisinin canlı olduğu kesin bilinmeli.

### 6. BE başarısızlığı sonraki döngüde yeniden denenmeyebiliyor

Kaynak: `sfp_orb_engine/outcome_tracker.py:562`, `:604`.

Kısmi kâr algılanıp BE güncellemesi False dönerse `quantity`, kalan miktara düşürülüyor; durum OPEN kalıyor. Sonraki mutabakatta kalan miktar artık yeni quantity'nin %65 altına inmediği için BE dalı çalışmıyor. Kârlı kısmi kapanış kanıtı olmasına rağmen giriş stopu ve hedeflenen TP2 yönetimi kalıcı olarak geride kalabilir.

Kanıt: `check_be_retry_lost`: iki mutabakat döngüsü, yalnızca bir BE denemesi.

Gerekli düzeltme: `BE_UPDATE_PENDING` gibi bir iş, miktar azalması koşulundan bağımsız olarak teyide kadar tekrar yürütülmeli; planlanan, gerçekleşen ve kalan miktarlar ayrı tutulmalı.

### 7. TP reddi işlem yönetiminden düşebiliyor

Kaynak: `sfp_orb_engine/binance_executor.py:812`, `:1157`, `:1292`.

MARKET girişte TP1 reddi yalnızca uyarı; sonuç yine LIVE_SUBMITTED. Sonradan limit dolum korumasında TP1 yanıtı kontrol edilmiyor ve True dönüyor. TP2 reddi de yalnızca uyarı. Kalıcı başarısız emir işi/teyitli yeniden deneme yok. Borsada SL bulunması TP1/TP2'nin varlığını garanti etmez.

Kanıt: `check_rejected_tp`, SL kabul + TP1 red kombinasyonunda LIVE_SUBMITTED sonucunu doğruladı.

Gerekli düzeltme: Her hedef emrine kimlikli durum/yeniden deneme; fiyat hedefi geçmişse uygulanacak açık politika; kullanıcıya gerçek koruma/TP durumu.

### 8. Borsa sahipliği ve yeniden başlatma mutabakatı eksik

Kaynak: `sfp_orb_engine/binance_executor.py:286`, `:1358`; `sfp_orb_engine/outcome_tracker.py:55`, `:411`.

JSON okuma hatası boş listeye dönüşüyor. Mutabakat yalnızca yereldeki aktif işlemleri geziyor; borsada bulunup yerelde bulunmayan pozisyonu ele almıyor. Üstelik iptal işlemleri bot emir kimliği yerine semboldeki bütün normal/algo emirlerini siliyor. Aynı sembolde manuel/başka bot emri varsa müdahale edebilir. Yön `abs(positionAmt)` ile kayboluyor.

Kanıt: `check_orphan`: borsada BTC pozisyonu var, yerelde liste boş; hiçbir koruma/uyarı/uzlaştırma işlemi oluşmuyor.

Gerekli düzeltme: Dayanıklı niyet günlüğü, borsa emir kimliği eşlemesi, başlangıç uzlaştırması ve bilinmeyen pozisyonlarda yeni giriş kilidi. Münhasır hesap/sembol sahipliği veya yalnız botun emirlerini yöneten model.

## Ek doğrulanmış sorunlar

- **Bakiye:** Başlangıçta uydurma 100 USDT `simulated=False` saklanıyor; ilk API hatasında bu gerçek bakiye gibi kullanılıyor (`binance_executor.py:90`, `:343`). `check_balance` yeniden üretti. Taze bakiye olmadan yeni giriş reddedilmeli.
- **Kısmi giriş:** İlk gerçekleşen miktar, planlanan toplam miktarın üzerine yazılıyor (`outcome_tracker.py:433`). Emir kalan miktarla dolmaya devam ederse TP1/pozisyon muhasebesi bunu ayrı izlemiyor. `check_partial_entry` yeniden üretti.
- **Hedge mode:** Aynı sembolün LONG/SHORT satırları map'te birbirini eziyor (`binance_executor.py:865`). LONG=1/SHORT=0 sıfır pozisyon gibi görüldü (`check_hedge`). Kontrol anında hesap One-way idi; mevcut hesapta Hedge olayı yaşandı denmiyor. Desteklenmeyen mod başlangıçta reddedilmeli.
- **Kanıtsız PnL:** Pozisyon sıfır ama çıkış kaydı yoksa STOP_LOSS/-1R veya varsayımsal BE/trailing yazılabiliyor (`outcome_tracker.py:545`); `check_unknown_exit` yeniden üretti. Son 20 emir/100 fill ve genel reduceOnly LIMIT sınıflaması da kesin işlem bazlı muhasebe sağlamıyor. Bilinmeyen sonuç uzlaştırma gerektirir; tahmini sonuç gerçek kapanış diye kaydedilmemeli.
- **Haber takvimi:** Son olay 2 Ekim 2026; dosya başlangıçta bir kez yükleniyor, eksik/bozuk dosya boş olay listesiyle işlem iznine dönüşüyor (`config/news_events.json`, `news_guard.py:24`). Taze kapsama ve yeniden yükleme gerekli.
- **Replay/test ayrımı:** `scripts/replay_live_system.py:258` gerçek OutcomeTracker, o da gerçek BinanceExecutor kuruyor. Kendi içinde zorunlu PaperExecutor yok. Kripto replay'i canlı .env ile gerçek hesap yoluna erişebilir. `--scan-once` da canlı .env ile emir yoluna ulaşabilir; singleton guard yalnız açık `--live` argümanında devreye giriyor. Bu incelemede böyle bir gerçek emir gönderilmedi.
- **Risk çarpanı:** Boyutlandırmanın `risk_multiplier` parametresi hâlâ hesapta kullanılmıyor (`binance_executor.py:433`); kripto takip çarpanı sabit 1.0. Bilinçli sabit risk tercihi varsa sözleşme/bildirim bunu açıkça söylemeli.
- **Kesin kayıp garantisi yok:** Sabit ücret/kayma tamponu ve yaklaşık likidasyon formülü ile “asla 5 USD üstü kayıp olmaz” denemez. Yeni leverage bracket sınırı yardımcıdır, gerçek bakım marjı/likidasyon ve gerçekleşen kaybın kesin garantisi değildir.
- **Makro alan kaybı:** Üretici `btc_decoupling_active` dışa aktarıyor; MacroGateClient bu alanı okunan state'e koymuyor, değerlendirme varsayılan False görüyor (`macro_gate_client.py:73`, `:133`).
- **CI:** `unittest discover -s tests` pytest fonksiyonlarını ve makro paketinin tamamını çalıştırmıyor (`.github/workflows/backtest-audit.yml:18`). Güncel ek güvenlik testlerinin geçmesi de aşağıdaki 12 karşı senaryonun güvenli olduğunu kanıtlamıyor.

İlk yerel defter kontrolünde aynı FET kapanışı aynı +4.3191 USDT ile iki kez bulundu. Güncel koda kimlik kontrolü eklendi; mevcut tarihsel kaydın temizlendiği veya gerçek hesap PnL'siyle uzlaştırıldığı bu inceleme kapsamında kanıtlanmadı. Veri sessizce değiştirilmedi.

## Yapılması gerekenler

Önce yeni girişleri durdurabilen, mevcut pozisyon korumasını sürdüren bakım modu. Sonra sırasıyla: doğrulanmış kapanış; limit iptal-dolum yarışı; timeout/UNKNOWN ve kalıcı emir günlüğü; kesintisiz stop değişimi; TP/BE kalıcı yeniden deneme; başlangıç borsa uzlaştırması; test/replay ayrımı; güncel haber/bakiye/muhasebe.

Kabul testleri her emir adımında süreç çökmesi, yanıt kaybından önce/sonra gerçekleşme, 503, SL/TP reddi, kısmi dolum, iptal sırasında dolum, disk yazım hatası ve manuel müdahaleyi kapsamalı. Ardından testnet üzerinde LONG/SHORT giriş, SL, TP1, BE, trailing, TP2, kapanış ve yeniden başlatma doğrulanmalı. Bu kontroller sıfır hata garantisi değildir; mevcut somut hata yollarının kapatılması için gereklidir.

Bu açıklar giderilmeden yeni gerçek para işlemlerini sürdürmeyi önermiyorum. Bu inceleme canlı ayarı kapatmadı ve worker'ı durdurmadı.

Güvenli yeniden üretim:

```powershell
python evidence/live_execution_audit_20261113/recheck_latest.py
python evidence/live_execution_audit_20261113/run_isolated_tests.py tests -q --basetemp=evidence/live_execution_audit_20261113/new_core_temp
```

Yeni ve incelemeye ayrılmış basetemp yolu seçilmeli; pytest bu yolu yeniden oluşturabilir. İlk 14 davranışın tarihsel kaydı `defect_witnesses.json` ve `initial_report.md` içindedir. İlk yeniden üretim scripti eski davranışlara assertion yapar; güncel sonuç için `recheck_latest.py` kullanılmalıdır.
