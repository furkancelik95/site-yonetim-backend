# 12 — Açık kararlar

**Yapay zekâ için kural:** bu listedeki bir konuya dokunan bir iş gelirse **kural uydurma.**
"Şu anki davranış" sütununu uygula ya da issue'ya yazıp sor. Karar verilince madde buradan
silinir ve ilgili dokümana taşınır.

| # | Konu | Şu anki davranış | Öneri | Karar | Bloke ettiği |
|---|---|---|---|---|---|
| **K1** | **Online ödeme** | Yok. Tahsilat yönetici tarafından elle girilir | PRD bunu "kesin, MVP" diyor ve pilot hedefi koyuyor (%35 online tahsilat). Platform parayı **tutmamalı / üzerinden geçirmemeli** (6493 sayılı Kanun) — lisanslı PSP'nin pazaryeri ürünü (ör. iyzico Pazaryeri) ile para doğrudan sitenin hesabına gider. Sağlayıcı seçilmeli | Burhan + ortaklar | Online tahsilat, banka eşleştirme |
| **K2** | Gecikme tazminatı oranı ve yöntemi | Aylık %5, günlük = aylık/30, 5 gün tolerans, anaparadan (`04` §6) — **ama referansta deftere yazılmıyor** **26.10.2026 (P03a, PM):** opsiyonel, site kararı — `late_fee_enabled` (varsayılan **kapalı**), oran ≤ %5 / yöntem / tolerans finans parametresi. **27.10.2026 (P03b):** motor yazıldı — açıkken ay sonu işi (`run-finance-jobs`, hesap başına aylık tek `late_fee` hareketi, ana borç dökümü `late_fee_accruals`) + tahsilat anında o güne kadarki tazminat; gün bazlı / tam ay yöntemi, tavan (`late_fee_cap_percent`), asgari tutar, yöntemin yürürlüğünden önceye işletilmez, ödeme planı süresince (plan bozulmadıkça) işlemez, tazminata tazminat yok (`04` §6). Oran/yöntemin hukuki teyidi hâlâ açık. | Hukuki teyit: günlük mü aylık mı işletilir, tolerans var mı, kıst ay nasıl sayılır | Hukuk | Gecikme işi |
| **K3** | Aylık tutarın yuvarlama farkı | `round(yıllık/12)` her ay → yılda birkaç kuruş kayıp | Yıllık tutar `distribute()` ile 12 aya bölünür, farkı ilk aylar taşır (`04` §3) **27.10.2026 (P03b, D-5 — Yazılım Dokümanı §8.18 "toplamlar her zaman korunur" kesin kural):** uygulandı; 1.000 TL/yıl → Ocak–Nisan 83,34, Mayıs–Aralık 83,33. | Uygulandı | — |
| **K4** | Avansın sonraki borca mahsubu | Bakiye doğru, ama avans yeni borca mahsup kaydı üretmiyor | Tahakkuk kaydında hesabın avansı önce yeni borca mahsup edilir (`04` §5.1) **27.10.2026 (P03b, D-6 — §8.9, FIN-08 S2):** uygulandı; kesinleşen tahakkukta ve satır düzeltmesinde kullanılmamış tahsilat yeni borca `payment_allocations` (mahsup kaydı) olarak düşer, mahsup sırasına göre. | Uygulandı | — |
| **K5** | Bildirim sağlayıcısı | **PM (25.10.2026): "Teklif toplayın, birlikte seçelim"** (Netgsm, İleti Merkezi, Verimor; e-posta ayrı). **Uygulandı (27.10.2026, göç 0043):** sağlayıcıdan bağımsız `SmsProvider`/e-posta/push arayüzü + **test sağlayıcısı** (`services/channels.py`): gönderim, teslim ve SMS adedi kaydı gerçekteki gibi, mesaj dışarı gitmez. Kanal tercihi, sessiz saat kuyruğu, kritik bildirimde 2 dk SMS yedeği, site SMS hesabı ve kotası (`06` §2.21a). Test sağlayıcısının son mesajları (kodlar) yalnız geliştirme/demoda görünür (`TEST_INBOX_ENABLED`, üretimde açılamaz). Kalan: sağlayıcı seçilince gerçek adaptör; aylık kota miktarı (A-08, şimdilik `SMS_DEFAULT_MONTHLY_QUOTA=1000`) | SMS (paralı, ölçeğe göre maliyet), e-posta, mobil push. Önce sağlayıcıdan bağımsız bir gönderim arayüzü + "yalnız kaydet" adaptörü | Burhan + ortaklar | Gerçek bildirim |
| **K6** | Mobil uygulama | Yok. Web önce | Tek uygulama + girişte site seçimi (ucuz) mı, müşteri başına uygulama (her müşteri için ayrı mağaza kaydı) mı | Burhan + ortaklar | Mobil |
| **K7** | Muhasebe/ERP aktarımı | Yok | PRD ilk aday olarak "Kivi" diyor (netleşmedi). Önce sağlayıcıdan bağımsız bir muhasebe fişi dışa aktarımı; adaptörler sonra. Fiş formatı ve hesap planı mali müşavirle | Mali müşavir + ürün | ERP |
| **K8** | KVKK saklama süreleri ve metinler | **PM kararı (25.10.2026): dokümandaki varsayılanlar — "kanunda belirtilen süreler kadar".** **Uygulandı (27.10.2026, göç 0038):** kategori × süre tablosu (`domain/retention.py`; ekran KVKK › Saklama politikası, `…/settings/retention`). Ziyaretçi/plaka 6 ay (üst sınır 24; kaynak hâlâ `security_settings` — ikileme yok), reddedilen kayıt başvurusu 6 ay (dokümanda süre yok; ziyaretçi varsayılanı öneri), acil durum yoklaması 30 gün (kategori tanımlı; P12 `emergency_settings` deposu `retention.register_store` ile bağlanmalı), finansal kayıtlar 10 yıl ve personel kayıtları 10 yıl **yalnız bilgi** (otomatik işlem yok). Hukuki teyit bekleyen kategorilerde otomatik uygulama **varsayılan kapalı**; yönetici bekleyen kayıt sayısını görür, elle uygular ya da açar. Gece işi `run-kvkk-jobs`; her uygulama `retention_runs` silme raporuna yazılır. VERBİS envanteri dökümü (CSV/Excel). Belge arşivinde belge başına `retention_years` bilgi amaçlı kalır | Hukukçu: kategori süreleri (özellikle başvuru, personel, log), canlıda otomatiğin açılması | Hukuk | Canlı pilot |
| **K9** | Kıst hesap (ay ortası taşınma) | Yok: tahakkuk tarihinde kim aktifse ayın tamamı ona | Gün bazlı paylaştırma seçeneği | Ürün + mali müşavir | Tahakkuk |
| **K7** | Muhasebe/ERP aktarımı | Yok **26.10.2026 (P03a, PM: Kivi görüşmesi bekleniyor):** genel fiş dosyası (CSV/Excel, `AccountingExportAdapter`) yazıldı; Kivi biçimi görüşmeden sonra. | PRD ilk aday olarak "Kivi" diyor (netleşmedi). Önce sağlayıcıdan bağımsız bir muhasebe fişi dışa aktarımı; adaptörler sonra. Fiş formatı ve hesap planı mali müşavirle | Mali müşavir + ürün | ERP |
| **K8** | KVKK saklama süreleri ve metinler | **PM kararı (25.10.2026): dokümandaki varsayılanlar.** Ziyaretçi ve plaka kayıtları için site ayarı `security_settings.retention_months` (varsayılan 6, üst sınır 24); gece işi `run-security-daily` süresi dolanları anonimleştirir, ama site ayarı `auto_anonymize` **varsayılan kapalı** — hukuk onayı gelince açılır. Belge arşivi (servis isteği 78): belge başına `retention_years` (RAP-03); doküman varsayılan vermediğinden **boş** (= kanuni süre), bilgi amaçlı, **otomatik silme yok**. Diğer kategoriler (finans, log, başvuru…) hâlâ tanımsız | Hukukçu belirler: finansal kayıt, kişi, ziyaretçi, plaka, log, sakin kayıt başvurusu (bekleyen/reddedilen), banka ekstresi önizlemesi (6 saat) için ayrı süreler | Hukuk | Canlı pilot |
| **K9** | Kıst hesap (ay ortası taşınma) | Yok: tahakkuk tarihinde kim aktifse ayın tamamı ona **26.10.2026 (P03a, PM: gün bazlı):** parametre `proration = day` (varsayılan) / `month`. **27.10.2026 (P03b):** motor dönem içindeki her ilişki dilimine gün oranında pay yazar (15/31 kiracı, 16/31 malik; kuruş `distribute`); `month` = tahakkuk tarihinde etkin kişi ayın tamamı. Etkin kimsenin olmadığı günlerin payı yazılmaz, uyarı. | Gün bazlı paylaştırma seçeneği | Ürün + mali müşavir | Tahakkuk |
| **K10** | Satışta devir öncesi borç | **Karar (PM, 25.10.2026): eski malikte kalır.** Malik değişimi (`ownership-transfer`) yalnız `debt_policy: stays_with_seller` kabul eder; eski malikin cari hesabı açık kalır, yeni malike yeni cari açılır, yeni malik devir tarihinden sorumlu | Borcun yeni malike devri seçeneği hukuki teyit gelirse eklenir | — | — |
| **K11** | Borçlu bölüme hizmet kısıtlaması | **Karar (PM — "site yönetimi kararıyla kısıtlanabilir", avukat görüşü bekleniyor; uygulandı 27.10.2026, göç 0033):** site parametresi, **varsayılan kapalı** (Yazılım Dokümanı §14.2 "borçlu sakinin rezervasyonu kısıtlanmaz" varsayılanı korunur). Açıksa bölümün açık borcu ≥ `debt_min_amount` **ve** en eski açık borcun vadesi ≥ `debt_min_days` gün geçmişse rezervasyon (sakin, sakin adına, bekleme listesi ve teklif kabulü) 409 `debt_restricted` + Türkçe gerekçe. Parametre GEÇİCİ olarak `reservation_settings`'te; finans parametreleri (SR 33, `finance_parameter_versions`) gelince oraya taşınmalı; ücretli hizmet gibi diğer isteğe bağlı hizmetlere de oradan uygulanmalı | Avukat görüşü: kısıtın hukuki sınırı | Hukuk + ürün | Ücretli hizmet kısıtı |
| **K12** | Platform yöneticisinin müşteri paneline destek erişimi | Yok. Platform yöneticisinin site üyeliği yok | Ayrı yetki, süreli, müşteri onaylı, her giriş denetim kaydında | Burhan + hukuk | Destek |
| **K13** | Fiyat paketleri | Planlar var, fiyat yok | | Ortaklar | Faturalama |
| **K14** | Merkezi ısıtma tüketim bileşeni | **Karar verildi (PM, 25.10.2026): "Pilot sonrası."** Sayaç kartı ve okuma (OPS-05, istek 57) yapıldı (göç 0032): endeks, tüketim, %X sapma onayı, okunamadı, sayaç değişimi, sakin görünümü. Okumalar **tahakkuk motoruna beslenmez**; ısıtma %70 eşit + %30 m² sürer (`10-demo-veri.md` §3) | Pilot sonrası `by_meter_consumption` beslemesi + eksik okuma politikası (K23 tahmin kuralı) | Ürün | Isıtma dağıtımı |
| **K15** | Aidatta vergi, e-arşiv, tahsilat makbuzu | Yok. Site yönetimi KDV mükellefi değil kabulü. Makbuz **verisi** var (`GET …/payments/{id}`), numara yok (`receipt_number = null`) | Makbuz gerekli mi, numaralandırma kuralı | Mali müşavir | Makbuz |
| **K16** | Excel aktarımında aynı kişinin birden çok bölümü | **Karar (PM, 25.10.2026): ad + telefon aynıysa tek kişi**, önizlemede `person_merges` ile gösterilir; sitede kayıtlı aynı kişi (ad + telefon) yeniden açılmaz; kişi birden çok bölüme bağlanır. Telefonu olmayan ya da yalnız e-postası aynı satır birleştirilmez | — | — | — |
| **K17** | Hisseli mülkiyette (birden çok aktif malik) borç kime | Tek kişiye: hissesi büyük, eşitse başlangıcı eski olan (`04` §4.5). **PM 25.10.2026: bugünkü gibi kalsın** | Hisse oranında bölmek (her malike `distribute` ile pay) — ama her malikin ayrı cari hesabı ve ayrı tahsilatı gerekir | Burhan + ürün | Tahakkuk |
| **K18** | Talep durum geçişleri ve sakinin yetkileri | **Karar (PM, 25.10.2026 — "dokümandaki akış"; uygulandı, göç 0031):** Açık → Atandı → İşlemde → Beklemede → Çözüldü → Kapandı · İptal geçiş tablosu (`domain/operations.TRANSITIONS`, tablo dışı 409 `invalid_transition`); atama açık talebi "Atandı" yapar; kapandı/iptal yeniden açılmaz (dokümanda yeniden açma yok); sakin kendi talebini iş başlamadan (açık/atandı) iptal eder; "Çözüldü"den sonra sakin onayı + 1–5 puan, `auto_close_days` (varsayılan 3) yanıtsızsa `run-request-jobs` kapatır; puan ≤ eşik (varsayılan 2) yöneticiye bildirim; sakin açtıysa personel doğrudan kapatamaz (409 `awaiting_confirmation`); durum değişince sakine bildirim | — | Burhan + ürün | — |
| **K19** | Portföyde site "sağlık durumu" | Hesaplanmıyor; ham ölçüler dönüyor (tahsilat oranı, açık bakiye, geciken talep) | Örn. tahsilat oranı ≥ %90 ve 60+ gün borç yok → iyi; %70–90 → dikkat; altı → sorunlu. Eşikler ürün kararı | Burhan + ürün | Portföy rozeti |
| **K20** | Rol sırası (yetki devri ve eskalasyon için "aynı veya üst rol") | **Karar verildi, uygulandı (PM kararı 25.10.2026; P16a, 26.10.2026).** Rol sırası **veridir**: her rolün düzeyi var (1 en üst), varsayılan Yönetici (1) > YK üyesi (2) > Muhasebe = Denetçi = İK sorumlusu (3) > Teknik = Güvenlik = Görevli (4); site şablonun düzeyini ve özel rolün düzeyini değiştirir (PM notu: "site yönetimlerinin veya sistem yöneticisinin belirleyeceği yetki matrisine göre"). Yetki devri: devralan aynı ya da daha üst düzeyde bir role sahip olmalı (ONY-03 adım 2). Eskalasyon hedefi kuralda yine açıkça seçilir; rol sırası yalnız **öneri** verir (`GET …/approval-rules/escalation-suggestion`) — otomatik seçim yok | `05` §3–§4.2 | PM | — |
| **K33** | M'ye ulaşılamayan adım | "Ret hesaba sayılır"da rettler M'yi imkânsız kılsa da talep beklemede kalır (otomatik ret yok, 6.3); ekranda `quorum_unreachable` uyarısı; talep eden geri çekebilir, eskalasyon hedefi karar verebilir | Yazılım Dokümanı'nda yazılmamış: otomatik ret mi, yöneticiye uyarı mı | Ürün | Onay |
| **K34** | Yetki devrinin anlamı (K20'ye bağlı) | Devir yalnız aynı role ve kişi bir talepte bir kez karar verdiği için, devralan çoğu zaman zaten kendi hakkıyla listede; devir yalnız devralanın hakkı yokken işe yarar (ör. role adım açıldıktan sonra katıldı) | Rol sırası (K20) belirlenince üst rol, alt rolün hakkını vekâleten kullanır; ya da "kişi" tipli onaycı adımı | Ürün | Yetki devri |
| **K21** | Mevcut akışların onay mekanizmasına bağlanması | Bağlı değil: kayıt başvurusu, iade, tahakkuk, rol değişikliği doğrudan yetkiyle (Furkan, 19.10.2026: "şimdilik bağlama"; 24.10.2026: ortakların K20/K21 kararından sonra bağlanır, önce kayıt başvurusu; Burhan'a önceden haber verilir, frontend aynı anda çıkar; 25.10.2026: **yeni modüller** — satın alma, rezervasyon, tadilat vb. — ilk günden onay mekanizmasıyla yazılır, bekleme yalnız mevcut akışlar için; yeni işlem türleri o modülle eklenir) | Yazılım Dokümanı 6.1 "hiçbir modül kendi onay mantığını yazmaz". Önce kayıt başvurusu, sonra iade/tahakkuk; frontend akışı "onaya gönderildi" (202) olur. **25.10.2026 (P02):** yeni işlem "malik değişimi" (`ownership_transfer`) ilk günden bağlı (kural varsa 202); kayıt başvurusunun bağlanması P16 paketinde, P02 başvuru akışına dokunmadı. **27.10.2026 (P10):** satın alma — `quote_exception`, `purchase_request`, `purchase_order`, yeni `invoice_difference` — ilk günden bağlı. **27.10.2026 (P03b — tahakkuk adımı):** "Tahakkuk" kuralı varsa taslak onaya gider, onaylanınca tahakkuk tarihinde kesinleşir (otomatik takvim taslağı kesimden 5 gün önce hazırlar); kural yoksa bugünkü gibi. "Tahakkuk düzeltme", "Aidat kuralı" ve "Bütçe" (işletme projesi kesinleştirme dahil) da bağlandı. | Furkan + Burhan | Onay kapsamı |
| **K22** | Finans sorumlusu modeli | Bölüm × kişi × tür (malik/oturan) cari hesabı; ödeyeni borç türü belirler (`04` §4.5, KMK m.22). **PM 25.10.2026: malik ve oturan ayrı kalsın (bugünkü).** Hisse toplamının tam %100 olması günlük ekleme akışında ara durum olarak serbest; canlıya geçiş kontrol listesinde zorunlu madde (D-19) | Yazılım Dokümanı YAP-04: bölümde tarih aralıklı tek "finans sorumlusu" bayrağı ve hisselerin tam %100 olması zorunlu | Ürün + mali müşavir | Cari, tahakkuk |
| **K23** | Tahakkuk kaynağı | İşletme projesinden (KMK m.37) **26.10.2026 (P03a, PM: site seçer):** parametre `charge_source = budget_plan` (varsayılan) / `billing_rule`. **27.10.2026 (P03b):** aidat kuralları (FIN-02: tip, kapsam, katsayı, muafiyet, malik kalemi, versiyon, deneme hesabı, "Aidat kuralı" onayı) yazıldı; motor kaynağı dönemin parametresinden okur. Tüketim, blok ve "sabit + oran" kural tipleri ile asgari/azami tutar sonraki adım. | Yazılım Dokümanı FIN-02: versiyonlu aidat kurallarından; bütçeden aidat türetmek Faz 2 | Ürün | Tahakkuk, bütçe |
| **K24** | Mahsup sırası | Aynı vadede önce gecikme tazminatı (TBK m.100, `04` §5.1) **26.10.2026 (P03a, PM: mevcut kalır):** `allocation_order = late_fee_first` (varsayılan) / `principal_first` parametre olarak gösterilir. | Yazılım Dokümanı §8.7: önce ana borç, sonra gecikmesi | Hukuk | Tahsilat |
| **K25** | Vade ve dönem varsayılanları | Kesim ayın 1'i, vade +14 gün, dönem = takvim ayı (`04` §7.2) **26.10.2026 (P03a, PM: varsayılan doküman):** `due_day = 10` parametresi. **27.10.2026 (P03b):** vade = dönemin `due_day`'i (kesimden önceye düşerse sonraki ayın aynı günü); sabit +14 kalktı; taslak dönem başı − 5 (otomatik takvim `draft_lead_days`). Özel dönem tanımları (FIN-04) sonraki adım. | Yazılım Dokümanı: vade ayın 10'u, dönem başından 5 gün önce taslak, özel dönem tanımları | Ürün | Tahakkuk |
| **K26** | Talep yorumu ile iç not | **Karar (PM, 25.10.2026; uygulandı, göç 0031):** iç not ayrı, değişmez kayıt (`request_internal_notes`, `/requests/{id}/internal-notes`, `requests.assign`); talep yanıtında, olay geçmişinde, sakin uçlarında ve bildirimlerde hiç dönmez. Yorumlar sakine görünmeye devam eder | — | Ürün | — |
| **K27** | Adlandırma: "incidents" | `incidents` = güvenlik olay kaydı — **karar (Furkan, 24.10.2026): ad değişmez**; belgedeki "ana olay" `outages` adıyla yapıldı (25.10.2026, göç 0031) | Yazılım Dokümanı'nda `incidents` = talepleri toplayan "ana olay" (HIZ-02); güvenlik olayı "nöbet defteri" | Burhan + Furkan | Talep, güvenlik |
| **K28** | Demirbaş mı teknik varlık mı | **Karar verildi (PM, 25.10.2026): "Ayrı listeler."** Uygulandı (göç 0032): `assets` mali demirbaş (bedel, zimmet) olarak kalır; `technical_assets` (kod `TV-0001`, kategori, marka/model/seri no, garanti, bakım sözleşmesi, sorumlu firma) + yasal muayene takvimi (60/30/7 gün uyarısı, rapor zorunlu, olumsuz → düzeltme talebi) + periyodik bakım planı (planlanan tarihte talep/iş emri) + zaman çizelgesi ve yıllık maliyet. İş emri = talep modülündeki talep; malzeme maliyeti iş emri–stok bağı gelince | — | Ürün | — |
| **K29** | Personel–kullanıcı bağı | **Karar verildi (PM, 25.10.2026): "Bağlansın, ayrılınca erişim kapansın."** Uygulandı (göç 0029): kart bir giriş hesabına bağlanır (`staff_members.user_id`); ayrılış tarihi geçince bağlı hesabın site üyeliği pasifleşir (gece `run-staff-jobs` + erişim çözümlemesi bir sonraki istekte düşürür). Personel kendi vardiyasını, izin talebini ve QR/konumlu giriş-çıkışını `/sites/{slug}/me/*` ile kullanır. Kart yeniden açılırsa erişim kendiliğinden açılmaz (Kullanıcılar ekranından). Belgedeki "aynı telefonla otomatik eşleştirme" yapılmadı: kullanıcı kaydında telefon yok — eşleşme elle seçilir | — | Ürün | — |
| **K30** | Otopark modeli | **PM kararı (25.10.2026): ayrı kaynak, bölüme tarihçeli tahsis (OTP-01).** `parking_spaces` + `parking_allocations` (göç 0030); `parking` bölüm tipi mevcut sitelerde kalır. Açık: ücretli yerin dönem dışı ücrete bağlanması, ilişki bitince tahsisin kendiliğinden bitmesi, bölüm başına plaka sınırı (araç tablosu P02 ile) | Yazılım Dokümanı OTP-01: park yeri ayrı kaynak, bölüme tarihçeli tahsis | Ürün | Otopark |
| **K31** | Anket gizliliği | Bölüm başına bir oy, kim verdiği tutulmaz | Yazılım Dokümanı ILT-03: anket bazında "anonim mi" ve "bölüm başına tek yanıt mı" seçeneği | Ürün + hukuk | Anket |
| **K32** | Sakine gider şeffaflığı | Gerçekleşen giderler tedarikçi adı ve fatura görüntüsüyle açık | Yazılım Dokümanı RAP-02: kişi bilgisi içermeyen, onaylı özet | Ürün + hukuk | Şeffaflık |

### Sözleşme performansı (P11, 27.10.2026) — uygulanan varsayımlar
| Konu | Şu anki davranış | Bekleyen |
|---|---|---|
| Bedel geçmişi (Burhan'ın notu) | `contract_amounts` değişmez; artış ve bedel düzenlemesi `effective_from` ile yeni satır; o tarihten önceki hesap eski bedelle. `contracts.amount` en son yazılan bedel, API'de `amount` bugün geçerli bedel | — |
| Tedarikçi kartı bağı | `contracts.vendor_id` saklanır, **FK ve doğrulama yok** (P10 `vendors` main'de değil); `vendor` yanıtta `null` | P10 birleşince FK + puan (`rating_avg`) |
| Ceza kesintisinin faturaya yansıması | Kesinti `contract_penalties`'te; `expected_invoice` = aylık bedel − onaylı kesinti (karnede) | P10 birleşince tedarikçi faturası / ödenecekler beklenen tutarına bağlanır; Mod K'da Kivi'ye iletim (A-01) |
| Onay | `penalty_deduction` ("Ceza kesintisi"), `contract_escalation` ("Sözleşme artışı"). Kural yoksa: kesinti `contracts.manage` (kesinleştiren hariç), artış doğrudan uygulanır | — |
| Dönem kilidi | Kesinti onayı karne döneminin son gününe, artış onayı artış tarihine `ensure_writable` | — |
| KPI kaynakları | Denetim: ayın denetim ortalaması; devriye: okutulan/plandaki nokta; görev: dünden geriye beklenen/tamamlanan; SLA: ayda çözülen talepler (`resolved_at ≤ due_at`), talep modülü kapalıysa elle; ek kaynak `asset_inspection` (sözleşmeye bağlı teknik varlıkların muayene olumlu oranı). Veri yoksa elle | — |
| Toplam kesinti | Aylık bedeli aşamaz (bedel biliniyorsa) — dokümanda yok | Ürün onayı |
| Geç karar | Tarihi geçmiş, karara bağlanmamış artış 30 gün daha "karar bekliyor" görünür; sonra sıradakine geçer | Ürün onayı |
| Çerçeve sözleşme gider taslağı (SAT-06 adım 2) | Yok; Tekrarlanan giderler ayrı | Furkan kararı (sözleşmeye bağlama) |
| Bütçe etkisi (8.10) | Artış önizlemesinde `annual_effect`; bütçe gerçekleşme ekranına yansımıyor | P03b bütçe–gerçekleşme ile birleşince |
| Karne PDF'i / tedarikçiye gönderim | PDF yok; bildirim taslağı metin (`penalty.notice`); gönderim K5 | RAP belge üretimi, K5 |
| Endeks eksik uyarısı | Site yöneticilerine bildirim + platformda `GET /platform/index-values/missing` (platform yöneticisi site üyesi değil, site bildirimini göremez) | K5 (e-posta) |
### Genel kurul paketi (P13, 27.10.2026) — hukuki parametreler (avukat/PM teyidi bekliyor)
Kural uydurulmadı: hepsi `assembly_settings` site ayarı; varsayılan Yazılım Dokümanı §17 ve servis
istekleri 75–77'den.

| Konu | Şu anki davranış (varsayılan) | Bekleyen |
|---|---|---|
| Karar türlerinin oranları | Oy çokluğu (katılanların sayı + pay `>1/2`), tüm maliklerin çoğunluğu (`>1/2`), tüm maliklerin 4/5'i (`≥4/5`, sayı + pay), oy birliği (tüm malikler, kişi). Site türleri ekler/değiştirir | Avukat + yönetim planı: hangi konu hangi tür |
| Çekimser oy | Kabul sayılmaz, tabanda kalır (fiilen ret etkisi) — karar türü başına `abstain_in_base` | Avukat |
| Toplantı nisabı / ikinci toplantı | Sayı **ve** arsa payı yarıdan fazla (KMK m.30); ikinci toplantıda **aranmaz** (`second_call_quorum = null`, parametreyle aranabilir); ikinci toplantı 7 gün sonra (çağrı metni) | Avukat: ikinci toplantıda sayıca çoğunluk aranıyor mu |
| Çağrı süresi | 15 gün; yalnız uyarı (sunucu engellemez) | Avukat |
| Kişi sayımı | Bölümün malik kümesi bir kişi: hisseli bölüm tek kişi, aynı malik(ler)in birden çok bölümü tek kişi (`owner_group`); seçenek `per_unit` | Avukat: A tek başına + A–B hisseli iki bölümde A kaç kişi |
| Kişi başı azami vekâlet | 2 malik (kişi); fiziki vekâlette ad girilir, kâğıt vekâletname salonda kontrol | Avukat: KMK m.31 sınırı |
| Okuma onayı = çağrı ispatı | Evet (`read_ack_proof`); ispat raporu duyurunun teslim/okuma kayıtları | Avukat: tebliğ tutanağı gerekli mi |
| Uzaktan oy, dijital vekâlet (B18) | **Kapalı.** Bayrak dayanak belge olmadan açılmaz; SMS doğrulaması (P16c) gelene kadar 409. Oy olayı tablosunda kanal/cihaz/SMS alanları hazır | Avukat 2.4 + K5/P16c |
| Varsayılan format | Fiziki (uzaktan oy kapalıyken); `remote_voting` açılınca doküman varsayılanı hibrit | B18 |
| Tutanak PDF'i | Tarayıcı yazdır/PDF; imzalı tutanak belge arşivine yüklenir | Sunucu PDF'i için kütüphane kararı |
### Satın alma paketi (P10, 27.10.2026) — uygulanan kararlar ve varsayımlar
| Konu | Şu anki davranış | Bekleyen |
|---|---|---|
| Onay bağlantısı (K21, Furkan: ilk günden) | `quote_exception`, `purchase_request` (tutar = seçilen teklif; bütçe aşımında kaynak `over_budget` — kural bu kaynağa özel tanımlanabilir), `purchase_order` ve **yeni** `invoice_difference` ("Fatura farkı") onay mekanizmasına bağlı. Kural varsa onay talebi açılır, karar Onaylar ekranından ya da talep/fatura ekranından (aynı mekanizmayla) verilir; kural yoksa `expenses.manage` yetkilisi doğrudan karar verir. Talep eden / faturayı giren karar veremez | Ortakların varsayılan kural seti |
| Modül anahtarı | Satın alma finans çekirdeğinin parçası; ayrı `ModuleKey` yok (diğer yeni paketler de eklemedi) | "15 modül" kararıyla `purchasing` anahtarı ve plan hakkı |
| Kabulde stok girişi | Kabul işleminin parçası, aynı işlemde **sistem adına** (`Mal kabulü · SIP-…`, gerekçede kabul eden) — stok yetkisi aranmaz (Burhan'ın sahte servis notu) | — |
| "Ödendi" | Aynı işlemde gider + kasa çıkışı, mevcut `expenses.create(paid=True)` yolundan (tekrarlanan giderin `auto_pay`'iyle aynı). Dönem kilidi (P03a) gider servisine bağlanınca bu akış da kapsanır | Muhasebe fişi aktarım kuyruğu (servis isteği 32) |
| Üçlü eşleşme | Teslim alınmış ve henüz faturalanmamış miktarla karşılaştırılır (kısmi teslimde birden çok fatura); itiraz edilen fatura sayılmaz; siparişte aynı anda tek bekleyen fark | Ceza kesintisi (servis isteği 69) beklenen tutarı düşürmüyor — sözleşme performansı backend'e inince |
| Tedarikçi linki | Belirteç 256 bit, yalnız özeti; varsayılan 7 gün, tek kullanımlık; bilinmeyen 404, kapanmış 410; IP başına sınır. Belirteç yalnız oluşturma yanıtında döner (talep ayrıntısında link `id` ile listelenir). Tedarikçi gönderimden sonra 1 saat içinde bir belge ekleyebilir | E-posta gönderimi (K5) |
| Belgeler | Teklif, kabul fotoğrafı/irsaliye, fatura görüntüsü `stored_files`'a (kayda bir kez); fatura görüntüsü "ödendi"de gidere bağlanır; indirme `…/files/{id}` (`expenses.read`) | Belge arşivine (`documents.subject_*`) bağlama — belge modülü kapalı sitelerde de çalışsın diye `stored_files` seçildi |
| Sipariş PDF'i / e-posta | Ekranda yazdır; `…/purchase-orders/{id}.pdf` ve tedarikçiye e-posta yok (K5) | PDF üretimi |

### Yapı, kişiler ve kayıt paketi (P02, 25.10.2026) — uygulanan varsayımlar
| Konu | Şu anki davranış | Bekleyen |
|---|---|---|
| Davetle kayıtta giriş | Giriş e-posta + parolayla (P5 telefonla giriş SMS sağlayıcısına bağlı): davette e-posta yoksa kabulde istenir; geçici parola bir kez gösterilir | P5 gelince telefon doğrulamasıyla giriş |
| Hane üyesi yetkileri | `visitors/packages/reservations/requests` saklanır; hane üyesi "oturan" ilişkisiyle eklenir (cari yok, borç görmez). Yetkilerin ilgili uçlarda tek tek uygulanması sonraki adım | Sakin uçlarında yetki süzgeci; davet edenin ilişkisi bitince üyeliğin bitmesi |
| Malik onayı / belge (kayıt yöntemleri) | `owner_can_approve_tenant`, `owner_document_required` yalnız saklanır | Ortak kararı (YAP-07) |
| Özel alanların sakin tarafı | `resident_can_view/edit` saklanır; sakin uçları yok | Sakin profil ekranı |
| Açılış bakiyesi aktarımı onayı | Mutabakat (toplam tutmalı) zorunlu; onay kuralına bağlı değil (doküman "varsayılan iki kişi" der) | K21 sırası: finans işlemleri onaya bağlanırken |
| İletişim görünürlüğü (D-22) | Yeni izin `people.contact` (yalnız Yönetici): liste/ayrıntıda maskeli, açma denetimli; YK ve diğerleri null. Muhasebe iletişim görmez | Muhasebenin borç takibi için açma hakkı ürün kararı |

### Yapı ve kişiler test notları (#96, #100 C-06/C-19 — 23.12.2026) — uygulanan varsayımlar
| Konu | Şu anki davranış | Bekleyen |
|---|---|---|
| Aktarımda kayıtlı malik/kiracı farklı | Değiştirilmez, satıra uyarı; devir/çıkış bölüm kartından | Aktarımla malik değişimi istenirse ürün kararı |
| Aktarımla kayıtlı bölüme eklenen ilişkinin başlangıcı | Bölümde cari hareketi varsa bugün, yoksa yılın 1 Ocak'ı | — |
| Hane sayısı (A-BB-01) | Etkin kiracı + oturan + bitmemiş hane üyesi (davetli dahil), tekil kişi; malik sayılmaz | A-BB-05 "dolu bölüm" tanımı kararıyla birlikte malikin sayılması |
| Sona erdirmeyi geri alma (A-KS-02) | Bitiş silinir, hesaplar ilişki eklemedeki kuralla açılır/kapanır; aradaki tahakkuk yeniden dağıtılmaz (`charges_after_end` ile uyarı); bitişin ertesi günü kapanmış dönemdeyse yapılmaz | Aradaki tahakkukların düzeltilmesi elle (iptal + yeniden tahakkuk) |
| Araç sahibi (A-AR-02/03) | Sahip bugün bölümün malik/kiracı/oturanı olmalı; ilişkisi biten kişinin kayıtlı araçları değişmez | İlişki bitince aracın pasife alınması |
| Bekleyen ürün kararları | A-KS-04 (TCKN, eş/çocuk ilişkisi) ve A-BB-05 ("dolu bölüm") yapılmadı | Karar listesi #6, #5 |

### Finans motoru uygulama notları (P03b, 27.10.2026)

- **D-10 kesinleşmiş tahakkukta düzeltme (FIN-05):** satır bazlı; borcun güncel defter hareketi
  ters kaydedilir, düzeltilmiş toplamla yeni borç yazılır (orijinal satır/hareket değişmez,
  `charge_adjustments`). Orijinal dönem kilitliyse ikisi de açık döneme bugünün tarihiyle
  "önceki döneme ait" açıklamasıyla yazılır. "Tahakkuk düzeltme" onay türü. Ödenmiş tutar avansa
  döner ve yeni borca mahsup edilir.
- **D-16 / B17 bütçe ↔ işletme projesi:** ayrı kayıtlar. İşletme projesi (KMK m.37) aidat
  kaynağıdır; yıllık **bütçe** (kategori × ay, `budgets`) gerçekleşmenin izlendiği plandır ve
  işletme projesinden önerilebilir (kalemler kategori × aya `distribute` ile). Doküman "bütçeden
  aidat türetme Faz 2" dediği için bütçe tahakkuk kaynağı değildir. "Bütçe" onay türü hem bütçe
  yürürlüğünü hem işletme projesi kesinleştirmesini kapsar. **Fon** boyutu yok (fon modeli yok).
- **Aidat kuralı muafiyeti:** doküman "kullanım durumu (boş, müteahhit, personel dairesi)"
  diyor; bölümde kullanım durumu alanı olmadığından muafiyet **bölüm bazında** (indirim oranı +
  gerekçe) tutulur. Dayanak belge: `basis_note` zorunlu, `basis_document_id` (belge arşivi)
  isteğe bağlı.
- **Taslak istisnaları (FIN-05 adım 5)** ve "sorumlu atanmalı" işareti yok; istisna kesinleşmeden
  sonra satır düzeltmesiyle yapılır.

### Test notları — tahakkuk, işletme projesi, gider (#98, #99; 23.12.2026) — uygulanan varsayımlar

- **C-10 başlangıç ayı:** docs/04'te ve kodda yıl ortası başlangıç için kural yoktu. Uygulanan:
  yıllık tutar **başlangıç ayından yıl sonuna kalan aylara** `distribute` ile bölünür (12'ye
  değil; 60.000 TL, Temmuz → ayda 10.000, kuruş kaybı yok). Başlangıçtan önceki dönemlerde kalem
  kesilmez; üç aylık kalem başlangıç ayı + sonraki çeyrek başlarında, yıllık kalem başlangıç
  ayında kesilir. **Açık:** başlangıç ayı yalnız projenin mali yılında geçerlidir; yeni proje
  kesinleşmeden sonraki yılın dönemleri kesilirse eski kural (12'ye bölme) uygulanır — o yıl
  için yeni proje hazırlanmalı. Farklı bir kural istenirse (ör. aynı aylık tutarla devam) PM kararı.
- **C-11 geçmişte kalan vade:** yalnız önizlemede ve vade verilmediğinde; hedef tarih K25 vade
  günü kuralıyla bugünden hesaplanır (17.11'de Kasım → 10.12). Vadesiz `POST /charge-runs`,
  otomatik takvim ve elle verilen vade eski davranışla (geriye uyum; geçmiş dönemi bilerek
  vadesi geçmiş yazan senaryolar bozulmasın).
- **B-IP-04 red:** `draft` ve `notified` reddedilebilir; `finalized` reddedilmez (İİK m.68 belgesi
  — revize edilir). Gerekçe türü listesi (sehven, yanlış giriş, sakin itirazı, diğer) test
  notundaki örneklerden; açıklama her türde zorunlu.
- **B-IP-03 revizyon:** bir sürümün tek revizyonu olur (doğrusal zincir); `superseded` revize
  edilmez. Revizyon mali yılı değiştirmez.
- **B-GD-05:** giderde sözleşme seçilince tedarikçi sözleşmenin kartından gelir; karta bağlı
  olmayan (eski, serbest metinli) sözleşmede tedarikçi serbesttir. `contracts.vendor_id` FK'si
  mevcut satırlar için `NOT VALID` kuruldu (eski bağlanamayan değerler silinmedi).
- **Kapsam dışı (karar bekliyor, kararlar 22.12.2026 §2):** B-IP-02 kalem listesi (#9),
  B-GD-04 KDV (#7), A-FN-09 sayaç → aidat (#8).

### Test notları — onay, iade, bölüm tahsilatı (#97, #100; 23.12.2026) — uygulanan varsayımlar

- **C-21 bölüm bazında tek tahsilat — dağıtım sırası ürün kararı bekliyor** (test notları kararlar
  listesi, 22.12.2026, madde 10: "tek ödeme malik ve oturan hesapları arasında hangi sırayla
  dağıtılsın?"). Karar verilene kadar **sistem sıra uydurmaz**: `GET …/units/{id}/payment-preview`
  bölümün açık hesaplarını, bakiyelerini ve açık borçlarını döner (dağıtım önerisi yok);
  `POST …/units/{id}/payments` hesap başına tutarı **istemcinin açıkça verdiği** satırlarla tek
  işlemde (tek `Idempotency-Key`, tek makbuz grubu `payments.receipt_group_id`) hesap başına
  ayrı tahsilat yazar — her biri mevcut tahsilat kuralıyla (FIFO mahsup, cari alacak, kasaya giriş);
  biri kurala takılırsa hiçbiri yazılmaz. Karar gelince (ör. "önce oturan", "en eski vade önce")
  yalnız önizleme bir öneri dağıtımı üretir; kayıt ucu değişmez.
- **A-FN-02/03 onaycısı olmayan talep:** talebi açan, adımın tek rol sahibiyse (ya da `count`
  talebi açan çıkınca karşılanamıyorsa) talep açılmaz, 409 `no_eligible_approver` (`06` §2.22).
  Eskalasyon rolü kendiliğinden kullanılmaz (K20: hedef ve süre kuralda; otomatik seçim yok).
  Sıralı kuralda sonraki adımın rolü arada boşalırsa K33'teki gibi talep beklemede kalır, geri
  çekilebilir.
- **A-FN-04 iade:** hesapta aynı anda tek açık iade talebi (kısmi benzersiz dizin); bekleyen tutar
  doğrudan iadede de kullanılabilir alacaktan düşer.

## PRD ile repo dokümanları arasındaki çelişkiler

**Karar (Furkan, 30.09.2026; 19.10.2026'da yeni dokümanlar için yinelendi):** çelişkide
**repo `docs/` geçerlidir**. PRD
(`Site_Tesis_Yonetim_Platformu_Master_PRD_v1_2.docx`) ile uyum, madde madde ayrı işler olarak
ele alınır; bir madde uyumlanınca ilgili dokümana taşınır ve bu tablodan silinir.

| # | Konu | Repo `docs/` (şu an geçerli) | PRD v1.2 | Etkisi |
|---|---|---|---|---|
| **P1** | Erişimi olmayan site | **404** (`05` §7) | 403 + denetime "kapsam ihlali denemesi" | Yetki katmanı |
| **P2** | Kapalı / planda olmayan modül | **404** (`02` §4) | 402/403 + yükseltme bilgisi, veri salt okunur | Modül kontrolü |
| **P3** | Kiracı (tenant) sınırı | **Site** — `site_id` (`02` §3) | Organizasyon; kapsam Org › Site › Blok › Bölüm | İzolasyon, blok/bölüm kapsamlı roller |
| **P4** | Para saklama | **`NUMERIC(18,2)` + `Decimal`**, tek para birimi TRY (`04` §1) | Kuruş cinsinden tam sayı + para birimi sütunu | Veri modeli |
| **P5** | Giriş | **E-posta + parola**; OTP/2FA sonra (`05` §8) | OTP/parola + MFA MVP'de; platform kullanıcısına MFA zorunlu; hassas işlemde yeniden doğrulama | Kimlik |
| **P6** | Aydınlatma metni | **PM kararı (25.10.2026): ilk girişte ve metin değişince onay. Uygulandı (27.10.2026, göç 0038):** site başına sürümlü metin (`privacy_notices`), kullanıcı × sürüm onayı (`privacy_consents`); `/me` → `consent_required`; onaysız oturumda yalnız `/me`, `/auth/*`, `/me/consents` ve herkese açık metin çalışır (403 `consent_required`, `api/deps.consent_given`). Kayıt başvurusu (onayda; başvuru anındaki sürüm) ve davet kabulü (o anki sürüm) onayı aynı kayda bağlanır. Açık rıza ayrı (`explicit_consents`), isteğe bağlı | İlk girişte ve metin değişince onay | KVKK ekranları |
| **P5** | Giriş | **PM kararı (25.10.2026): "SMS koduyla giriş ve iki adımlı doğrulama pilottan önce." Uygulandı (27.10.2026, göç 0043):** sakin/saha telefon + SMS kodu (6 hane, 3 dk, 60 sn / günde 10 / 5 hatada 15 dk kilit); yönetici rollerinde (yönetici, YK, denetçi, muhasebe, şirket rolleri, platform yöneticisi) TOTP 2FA + 10 yedek kod zorunlu — **geçiş süresi**: kurmamış yönetici ilk girişinden itibaren `MFA_GRACE_DAYS` (varsayılan 14) gün uyarıyla girer, sonra yalnız kurulum açılır (0 → dokümandaki gibi anında). Step-up yardımcısı (`api/deps.require_step_up`, son 5 dk; telefon değişince 24 saat finansal) yazıldı, uçlara bağlanması sonraki işler. Parola sıfırlama (e-posta/SMS kodu), telefon değişikliği, 72 saatlik davet bağlantısı (geçici parola yerine; kullanıcı ekleme). Kalan: platform müşteri açılışı hâlâ geçici parola; platform yöneticisine IP kısıtı; "bu cihazı hatırla" yok; yönetici parola alt sınırı 8 (doküman 10) | — | Kimlik |
| **P6** | Aydınlatma metni | **Bağlantı yeterli, onay kutusu yok** (`09` §5) | İlk girişte ve metin değişince onay | KVKK ekranları |
| **P7** | Barındırma | **Türkiye'de** (`09` §5) | Açık karar: yurt içi seçenek + yurt dışı aktarım değerlendirmesi | Altyapı |
| **P8** | Denetim kaydı | `09` §6 şeması — **19.10.2026'da büyük kısmı uyumlandı**: aktör tipi, istek kimliği (korelasyon), tarayıcı, gerekçe, Excel dışa aktarma, giriş/çıkış (`auth_events`), yapı/kişi/ilişki değişiklikleri, kişisel veri maskeleme | Kalan: kanal (web/mobil/API — mobil gelince), outbox | `audit_log` |
| **P9** | Dosya indirme | Her zaman yetki kontrollü uç nokta (`09` §3) | İmzalı, süreli bağlantı | Dosya deposu |

### Ürün ve Yazılım Dokümanı (18.10.2026) ile çelişkiler

PRD v1.2'nin yerine gelen iki doküman (`Site_Tesis_Yonetim_Platformu_Urun_Dokumani_191026`,
`…_Yazilim_Dokumani_191026`). **Karar (Furkan, 19.10.2026): mevcut API sözleşmesi kalır**;
çelişkiler burada tutulur, ürün sahibi isterse ileride tek seferlik bir `v2` sürümüyle geçilir
(tek tek uygulanırsa frontend kırılır). Yukarıdaki P1–P9 yeni dokümanda da aynen geçerli; ek
olarak:

| # | Konu | Repo (şu an geçerli) | Yazılım Dokümanı | Etkisi |
|---|---|---|---|---|
| **P10** | Para gösterimi (P4'ün API yüzü) | JSON'da metin `"1234.56"` (`06` §1.2) | `{ "amountMinor": 125050, "currency": "TRY" }` (§4.2). Repo da kayan nokta kullanmaz; amaç karşılanıyor | Tüm finans uçları, frontend |
| **P11** | Alan adları | `snake_case` | `camelCase` (§4.2) | Tüm uçlar, üretilen tipler |
| **P12** | Sayfalama ve süzgeç | `page`, `page_size`, `total`; düz parametreler | İmleç: `limit`, `cursor`, `items`, `nextCursor`; `filter[x]=`, `sort=-alan` (§4.2) | Tüm listeler |
| **P13** | Hata gövdesi | `{code (küçük harf), message, fields: {alan: mesaj}, request_id}` | `{code (BÜYÜK_HARF), message, correlationId, fields: [{field, code, message}]}` (§4.3). `request_id` 19.10.2026'da eklendi (geriye uyumlu) | Hata gösterimi |
| **P14** | Yol ve tesis belirleme | `/api/v1/sites/{slug}/…`; frontend yol bazlı (`/s/:slug`) | `/api/v1/facilities/{id}/…`; web'de alt alan adı tesisi belirler (PLT-01/02) | Yönlendirme, alan adı |
| **P15** | Dil | Kullanıcıya dönen her metin Türkçe (`AGENTS.md` kural 10) | `Accept-Language` ile TR + EN hata mesajları, 7 dil altyapısı, RTL (PLT-08) | Tüm mesajlar, frontend |
| **P16** | Eşzamanlı düzenleme | Sürüm alanı yok | `If-Match: <version>` + 409 `VERSION_CONFLICT` (§4.2) | Güncelleme uçları |
| **P17** | Idempotency-Key | İsteğe bağlı; para uçlarında | Para, durum ve dış sistem etkili her POST'ta zorunlu (§4.2) | Yazma uçları |
| **P18** | Rol modeli | **PM kararı (25.10.2026): ilk sürümde. Uygulandı (P16a, 26.10.2026):** rol ataması kişi × rol × kapsam (tesis / blok; kapı GUV-08 ile) × (başlangıç–bitiş) (`site_role_assignments`); izinler birleşir; siteye özel rol = şablon kopyası + izin seti (`site_roles`); atayan kendi izninden fazlasını atayamaz/tanımlayamaz/kaldıramaz (403). Açık üyelik türetilmişi ezmeye devam eder (D-38 açık). Kritik rol atamasında onay (K21 4. adım) P16b'de | Aynı kapsamda birden çok rol, izinler birleşir; özel roller; blok/kapı kapsamı; süreli atama (PLT-09) | Yetki |
| **P19** | Parola ve oturum | En az 8 karakter; tek oturum süresi 8 sa kayan (`05` §8) | En az 10 + sızıntı listesi; web yönetici 12 sa, sakin 30 gün, mobil 90 gün (§4.7) | Kimlik |
| **P20** | Dosya | 10 MB; pdf/jpg/png/webp (`09` §3) | 20 MB (Excel 50 MB); heic/xlsx/csv/docx; karantina + virüs taraması; EXIF silme (S-07) | Dosya deposu |

Yazılım Dokümanı'nın kendi içindeki tutarsızlıklar (ürün sahibine iletilecek): kapsam dışı tesis
§4.1'de 403, §4.3'te 404; eski API sürüm desteği §4.2'de 6 ay, §3.5'te 12 ay; webhook yeniden
deneme S-08'de 5 deneme, PLT-11'de 24 saat; §4.2 "Hata modeli: Bkz. 2.3" (doğrusu §4.3);
açılış bakiyesi onayı Ürün §7.1'de "YK", YAP-06'da "iki kişi"; kayıt rolleri 7.2 ile YAP-07'de
farklı.

## Referans uygulamadaki bilinen hatalar (düzeltilmiş kural dokümanlarda)

Bunlar karar değil, **hata**. Yeni backend'de doğru kural uygulanır; referansı kopyalama.

| Konu | Hata | Doğru kural |
|---|---|---|
| Sıradaki tahakkuk dönemi | Ters kayıt koşuları da hesaba giriyor; eylülü 30 Eylül'de ters kaydedince sistem 30 Ekim öneriyor | `04` §7.2 |
| Gecikme tazminatı | Hesap fonksiyonu var, **hiçbir yerde çağrılmıyor** (P03b'de düzeltildi) | `04` §6 |
| Ölçek | İç içe tarama ve sayfalamasız liste (kısmen düzeltildi) | `08` |


## İletişim, acil durum, anket ve şeffaflık (P12 — 27.10.2026)

- **K31 (uygulandı, 27.10.2026):** Anket gizliliği anket bazında: `is_anonymous` (varsayılan açık) ve `one_per_unit` (varsayılan açık). İsimli ankette yanıt veren kişi tutulur (kişisel veri); isimli döküm (`GET …/polls/{id}/responses`) yalnız `polls.manage`, açılışı denetime yazılır. Anonim + kişi başına ankette pusula kişiye bağlanmaz; tekrar oy `poll_participants` (yalnız katılım) ile engellenir. Her ankette "resmî oylama değildir" uyarısı (`notice`). Çoklu soru ve soru tipleri (ILT-03) eklendi; eski tek soruluk biçim geriye uyumlu.
- **K32 (uygulandı, 27.10.2026):** Sakinin tüm giderleri ve fatura görüntüsünü gördüğü `/resident/expenses` ve `/resident/files/{id}` kaldırıldı. Yerine kişi/bölüm içermeyen aylık şeffaflık raporu (RAP-02): hazırlama (`transparency.manage` — yönetici, muhasebe), "Şeffaflık raporu" onay türü (`transparency_report`); kural yoksa yönetici (`transparency.publish`) doğrudan yayınlar. "YK'nın belirlediği kapsam" şimdilik rapor başına seçilir (kategori dökümü, tahsilat oranı, kasa bakiyesi).
- **K8 — acil durum yoklaması (27.10.2026):** Saklama süresi site ayarı, doküman varsayılanı 30 gün (`emergency_settings.retention_days`). Doküman süreyi "[AÇIK — avukat teyidine bağlı]" diye işaretlediği için otomatik silme (`auto_purge`) **kapalı başlar**; gece işi `run-emergency-purge` yalnız açık sitelerde siler (özet kalır). Hukuk teyidi gelince varsayılan açılabilir.
- **K5 ile bağlı (P16c):** Okuma onayı SMS yedeği ve acil durum push/SMS'i dış kanal gerektirir. SMS yedeği `services/outbound.send_sms` arayüzünden geçer (P16c `register_sms_sender` ile bağlanacak; şimdilik gönderilmez, kişi sayısı kayda geçer). Acil durum `notify(..., category=urgent)` ile yazılır; P16c teslim katmanı aynı çağrıdan push + SMS üretecek. Sessiz saatler P16c'nin `communication-settings` ayarından okunacak (şimdilik doküman varsayılanı 22:00–08:00, `services/announcements.quiet_hours`).
- **Açık:** okuma raporunun zaman damgalı PDF'i ve belge arşivine kaydı (S-04) yapılmadı — ekran yazdır/PDF veriyor; ticari ileti / İYS süzgeci; duyuru onay kuralı; hane üyesi onayı (hane üyeleri teslim almadığı için listede yok); QR/NFC ve çevrimdışı yoklama (mobil); acil bilgi kartında dil varyantı.

## Site yaşam döngüsü ve kasa/banka düzenleme (backend #94, #95 — 23.12.2026)

Kaynak: test notları (A 18.11, C 17.11; kararlar 22.12.2026). Uygulanan muhafazakâr varsayımlar:

- **Pasife alma koşulları — karar #4 (A-ST-04) bekleniyor; varsayılan engelleyici.** Platform
  yöneticisi ön kontrolü (`GET /platform/sites/{id}/deactivation-check`) görür: açık borçlu ve
  alacaklı (avanslı) cari hesap, bakiyesi sıfır olmayan kasa/banka hesabı, ödenmemiş gider,
  kesinleşmemiş tahakkuk taslağı, bekleyen onay, açık talep, bekleyen kayıt başvurusu — **yalnız
  sayılar** (`05` §5). Bunlardan biri bile varsa pasife alma 409 `deactivation_blocked`; "üst
  yönetici onayı", "kapanış mutabakatı" gibi akışlar kurulmadı (karar bekliyor). Pasif sitede
  **veri silinmez**: okuma açık, yazma 403 `site_inactive`, finans gece işleri (otomatik
  tahakkuk, gecikme tazminatı, tekrarlayan gider) çalışmaz, davet ve herkese açık kayıt
  bağlantısı kapanır; KVKK saklama/anonimleştirme işleri **çalışmaya devam eder** (yasal yükümlülük).
  Site `POST …/activate` ile geri aktife alınır. Karar gelince engelleyici/uyarı ayrımı
  `domain/site_lifecycle.DEACTIVATION_CHECKS` üzerinden değiştirilir.
- **Site silme (A-ST-01 / C-23) — yumuşak silme.** `04` §8 (finansal kayıt silinmez) ve `09` §5
  (finansal kayıtlar yasal süre saklanır) kurulumdaki sitede bile tahakkuk/tahsilat olabildiği
  için (Lale Evleri testinde 315 ₺ tahsilat vardı) fiziksel silmeyle çelişir. Bu yüzden silme
  yalnız **hiç canlıya alınmamış** sitede, platform yöneticisince, adres eki yeniden yazılarak
  yapılır ve satırları silmez: `sites.deleted_at` dolar, site her listeden/erişimden düşer, ad ve
  adres eki yeniden kullanılabilsin diye `slug`/`name_key` değişir (asılları denetim kaydında).
  Kalıcı temizlik (saklama süresi dolunca) K8 saklama politikasına bağlı — açık.
- **Kasa hesabı IBAN kuralı:** `04` §10.1'deki "TR + 16–34 karakter" kuralı site açılışındaki
  TR + 26 karakter + mod-97 kuralıyla birleştirildi (C-01). Eski kayıtlar yeniden doğrulanmaz.
- **Kasa hesabını kapatma** bakiye sıfırken yapılır (kapalı hesap toplama girmez, para ekrandan
  kaybolmasın). Dokümanda kural yoktu; muhafazakâr varsayım.
- **Sakin ödeme bilgisi** sitenin banka hesabından beslenir (`04` §10.1a): ayrı "ödeme hesabı"
  seçimi yok — birden çok IBAN'lı banka hesabında site IBAN'ı ilk bağlandığı hesabı izler. Ayrı
  seçim gerekirse ürün kararı.
- **Kurulumda geçmiş tarihli arsa payı (C-09):** kurulumdaki sitede ölçü/arsa payı yürürlüğü
  geçmişe girilebilir; tek sınır kapanmış (kapanıştaki/kilitli) son dönem. Geçmiş tahakkuklar
  değişmez (kayıtlı tutarlar). Canlı sitede mevcut kural sürer.
- **Açılışta yönetici ataması (C-16):** Kullanıcılar ekranındaki akışın aynısı (yeni e-posta →
  davet, kayıtlı → rol); platform yöneticisi siteye üye olmaz. Açılışta Excel aktarımını kimin
  yapacağı karar #3 (A-ST-03) bekliyor — bu pakette yapılmadı.

## Sakin geçmişi ve platform ekibi/müşteri yönetimi (backend #101, #102 — 23.12.2026)

Uygulanan muhafazakâr varsayımlar (ürün teyidi bekliyor):

- **Platform rolleri (B-MF-02):** sabit liste — Yönetici (`admin`), Destek (`support`), Yazılım
  geliştirici (`developer`), Muhasebe (`accounting`), Satış (`sales`); izinleri `05` §5a. Rol
  tanımı kodda (`domain/platform_team.py`); platformda özel rol yok. `platform_role` boşsa yönetici
  sayılır (eski kayıtlar ve testler); göç mevcut üyeleri `admin` yapar.
- **Destek bileti türü (A-DS-01):** `software` (yazılım geliştirme: hata/yeni özellik), `process`
  (süreç desteği: kullanım, iş akışı), `other`. Varsayılan `process` — eski biletler ve türü
  göndermeyen istemciler süreç desteği sayılır.
- **Atama (B-MF-03):** destek personeli sitelere atanır; yalnız atandığı sitelerin ve kendisine
  atanmış biletleri görür. Yeni bilet o siteye atanmış, bilet türüne bakan etkin ilk (en eski
  atanan) personele kendiliğinden düşer; kimse yoksa atanmamış kalır ve **ilk yanıtlayan
  üstlenir**. Yönetici elle atar/değiştirir. Geliştirici bütün sitelerde yalnız `software`
  biletlerini görür.
- **Sözleşme tarihleri (B-PY-06):** site başına tutulur (müşteri tek sözleşmeyle birden çok site
  açabildiği için en ince düzey); müşteri ayrıntısında siteler listelenir. "Bitişe yaklaşan"
  eşiği istek parametresi, varsayılan 30 gün (en çok 365). Süre bitince kullanım **durmaz**
  (plan tavanı kuralıyla aynı: uyarı).
- **Görüşme kaydı (B-PY-03):** müşteri (yönetim şirketi) başına; bağımsız site (şirketsiz) için
  görüşme yok. Kayıt düzenlenmez/silinmez; takvim müşterinin **en son** görüşmesindeki sonraki
  görüşme tarihini gösterir.
- **Destek seviyesi (A-PY-04):** plan tanımında `support_tier` zaten vardı (göç 0039); plan
  çıktısına `support_tier` + `support_tier_label` eklendi. Seed: Başlangıç mesai içi, Standart ve
  Pro kritik konularda 7/24, Yönetim Şirketi tam 7/24 (Ürün Dokümanı 3.2).
- **Site düzenleme (`PATCH /platform/sites/{id}`)** şimdilik yalnız `platform.admin`: site yaşam
  döngüsü ayrı pakette; o paket birleşince `platform.customers.manage`'e açılabilir.
- **Sakin geçişleri (A-SK-01):** yalnız bölüme bağlanabilen kayıtlar (kayıtlı araç / misafir
  plakası eşleşmesi) görünür; bilinmeyen plaka hiçbir sakine gösterilmez. Görevli adı ve serbest
  metin ayrıntı sakine dönmez (başka kişinin bilgisi sızmasın).
- **Kapsam dışı — ürün kararı #11 bekliyor:** B-PY-04 (paket/fiyat/indirim/ek paket), B-PY-05
  (ücretsiz paket/demo süresi), B-MF-01 (platform şirketinin gelir-gider kaydı). Fiyat ve
  faturalama modeli belirlenmeden veri modeli kurulmadı.
