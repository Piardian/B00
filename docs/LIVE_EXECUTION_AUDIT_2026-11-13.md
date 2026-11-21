# Begonya00 ilk kaynak durumu incelemesi — 13 Kasım 2026

> Bu ilk incelemedir. İnceleme sırasında kaynaklar başka bir süreç tarafından değişti. Güncel sonuç için `LIVE_EXECUTION_AUDIT_CURRENT_2026-11-13.md` okunmalıdır. Aşağıdaki bulguların bazıları sonradan kısmen giderilmiştir; ilk durumdaki 14 yeniden üretim güncel sürümün hata sayısı değildir.

Sonuç: Mevcut sürümün gerçek sermayeyle gözetimsiz çalışmasını güvenli kabul etmiyorum. Giriş, stop değiştirme, kısmi dolum, kapatma ve yeniden başlatma yollarında sermayeyi doğrudan etkileyebilecek açıklar var. Bu rapor bir incelemedir; üretim koduna, canlı ayarlara, pozisyonlara veya emirlere müdahale edilmedi.

## Kanıt ve kapsam

- Çalışma klasörü: `C:\Users\piard\Desktop\Begonya00`. İnceleme başında yürütücü dahil birçok dosya zaten değiştirilmiş/commit edilmemişti; bunlar korunmuştur.
- İncelenen çalışma zinciri: başlatıcı/singleton → veri → SFP/ORB sinyal doğrulama → makro/haber/risk kapıları → OutcomeTracker → Binance giriş/SL/TP → borsa mutabakatı → kapanış/kayıt/bildirim. Makro üretimi, test/araştırma giriş noktaları ve CI da kontrol edildi.
- 827 Python dosya yolu üzerinde kaynak ayrıştırma taraması yapıldı; taranan kaynaklarda sözdizimi hatası bulunmadı. Bu, tüm araştırma modellerinin veya her satırın anlamsal doğrulaması değildir.
- Mevcut `tests` paketi: **85 geçti, 1 kaldı**. `macro_engine/tests`: **282 geçti, 2 kaldı**. Toplam **367 geçti, 3 kaldı / 370**.
- Ayrıca sahte borsa yanıtlarıyla **14 hatalı davranış yeniden üretildi**. Bu testlerin geçmesi güvenlik başarısı değildir: hatanın hâlâ bulunduğunu kanıtlar. Gerçek yürütücü başlatılmadı; ağ, Telegram ve üretim kayıt yazımları kullanılmadı.
- Borsa salt okuma anlık görüntüsü: **13 Kasım 2026 02:02:44–02:02:46 TRT**. Canlı ayar açık, testnet kapalı; hesap One-way modunda. `positionRisk`, `openOrders`, `openAlgoOrders` başarılı yanıt verdi: açık pozisyon ve emir listeleri boştu. Bu yalnızca o anın durumudur.
- Bu klasörde bir SFP/ORB worker gözlendi (PID 31132). Diğer `start_begonya.py` süreci farklı Begonya klasöründeydi; iki Begonya00 worker bulunduğu iddia edilmemektedir. Diskteki kodun çalışan sürece aynen yüklenmiş olduğu ayrıca kanıtlanmadı.

Kanıt dosyaları `evidence/live_execution_audit_20261113/` altındadır: `defect_witnesses.json`, `core_tests.xml`, `macro_tests.xml`, `exchange_snapshot.json`, `process_snapshot.json`, `local_state_summary.json`. Bu dizin mevcut `.gitignore` tarafından dışlanır.

## Kritik bulgular

### 1. Stop ve TP reddedilse bile canlı giriş başarılı sayılıyor

Kaynak: `sfp_orb_engine/binance_executor.py:692`, `:705`, `:721`.

Girişten sonra SL yanıtında `algoId`/durum ve TP1 yanıtında `orderId`/durum kontrol edilmiyor. Her ikisi HTTP hata sözlüğü olsa bile `LIVE_SUBMITTED` dönüyor. Pozisyon stopsuz kalabilir; Telegram başarılı koruma izlenimi verebilir. Testte giriş kabulü + SL/TP reddi kombinasyonu bu sonucu üretti.

Gerekli düzeltme: Her emir borsa kimliği ve durumu ile doğrulanmalı. Koruma kurulamazsa yeni girişler kilitlenmeli; bekleyen giriş iptal edilmeli, gerçekleşmiş miktar gerçek pozisyon yönüyle kontrollü azaltılmalı ve sıfırlandığı doğrulanmalı. Belirsiz sonuçlar hata sayılıp unutulmamalı.

### 2. Break-even/trailing geçişi mevcut stopu önce siliyor

Kaynak: `sfp_orb_engine/binance_executor.py:972`, `:987`, `:1030`, `:1040`; `sfp_orb_engine/outcome_tracker.py:512`, `:253`.

Eski stop iptal ediliyor, ardından yeni stop gönderiliyor. Yeni stop reddedilirse koruma yok; sonuç kontrol edilmiyor. Tracker ve bildirim ise stop taşınmış gibi önceden güncelleniyor. Başarısız geçiş kalıcı olarak `TP1_HIT`/`TRAILING_ACTIVE` durumunda kalabilir; doğrulanmış yeniden deneme işi yok.

Gerekli düzeltme: Eski koruma, yeni koruma doğrulanıncaya kadar korunmalı; borsanın izin verdiği güvenli değişim protokolü uygulanmalı. Yeni stop kurulamazsa eski stop muhafaza edilmeli veya doğrulanmış kapatma yapılmalı. Yerel durum/bildirim ancak borsa teyidi ardından kesinleşmeli. Bunun gerçek API koşulları testnet üzerinde sınanmalı.

### 3. Kapanışta koruma siliniyor, kapanış doğrulanmıyor

Kaynak: `sfp_orb_engine/binance_executor.py:1043`; `sfp_orb_engine/outcome_tracker.py:296`.

`EVENT_CLOSED` önce tüm emirleri iptal ediyor. Ardından pozisyon okuması başarısız olursa piyasa kapatma emri hiç gönderilmiyor. Kapatma emri gönderilse bile yanıt ve kalan miktar kontrol edilmiyor. Tracker kapanışı daha önce deftere yazdığı için bu işlem aktif takipten düşebilir.

Gerekli düzeltme: `CLOSE_REQUESTED`/`CLOSE_UNCERTAIN` durumları kullanılmalı; kapatma ve sıfır pozisyon teyidi tamamlanmadan takip bırakılmamalı. Stopun kaldırılması ve bekleyen girişin iptali ayrı işlemler olmalı; iptal ile dolum arasındaki yarış tekrar sorgulanmalı.

### 4. Ağ hatasında gerçekleşmiş giriş unutulabilir veya tekrar gönderilebilir

Kaynak: `sfp_orb_engine/binance_executor.py:137`, `:662`, `:665`; `sfp_orb_engine/outcome_tracker.py:144`.

İstek, borsada gerçekleşip yanıt kaybolduğunda `_request` POST'u sorgulamadan tekrar gönderiyor. Tüm denemeler başarısızsa veya HTTP 503 belirsiz yanıt dönerse emir `ENTRY_FAILED` sayılıyor; takipte `binance_executed=False` olduğunda mutabakat ve koruma senkronizasyonu atlanıyor. `newClientOrderId` kullanılması tek başına tam idempotency garantisi değildir; aynı niyetin borsadaki sonucu sorgulanmıyor. Algo stoplarında kalıcı istemci kimliği de gönderilmiyor.

Gerekli düzeltme: Niyet/istemci kimliği emirden önce dayanıklı kayda alınmalı. Timeout/bağlantı kopması/503 belirsizliği `UNKNOWN` olmalı; aynı istemci kimliğiyle borsa sorgulanmalı ve sonuç kesinleşmeden yeni giriş açılmamalı.

Binance de belirsiz 503 için başarısızlık varsayılmamasını ve tekrardan önce emir sorgusu/WebSocket doğrulamasını ister: [resmî genel API belgesi](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/general-info).

### 5. Canlı bekleyen emir, spot OHLC ile dolmuş/kapanmış sayılabiliyor

Kaynak: `sfp_orb_engine/outcome_tracker.py:197`, `:229`, `:240`; `sfp_orb_engine/data_provider.py:167`.

Canlı kripto işlemleri için OHLC çıkışını atlayan koruma yalnızca `PENDING_LIMIT` dışındaki dalda. Bekleyen canlı işlem, spot mum dokunuşuyla dolmuş ve stop olmuş sayılabiliyor. Bu varsayım `EVENT_CLOSED` üzerinden gerçek emir iptali ve gerçek piyasa kapatması tetikleyebilir. Testte borsadan hiç dolum teyidi almadan STOP_LOSS ve kapanış senkronizasyonu üretildi. Çok hızlı giriş+çıkış, iki mutabakat arasına sığarsa bekleyen işlem dalı da gerçek emir geçmişinden sonucu çözmüyor.

Gerekli düzeltme: Canlı giriş/dolum/kapanış yalnızca ilgili borsa emirleri ve gerçekleşmelerinden türetilmeli. Paper OHLC simülatörü ile canlı durum makinesi ayrılmalı.

### 6. Emir sahipliği sembol seviyesinde; manuel/başka bot emirlerine dokunabilir

Kaynak: `sfp_orb_engine/binance_executor.py:1072`, `:1048`, `:762`; `sfp_orb_engine/outcome_tracker.py:347`.

`cancel_open_orders(..., order_type="LIMIT")` dahi `allOpenOrders` kullanıyor; yerel bir filtre veya bot emir kimliği yok. Algo iptali de sembolün bütün koşullu emirlerini kapsıyor. Pozisyon miktarı, yöne ve botun işlem kimliğine bağlanmadan `abs(positionAmt)` alınıyor. Aynı sembolde manuel/başka bot pozisyonu varsa yanlış sınıflandırma, emir iptali veya kapatma riski var.

Gerekli düzeltme: İzole hesap/alt hesap veya münhasır sembol sahipliği; işlem → entry/exit/algo kimlikleri arasında kalıcı eşleme; yalnızca sahip olunan emirleri iptal. Beklenmeyen pozisyon bulunduğunda yeni işlem engeli ve operatör uyarısı.

## Yüksek öncelikli bulgular

### 7. İzole marjin/kaldıraç başarısızlığı girişe engel değil

Kaynak: `sfp_orb_engine/binance_executor.py:322`, `:644`.

İzole marjin fonksiyonu HTTP hata yanıtında ve exception durumunda `True` dönebiliyor. Üstelik `execute_signal`, iki kurulum metodunun dönüş değerini hiç kontrol etmiyor. Testte ikisi de `False` iken giriş gönderildi. Mevcut Cross modunun değiştirilemediği bir durumda “yalnız izole” güvencesi uygulanmış olmuyor.

Gerekli düzeltme: Kurulum hatasında giriş reddi; borsa yapılandırmasından gerçek marginType/kaldıraç teyidi.

### 8. İlk bakiye hatasında gerçekmiş gibi 100 USDT kullanılıyor

Kaynak: `sfp_orb_engine/binance_executor.py:93`, `:288`, `:391`.

Başlangıç `_last_known_balance` değeri 100 USDT ve `simulated=False`. İlk bakiye sorgusu başarısızsa bu değer “son geçerli bakiye” sayılıyor. Sonraki hatalarda da yaş sınırı olmayan eski bakiye kullanılıyor. Boyutlandırma böylece doğrulanmamış bir hesaba dayanıyor.

Gerekli düzeltme: Canlı giriş için taze ve doğrulanmış bakiye şartı; erişilemezse yeni giriş reddi. Bakiye hatası mevcut pozisyonların korunmasını/kapatılmasını durdurmamalı.

### 9. Kısmi giriş, TP1 ve miktar muhasebesi hatalı

Kaynak: `sfp_orb_engine/binance_executor.py:705`; `sfp_orb_engine/outcome_tracker.py:352`, `:480`, `:503`.

TP1, limit girişin gerçekleşmesi beklenmeden reduceOnly olarak gönderiliyor; sıfır veya yetersiz pozisyonda reddedilmesi ayrı işlenmiyor. İlk kısmi dolumda planlanan toplam miktarın üzerine mevcut miktar yazılıyor. Miktar %65 altına düştüğünde, kârlı çıkış emri bulunmasa bile `else` dalı manuel TP1 varsayıyor ve stopu girişe alıyor. Miktar azalması tek başına kâr realizasyonu kanıtı değildir. Kapanış R hesabında gerçek parçalı dolum oranları yerine sabit %50/%50 kullanılıyor.

Gerekli düzeltme: Emir bazlı cumulative filled quantity, gerçekleşen çıkış miktarı/fiyatı ve komisyon muhasebesi; kısmi giriş devam ederken korumaların güncellenmesi. TP1 ve BE için kesin gerçekleşme kanıtı.

### 10. Yeniden başlatmada yetim pozisyon/emir keşfi eksik

Kaynak: `sfp_orb_engine/binance_executor.py:256`, `:264`; `sfp_orb_engine/outcome_tracker.py:55`, `:120`, `:330`.

JSON okuma hataları boş listeye dönüşüyor; emir kaydı atomik değil ve yazma hatası yalnızca loglanıyor. Giriş borsada kabul edildikten sonra yerel canlı ilişkilendirme kaydedilene kadar çökme penceresi var. Mutabakat yalnızca yereldeki aktif işlemleri geziyor; borsada olup yerelde bulunmayan pozisyonu sahiplenmiyor veya engel yapmıyor. `binance_orders` dosyası da kapanış durumlarına düzenli ilerletilmiyor.

Gerekli düzeltme: Başlangıçta borsa pozisyonları + normal/algo emirleri + kalıcı niyet günlüğü uzlaştırılmalı; eksik/bozuk durum yeni girişleri kilitlemeli. Emir gönderiminden önce dayanıklı niyet kaydı ve yeniden başlatma testleri gerekli.

### 11. Çıkış kanıtı eksikse sonuç uydurulabiliyor; defterde gerçek mükerrer kayıt var

Kaynak: `sfp_orb_engine/binance_executor.py:774`, `:820`, `:846`; `sfp_orb_engine/outcome_tracker.py:463`, `:303`.

Son 20 emir ve son 100 fill, işlem kimliğine kesin bağlanmadan zaman/yön ile toplanıyor. Genel reduceOnly LIMIT, TP1 olarak sınıflanabiliyor. Pozisyon sıfır ve çıkış kaydı bulunamazsa kod yine STOP_LOSS/-1R veya varsayımsal BE/trailing sonucu yazabiliyor. Bilinmeyen sonuç bilinmeyen bırakılmıyor.

Mevcut defterde `FETUSD_1794501151` aynı kapanış ve aynı +4.3191 USDT ile iki kez bulunuyor. Bu gerçek kayıt sorunudur; hangi çalışma anında oluştuğu bu incelemede belirlenmedi. `_close_trade` mükerrer kapanışı engellemiyor; kapalı defter ve aktif liste iki ayrı dosyada ayrı zamanlarda yazılıyor.

Gerekli düzeltme: Bilinmeyen çıkış için `RECONCILIATION_REQUIRED`; kimlik bazlı benzersiz kapanış ve işlemsel kayıt. PnL, gerçek tüm fill/komisyon/funding kaynaklarıyla uzlaştırılmalı; mevcut mükerrer kayıt inceleme yapılmadan sessizce silinmemeli.

### 12. Haber koruması güncel değil ve eksik takvimde izin veriyor

Kaynak: `config/news_events.json:60`; `sfp_orb_engine/news_guard.py:24`, `:44`.

Takvimdeki son planlı olay **2 Ekim 2026**. Haber dosyası yalnızca nesne oluşturulurken yükleniyor; güncellik/kapsama süresi kontrolü yok. Eksik/bozuk dosya boş olay listesine, boş liste de “işlem yapılabilir” sonucuna dönüşüyor. Makro takvim üretimi bulunması, bu ayrı mikro haber dosyasının güncel olduğunun kanıtı değildir.

Gerekli düzeltme: Güncel kaynağa bağlı otomatik takvim, kapsama/freshness denetimi ve periyodik yeniden yükleme. Haber koruması zorunluysa veri bilinmezliğinde yeni giriş reddi.

### 13. Test/replay ve CLI giriş noktalarında canlı yürütücü yeterince ayrılmamış

Kaynak: `scripts/replay_live_system.py:259`; `sfp_orb_engine/outcome_tracker.py:45`, `:125`; `sfp_orb_engine/run_engine.py:5`, `:157`.

Replay, gerçek `OutcomeTracker` oluşturuyor; tracker koşulsuz `BinanceExecutor` oluşturup kripto kayıtlarında `execute_signal` çağırıyor. Replay kendi içinde yürütücüyü zorunlu paper yapmıyor. Canlı `.env` ile kripto replay/testi yürütmek gerçek hesap erişimine ve uygun sinyal varsa emir girişine yol açabilir. Bu incelemede gerçek replay emri gönderilmedi; testler bu nedenle özel yalıtılmış çalıştırıcıyla yürütüldü.

`--scan-once` da canlı `.env` ile gerçek işlem yoluna erişebilir. Singleton koruması yalnızca argümanlarda `--live` varsa çalışıyor; argümansız varsayılan çalışma da canlı döngü başlatmasına rağmen aynı ilk guard'a girmiyor. Tarama/test isimleri güvenli çalışma modu garantisi değil.

Gerekli düzeltme: Yürütücü dependency injection; araştırmada zorunlu ağsız PaperExecutor; açık canlı mod şartı; tüm canlı emir yollarında ortak hesap/süreç kilidi. Araştırma çocuk süreçlerinden gerçek hesap anahtarları çıkarılmalı.

## Diğer teknik ve operasyonel eksikler

- **Risk çarpanı uygulanmıyor:** `calculate_sizing_and_leverage(... risk_multiplier=...)` parametresi hesapta kullanılmıyor (`binance_executor.py:365`). 1.0 ve 0.25 çarpanı aynı miktarı üretti. Kripto defterinde de çarpan sabit 1.0 (`outcome_tracker.py:107`). Bu tercih bilinçliyse arayüz ve makro risk sözleşmesi açıkça düzeltilmeli; makro azaltmanın fiilen uygulandığı iddia edilmemeli.
- **Hedge mode desteklenmiyor ve reddedilmiyor:** `get_all_positions_map` aynı sembolün LONG/SHORT satırlarını birbirinin üzerine yazıyor; yönü siliyor (`:762`). Testte LONG=1, SHORT=0 sonucu sıfır çıktı. Anlık kontrolde hesap One-way idi, dolayısıyla bu hata o anda Hedge modunda yaşanmış değildir. Başlangıçta desteklenmeyen mod reddedilmeli. [Binance emir sözleşmesi](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/trade) Hedge modunda positionSide ister ve reduceOnly kullanımını sınırlar.
- **Fiyat/miktar yuvarlama genel filtrelere doğru değil:** Ondalık basamak sayısını `round(-log10(step))` ile bulmak 0.25/0.05 gibi adımlarda bozuluyor (`:270`). Testte 100.25 → 100.2, 0.15 → 0.1. Bu sentetik filtre örneğidir; incelenen hesabın o an belirli bir sembolde bu hatayı yaşadığı iddia edilmiyor. Decimal tabanlı adım katları, MARKET_LOT_SIZE ve fiyat/miktar sınırları doğrulanmalı. Filtre yokken varsayılanla işlem açılmamalı; yuvarlama sonrası SL/entry/TP sırası yeniden doğrulanmalı.
- **Kesin 5 USD maksimum kayıp/likidasyon garantisi doğru değil:** Boyutlandırma sabit komisyon/kayma varsayımı kullanıyor (`:403`, `:429`); gerçek dolum sonrası risk yeniden doğrulanmıyor. `1/leverage` yaklaşımı gerçek bakım marjı kademelerini ve likidasyon fiyatını doğrulamıyor (`:448`). Gap, kayma, ücret/funding ve koruma hatasıyla gerçekleşen zarar bütçeyi aşabilir. Bu değer ancak hedef/model bütçesi diye sunulmalı; kesin garanti diye değil.
- **TP2, TP1 sonrası uygulama çalışınca kuruluyor:** Başlangıçta borsaya TP2 konmuyor (`:705`, `:989`). Bot/ağ durursa TP1 sonrası kalan miktar orijinal stopla kalabilir; BE ve TP2 otomatik devam etmeyebilir. Mutabakat tarama başına bir kez, aynı süreçte veri/grafik/Telegram işleriyle birlikte yürütülüyor (`engine.py:373`). Son gözlenen döngüler 2.59–19.24 saniye sürdü, yapılandırılmış periyot 60 saniye; bunun her koşulda “derhal BE” olduğu söylenemez. Ayrı koruma/mutabakat worker'ı ve borsa tarafında korunabilen emir tasarımı gerekli.
- **Makro durumun bir alanı tüketicide kayboluyor:** Üretici `btc_decoupling_active` dışa aktarıyor (`macro_engine/graph/macro_graph.py:534`), `MacroGateClient.get_macro_state` bunu döndürmüyor; sonraki değerlendirme hep varsayılan False okuyor (`macro_gate_client.py:73`, `:145`). Bu özelliğe dayanan hafta içi kararlar beklenenden farklı olabilir.
- **Veri kaynağı ile icra kaynağı farklı:** Kripto ana veri spot Binance; icra Futures. Açılmış işlemlerde bazı korumalar eklenmiş olsa da bekleyen işlem hatası sürüyor. Eksik hacim fiyat aralığından yapay üretiliyor (`data_provider.py:135`); bunun gerçek işlem hacmi/absorpsiyon kanıtı olduğu varsayılmamalı.
- **CI kapsamı yetersiz:** İş akışı `python -m unittest discover -s tests -v` çalıştırıyor; pytest fonksiyon testlerini ve `macro_engine/tests` paketini bütünüyle çalıştırmıyor (`.github/workflows/backtest-audit.yml:23`). Canlı yürütücüye ait emir reddi/timeout/çökme/kısmi dolum kabul testleri mevcut pakette yok.

## Kalan üç mevcut testin açıklaması

1. `tests/test_live_execution_policy.py::test_macro_neutral_missing_and_corrupt_are_vetoed`: Test EURUSD NEUTRAL_RANGE'e izin bekliyor; mevcut kod bunu açıkça yasaklıyor. Politika/test uyumsuzluğu.
2. `macro_engine/tests/test_entry_mechanics.py::test_calculate_ce_entry_short_fvg`: Test uzak FVG midpoint 1.1020 bekliyor; mevcut 0.8 ATR yakınlık filtresi FVG'yi reddedip sweep midpoint 1.1015 üretiyor. Kural/test uyumsuzluğu; testi geçirmek için strateji kuralı değiştirilmedi.
3. `macro_engine/tests/test_telegram_dedup.py::TelegramDeduplicationTests::test_failure_does_not_clear_date_lock`: Eski test başarısız teslimatta tarihi teslim edilmiş gibi kilitlemeyi bekliyor; mevcut kod tekrar deneme için FAILED_RETRY_PENDING tutuyor. Test beklentisi mevcut teslimat sözleşmesiyle uyuşmuyor.

İlk denemede pytest'in varsayılan geçici klasöründe Windows erişim hatası alındı; yeni, bu incelemeye özel `--basetemp` yollarıyla tekrar çalıştırıldı. Son raporlanan 370 testte bu kurulum hataları yoktur. Windows asyncio'nun kendi loopback soketine izin verildi; dış ağ bağlantıları engellendi. Bu test sonuçları canlı borsa entegrasyonu başarısı değildir.

## Düzeltme ve kabul sırası

1. Yeni canlı girişleri ayrı bir anahtarla durdurup mevcut pozisyon koruma/mutabakatını çalışır bırakacak güvenli bakım modu.
2. Giriş, SL, TP, iptal ve kapanışa kimlikli, kalıcı, tekrar çalıştırılabilir durum makinesi; `UNKNOWN` durumunda yeni giriş engeli.
3. Gerçek borsa fill'lerine bağlı kısmi dolum ve TP yönetimi; stop değişimi ve kapanış teyidi.
4. Başlangıç borsa mutabakatı ve yetim emir/pozisyon yönetimi; test/replay/CLI ayrımı ve bot emir sahipliği.
5. Güncel haber takvimi, taze bakiye/filtre koşulları, gerçek maliyet ve miktar muhasebesi; mükerrer defter kaydı incelemesi.
6. Offline kabul testlerinde timeout öncesi/sonrası gerçekleşme, 503 belirsizliği, SL/TP reddi, kısmi giriş/çıkış, iptal-dolum yarışı, disk yazım hatası ve her emir adımında süreç çökmesi.
7. Ardından Binance testnet üzerinde LONG/SHORT, giriş, TP1, BE, trailing, TP2, SL, manuel müdahale ve yeniden başlatma doğrulaması. Testnet başarıları da canlı piyasada sıfır hata/zarar garantisi oluşturmaz.

Bu açıklar giderilmeden yeni gerçek para işlemlerini sürdürmeyi önermiyorum. İnceleme sırasında bot durdurulmadı ve canlı ayar kapatılmadı.

## Güvenli tekrar üretim komutları

Proje kökünde:

```powershell
python evidence/live_execution_audit_20261113/reproduce_execution_faults.py
python evidence/live_execution_audit_20261113/run_isolated_tests.py tests -q --basetemp=evidence/live_execution_audit_20261113/new_core_temp
python evidence/live_execution_audit_20261113/run_isolated_tests.py macro_engine/tests -q --basetemp=evidence/live_execution_audit_20261113/new_macro_temp
```

Geçici klasör için yeni, bu işe ayrılmış bir yol seçilmeli; pytest verilen basetemp yolunu yeniden oluşturabilir. `read_exchange_snapshot.py` yalnızca izin listesindeki GET sorgularını yapar; API anahtarı/secret, imza ve hesap kimliği kanıt dosyasına yazılmaz.
