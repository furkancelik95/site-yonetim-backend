# 05 — Kimlik ve yetki

## 1. İlke: rol değil, izin

Kod **izne** bakar, rol adına bakmaz:

```python
# YANLIŞ
if membership.role == "Yönetici": ...
# DOĞRU
if access.can("finance.charge.post"): ...
```

Rol, izinlerin bir kümesidir. Yeni bir rol eklemek kod değişikliği gerektirmemeli, yalnız izin
kümesi tanımlanmalı.

## 2. İzinler

| İzin | Açıklama |
|---|---|
| `finance.read` | Finans görüntüleme (pano, borçlular, cari ekstre, işletme projesi) |
| `finance.charge.post` | Tahakkuk kesme ve ters kaydetme |
| `finance.payment.record` | Tahsilat kaydetme |
| `finance.budget.manage` | İşletme projesi yönetimi |
| `finance.cash.read` | Kasa/banka görüntüleme |
| `finance.cash.manage` | Kasa/banka yönetimi (hesap aç, hareket, aktarım) |
| `finance.reports.read` | Rapor görüntüleme ve Excel |
| `units.read` / `units.manage` | Daire görüntüleme / yönetimi (Excel içe aktarma dahil) |
| `people.read` / `people.manage` | Kişi görüntüleme / yönetimi |
| `people.contact` | İletişim bilgisi (telefon, e-posta): **maskeli** görür, "göster" ile açar — açma denetim kaydına `contact_view` yazar (YAP-03 S1–S2). Yalnız Yönetici; YK ve diğer roller iletişim alanını hiç almaz (null) |
| `requests.read` / `requests.create` / `requests.assign` | Talep görüntüleme / oluşturma / atama ve durum değiştirme (iç not, ana olay, teklif, tadilat kararı dahil) |
| `requests.assigned` | **Yalnız kendine atanan ve kendi açtığı talepler** (Ürün Dokümanı 5.2 Teknik: "Kısıtlı: atananlar"): listede ve ayrıntıda yalnız bunlar (başkası 404); bunlarda durum, yorum, iç not, ücretli hizmet teklifi ve teklif tamamlama; hazır yanıt ve hizmet tarifesi okuma; denetim listesi (şablon listesi, denetim kaydı ve geçmişi, fotoğrafı). **Atama, departman değiştirme, birleştirme önerisi, ana olay, tadilat kararı, rezervasyon yok** — bunlar `requests.assign`. Kapsam atanan kullanıcının kimliğine (`requests.assignee_user_id`) bakar; serbest metinle atanmış eski talepler kimsenin kapsamına girmez. `requests.read` de varsa kapsam uygulanmaz |
| Rezervasyon (servis istekleri 59–61; yeni izin yok) | Günlük liste, saat durumu, giriş (kod / "geldi"): `requests.assign` ya da `security.visitors`; sakin adına rezervasyon, onay, ret, iptal, kullanım raporu: `requests.assign`; alan kuralları ve K11 ayarı: `modules.manage`; sakin uçları kendi bölümü — hane üyesi yalnız "Rezervasyon" yetkisiyle |
| `requests.settings` | Talep ayarları: kategori, SLA ve çalışma takvimi, hazır yanıt, hizmet tarifesi, tadilat kuralları (servis istekleri 47–52) |
| `announcements.read` / `announcements.publish` | Duyuru görüntüleme / yayınlama |
| `expenses.read` / `expenses.manage` | Gider görüntüleme / kaydetme, ödeme, geri alma |
| `security.visitors` | Ziyaretçi kaydı |
| `security.packages` | Kargo kaydı |
| `modules.manage` | Modül aç/kapa |
| `members.manage` | Kullanıcı yönetimi |
| `portfolio.read` | Portföy görüntüleme |
| `audit.read` | Denetim kaydı görüntüleme |
| `security.incidents` | Güvenlik olay kaydı ve kayıp eşya (okuma + yazma) |
| `meetings.read` / `meetings.manage` | Toplantı ve genel kurul görüntüleme / planlama, karar, iptal |
| `polls.manage` | Anket açma ve kapatma (okuma: `announcements.read`) |
| `contracts.manage` | Hizmet sözleşmesi ekleme, düzenleme, arşivleme; performans kuralları (KPI, ceza, artış), karne değerleri ve kesinleştirme, artış kararı; onay kuralı yoksa ceza kesintisi kararı — karneyi kesinleştiren hariç (okuma: `expenses.read`). Endeks değerleri yalnız platform yöneticisi |
| `inventory.read` / `inventory.manage` | Demirbaş ve stok görüntüleme / yönetimi (stok giriş-çıkışı ve sayım dahil); **teknik varlık**, yasal muayene ve periyodik bakım (K28 — ayrı liste, aynı izin) |
| `staff.manage` | Site personeli kaydı; vardiya planı, izin, puantaj, aktarım ve giriş-çıkış ayarı (okuma: `people.read` — personel listesi ve vardiya planı; izin listesi ve puantaj yalnız `staff.manage`, raporlu izin sağlık verisi olabilir). Puantaj aktarımını `finance.read` de okur. Kartı bağlı personel (K29) kendi vardiyasını, izin talebini ve giriş-çıkışını `/me/*` ile kullanır — izin gerekmez |
| `approvals.rules.read` | Onay kurallarını görür (Yazılım Dokümanı ONY-01) |
| `documents.read` | Belge arşivi: gizli dışındaki belgeleri görür ve indirir (RAP-03) |
| `documents.manage` | Belge yükler, yeni sürüm ekler |
| `documents.confidential` | Gizli belgeleri görür ve açar; her açılış kayda geçer, açılış kaydını görür |
| `privacy.manage` | KVKK: ilgili kişi başvurularını yanıtlar, kişisel veri paketini indirir, aydınlatma metni sürümü yayınlar, saklama politikası ve VERBİS envanteri (RAP-04, servis isteği 80) — yalnız Yönetici |
| `approvals.rules.manage` | Onay kurallarını yönetir; sitedeki tüm onay taleplerini görür (gözetim). Onay **kararı** izin istemez: talebe onaycı olarak atanmış (ya da onaycının etkin vekili) olmak yeter |

Son yedi izin servis istekleri 09–18 için eklendi (karar: Furkan, 05.10.2026).
Belge izinleri (`documents.*`) belge arşivi için eklendi (servis isteği 78, 25.10.2026): yükleme
yalnız Yönetici; gizli belge Yönetici ve Denetçi; okuma Yönetici, YK üyesi, Denetçi, Muhasebe.
Sakin belgeyi izinle değil kendi ucuyla görür (sakinlere açık + bölümüne özel).
`privacy.manage` KVKK için eklendi (servis isteği 80, 27.10.2026; SR 80'deki "ayrı
`privacy.manage`" önerisi). Rapor kataloğu yeni izin istemez: her rapor kendi verisinin iznine
bağlıdır (`domain/report_catalog.py`). Denetim paketi: hazırlama `finance.charge.post`, rapor
ekleme `audit.read`, liste ikisinden biri.

**Aydınlatma onayı kapısı (PM kararı P6, 27.10.2026):** kullanıcının erişebildiği bir sitede
yayınlanmış **son** aydınlatma metni sürümü onaylanmamışsa, parola kapısından sonra ikinci kapı
çalışır: yalnız `GET /me`, `/auth/*`, `GET/POST /me/consents` ve herkese açık
`/public/privacy-notice/{slug}` yanıt verir; diğer her uç **403 `consent_required`**
(`api/deps.consent_given`, `tests/architecture/test_routes.py`). Yeni sürüm yayınlanınca herkes
yeniden onaylar (yayınlayan yönetici yayınla birlikte onaylamış sayılır). Sitede yayınlanmış
metin yoksa onay istenmez.

Satın alma (servis istekleri 62–67, 27.10.2026) yeni izin eklemez: okuma `expenses.read`; kart,
ayar, sipariş, fatura ve "ödendi" `expenses.manage`; talep açma/teklif/link/seçim `expenses.read`
+ (`requests.assign` ya da `expenses.manage`); kabul `expenses.read` + (`requests.assign`,
`inventory.manage` ya da `expenses.manage`) — kabuldeki stok girişi **sistem adına** yazılır,
kabul edenin stok yetkisi aranmaz. Onay kararı: sitede onay kuralı varsa onay mekanizmasının
atadığı onaycı (izin gerekmez), yoksa `expenses.manage`; talep eden kendi talebini, faturayı
giren farkını onaylayamaz. Tedarikçi teklif linki oturumsuz (`/public/quote-links/{token}`).

## 3. Site rolleri (şablon)

| Rol | İzinler |
|---|---|
| **Yönetici** | `finance.read`, `finance.charge.post`, `finance.payment.record`, `finance.budget.manage`, `finance.cash.read`, `finance.cash.manage`, `finance.reports.read`, `units.read`, `units.manage`, `people.read`, `people.manage`, `requests.read`, `requests.create`, `requests.assign`, `announcements.read`, `announcements.publish`, `expenses.read`, `expenses.manage`, `security.visitors`, `security.packages`, `modules.manage`, `members.manage`, `audit.read`, `security.incidents`, `meetings.read`, `meetings.manage`, `polls.manage`, `contracts.manage`, `inventory.read`, `inventory.manage`, `staff.manage`, `approvals.rules.read`, `approvals.rules.manage`, `documents.read`, `documents.manage`, `documents.confidential`, `people.contact`, `requests.settings`, `requests.assigned`, `privacy.manage` |
| **Yönetim Kurulu Üyesi** — her şeyi görür, hiçbirini değiştirmez | `finance.read`, `units.read`, `people.read`, `requests.read`, `announcements.read`, `expenses.read`, `finance.cash.read`, `finance.reports.read`, `meetings.read`, `inventory.read`, `approvals.rules.read`, `documents.read` |
| **Denetçi** (KMK m.41) — salt okunur finans, **kişisel veri görmez** | `finance.read`, `expenses.read`, `audit.read`, `finance.cash.read`, `finance.reports.read`, `meetings.read`, `documents.read`, `documents.confidential` |
| **Muhasebe** | `finance.read`, `finance.charge.post`, `finance.payment.record`, `finance.budget.manage`, `expenses.read`, `expenses.manage`, `finance.cash.read`, `finance.cash.manage`, `finance.reports.read`, `units.read`, `people.read`, `contracts.manage`, `inventory.read`, `documents.read` |
| **Güvenlik** — yalnızca kapıdaki işi. Borç, kişi listesi, muhasebe **yok** | `security.visitors`, `security.packages`, `security.incidents`, `requests.create`, `announcements.read` |
| **Teknik Personel** — Ürün Dokümanı 5.1–5.2: atanan iş emirleri, stok çıkışı, denetim formları; rezervasyon yok | `requests.assigned`, `requests.create`, `announcements.read`, `inventory.read`, `inventory.manage` (stok çıkışı) |
| **İK Sorumlusu** (P18 ile eklendi; Ürün Dokümanı 5.1) | `staff.manage`, `people.read`, `announcements.read`, `requests.create` |
| **Görevli** (kapıcı; P18 ile eklendi) | `security.packages`, `requests.create`, `announcements.read` |
| **Sakin** | `announcements.read`, `requests.create` + kendi dairesine ait okuma (§6) |

Yönetici şablonu `requests.assigned`'ı da taşır (kendinde olmayan izni içeren özel rolü
tanımlayamayacağı için); `requests.read` olduğundan kapsam ona uygulanmaz.

**Teknik personel değişikliği (11.11.2026, test raporu #8):** önceki şablon `requests.read` +
`requests.assign` veriyordu — teknik personel sitedeki bütün talepleri görüp atayabiliyordu;
PM dokümanı (5.2) "Kısıtlı: atananlar" der, doküman kazanır. Şablon izinleri koddan okunduğu için
(`site_roles.is_system` satırı izin saklamaz) değişiklik bütün sitelerde hemen geçerlidir; veri
göçü gerekmez. Teknik şablondan **kopyalanmış siteye özel roller** sitenin kendi kararıdır,
değiştirilmez. Bu değişiklikle teknik personel rezervasyon, tadilat izni kararı, anahtar teslimi,
rutin görev listesi (`/tasks`; kendi görevleri `/me/tasks` sürer), departman listesi ve pano talep
kartını da kaybeder (hepsi `requests.read`/`requests.assign` ile korunuyordu; matriste Teknik için
"—").

**Denetçinin kişisel veri görmemesi** `people.read` yokluğuyla uygulanır: listelerde ve "Bugün"de
adlar `null`; **denetim kaydı** yanıtında (`GET …/audit`) kişi aktörün adı, IP ve tarayıcı bilgisi
ile ayrıntıdaki ad/plaka alanları `***` (test raporu #14, 11.11.2026). Sistem aktörünün adı (gece
işi) açıktır; kayıt kendisi değişmez.

Hazır şablonların izinleri kodda **tek yerdedir**: `domain/access.py` `ROLE_PERMISSIONS`
(`TEMPLATE_PERMISSIONS`). Yeni izin eklenince ilgili şablona oradan eklenir. API'de şablon anahtarı
(`role_key`): `manager` · `board` · `auditor` · `accounting` · `hr` · `security` · `technical` ·
`attendant` · `resident`.

### 3.1 Siteye özel roller (P18, PLT-09)

- Hazır şablonlar salt okunurdur. **Kopyala ve özelleştir**: şablonun (ya da başka özel rolün)
  kopyası; ad, açıklama, izin seti ve düzey sitenindir (`site_roles`). Ad sitede benzersizdir ve
  **değişmez** (onay kurallarında rolü tanıtır). Özel rol silinmez, arşivlenir; etkin ataması
  varken arşivlenemez.
- İzin ağacı `GET /permissions`: grup → izin, açıklama, hassasiyet (`normal` · `sensitive` ·
  `critical`). Kritik: `members.manage`, `approvals.rules.manage`, `finance.charge.post`,
  `modules.manage` — atanması P16b'de onaydan geçecek (K21 4. adım; yürütücü
  `services/roles.assign_role(check_actor=False)` ile atar).
- **Kendi izninden fazlası yok:** atayan, kendinde (tesis genelinde) olmayan bir izni içeren rolü
  atayamaz, kaldıramaz, tanımlayamaz, özel rolün izin setine ekleyemez → 403
  `exceeds_own_permissions`. Kişi kendi rolünü değiştiremez (409 `self_change`).

### 3.2 Rol sırası (K20)

Her rolün **düzeyi** vardır (1 en üst). Varsayılan: Yönetici 1 > YK Üyesi 2 > Muhasebe = Denetçi =
İK Sorumlusu 3 > Teknik = Güvenlik = Görevli 4 (Sakin 9). Sıra **veridir**: site, şablonun ve özel
rolün düzeyini değiştirir (PM notu). Kullanıldığı yer:
- **Yetki devri** (ONY-03): devralan, devredilen rolle aynı ya da daha üst düzeyde bir role sahip
  olmalı; karar anında yeniden denetlenir.
- **Eskalasyon önerisi**: adımlardaki en üst rolün hemen üst düzeyinden bir rol önerilir; hedef
  kuralda yine açıkça seçilir (otomatik seçim yok).

## 4. Üyelik: iki kaynak

Bir kullanıcının bir sitedeki erişimi iki yoldan gelir:

1. **Açık site üyeliği** — `site_memberships(site_id, user_id, person_id?, is_active)` + **rol
   atamaları** `site_role_assignments(user_id, role_key, scope_kind, block_id?, starts_at?, ends_at?)`
   (P18). Bir kişinin birden çok rolü olabilir; **izinler birleşir**. Yalnız o anda etkin atamalar
   sayılır (başlangıç ≤ şimdi < bitiş): süresi dolan atama bir sonraki istekte yetki vermez;
   etkin ataması kalmamış açık üyelik erişim vermez.
2. **Yönetim şirketi üyeliğinden türetilmiş** — `organization_memberships(organization_id, user_id, role)`:
   kullanıcı, şirketin **bütün sitelerine** aşağıdaki eşlemeyle erişir.

| Şirket rolü | Sitedeki karşılığı |
|---|---|
| `Sahip` | Yönetici |
| `Yönetici` | Yönetici |
| `Muhasebe` | Muhasebe |
| `İzleyici` | Yönetim Kurulu Üyesi |

**Açık üyelik türetilmişi ezer.** Şirketin muhasebecisini tek bir sitede daraltmak için o siteye
açık bir üyelik (ör. Denetçi) eklenir; o sitede türetilmiş rol yerine açık rol geçerlidir.

Pasif üyelik (`is_active = false`) ve pasif kullanıcı hiç erişim vermez.

**Çözümlenmiş erişim** (her istekte bir kez hesaplanır, isteğe bağlanır):
```
UserAccess
  user_id, full_name, kind (staff|resident), is_platform_admin
  sites: [ SiteAccess(site_id, name, slug, roles[] (ana rol önce), role = ana rol adı,
                      permissions[] (tesis geneli, birleşim), scoped{izin → blok kümesi},
                      person_id?, is_derived, organization_id?, organization_role?) ]
  can_see_portfolio = len(sites) > 1
```

### 4.1 Kapsam: tesis, blok, kapı

Rol ataması tesis geneline ya da bir **bloğa** yapılır (kapı kapsamı GUV-08 kapı tanımlarıyla
bağlanacak; şimdilik 422). Blok kapsamlı atama **yalnız kapsamı uygulayan uçlarda** izin verir
(`SCOPABLE_PERMISSIONS`: `security.visitors`, `security.packages`): kargo/ziyaretçi listesi,
kaydı, teslim/giriş/çıkış ve güvenlik daire araması o blokların bölümleriyle sınırlanır; dışındaki
bölüm 403 "Bu bölüm yetkili olduğunuz blokların dışında.". Diğer izinler blok kapsamında hiç
verilmez — kapsamı bilmeyen bir uç blok iznini tesis geneli sanmasın (`SiteAccess.can` yalnız tesis
genelini sayar, kapsamlı uçlar `blocks_for` kullanır). `/me` `permissions` ekranı açabilmek için
birleşimi, `scoped_permissions` sınırı taşır.

## 5. Platform yöneticisi

`users.is_platform_admin = true`. Ürünü işleten taraf (Burhan ve ortakları).

- `/api/v1/platform/...` uç noktalarına yalnız o erişir. Başkası **404** alır (panelin varlığı sızmasın).
- **Site üyeliği yoktur.** Hiçbir müşterinin borcunu, sakin bilgisini, yazışmasını görmez; yalnız
  kullanım ölçüsünü görür (site sayısı, bölüm sayısı, plan, tavan).
- Müşteri paneline destek amaçlı girmek **ayrı bir yetki** olacak ve her giriş denetim kaydına
  geçecek — henüz tasarlanmadı (`12-acik-kararlar.md`).

### 5a. Platform ekibi rolleri (backend #102 — B-PY-01, B-MF-02/03; 23.12.2026)

`is_platform_admin = true` artık **platform ekibi üyesi** demektir; ne yapabileceğini
`users.platform_role` belirler. Rol **boşsa yönetici** sayılır (eski kayıtlar ve testler geriye
uyumlu; göç mevcut üyeleri `admin` yapar). Uçlar rol adına değil **izne** bakar
(`domain/platform_team.py`); izin yoksa **403**, ekip üyesi değilse yine **404**.

| İzin | Ne verir |
|---|---|
| `platform.admin` | tam yetki (eski "platform yöneticisi" uçları: site düzenleme vb.) |
| `platform.overview.read` | platform özeti, plan listesi |
| `platform.customers.read` · `platform.customers.manage` | müşteri ayrıntısı, sözleşmeler, görüşmeler · müşteri/site açma, plan değiştirme, sözleşme ve görüşme yazma |
| `platform.support.tickets` | destek biletleri, yanıt, destek oturumu talebi, sakin olarak görüntüleme |
| `platform.support.all_sites` | biletleri bütün sitelerde görür (yoksa yalnız atandığı siteler) |
| `platform.support.assign` | bileti personele atar |
| `platform.knowledge.manage` | bilgi bankası yönetimi |
| `platform.index_values.manage` | endeks değerleri (TÜFE/ÜFE) |
| `platform.users.manage` | ekip üyesi açma (davetle), rol, pasifleştirme, site ataması |

| Rol | İzinler |
|---|---|
| Yönetici (`admin`) | hepsi |
| Destek (`support`) | özet, biletler, bilgi bankası — **site kapsamlı**: yalnız atandığı sitelerin ve kendisine atanmış biletleri görür; destek oturumunu yalnız atandığı site için ister |
| Yazılım geliştirici (`developer`) | özet, biletler (yalnız `software` türü), bütün siteler |
| Muhasebe (`accounting`) | özet, müşteri okuma, endeks değerleri |
| Satış (`sales`) | özet, müşteri okuma ve yazma |

- Yeni ekip üyesi **davetle** açılır (P16c); parola yanıtta dönmez.
- Kendi rolünü/erişimini değiştiremez; son etkin yönetici düşürülemez.
- Hiçbir rol müşterinin borç/sakin verisini görmez; destek oturumu kuralı (K12) aynen geçerli.
- `GET /me` → `platform_role`, `platform_permissions` (menü buna göre).

## 6. Sakin

- `users.kind = resident`, sitede `role = Sakin` üyeliği, üyelikte **`person_id` dolu**.
- Sakinin gördüğü her şey `person_id` üzerinden süzülür: kendi cari hesapları, kendi bölümü,
  kendi talepleri, kendisine hedeflenen duyurular.
- **Sakin ekranı kuralı:** bir sakinin bakiyesini yalnızca (a) o sakinin kendisi ya da (b)
  `finance.read` izni olan personel görebilir. Güvenlik görevlisi siteye erişebilir ama sakin
  bakiyesi uç noktasından **403** alır. (Referans uygulamada bu bir sızıntıydı, test eklendi.)

## 7. Yanıt kodları

| Durum | Kod |
|---|---|
| Giriş yapılmamış / oturum düşmüş | **401** |
| Site yok, **ya da kullanıcının o siteye erişimi yok** | **404** — 403 değil |
| Modül sitede kapalı ya da planda yok | **404** |
| Siteye erişimi var ama bu işlem için izni yok | **403** |
| Platform ucu, kullanıcı platform yöneticisi değil | **404** |

## 8. Giriş ve oturum (ÖNERİ — Furkan'ın kararı)

- E-posta + parola. E-posta küçük harfe çevrilir.
- Parola en az 8 karakter; hash `argon2id` (ya da bcrypt).
- **5 hatalı denemede 15 dakika kilit.**
- Web için: kısa ömürlü **erişim jetonu (JWT, 15 dk)** bellekte + **yenileme jetonu httpOnly,
  Secure, SameSite=Lax çerezde.** Jetonu `localStorage`'a koymak XSS'te çalınır.
- Mobil için: aynı JWT, `Authorization: Bearer`.
- Oturum ömrü 8 saat, kayan pencere.
- Giriş sonrası `GET /api/v1/me` → `UserAccess` (§4). Frontend yönlendirmeyi buna göre yapar:
  platform yöneticisi → platform paneli, sakin → sakin ekranı, tek siteli personel → o site,
  çok siteli → portföy.
- Sonra eklenecek: telefonla tek kullanımlık kod (OTP), iki adımlı doğrulama (yöneticiler için).

### 8.1 Uygulama notları (karar: Furkan, 30.09.2026)

- **Kendi kendine kayıt yok.** Kullanıcıyı platform (`POST /platform/customers`) ya da
  `members.manage` izni olan yönetici oluşturur.
- Erişim jetonu: HS256 JWT (`iss=site-yonetim`, `aud=site-yonetim-api`, `sub`, `sid`, `typ=access`).
  Her istekte `sid` oturumunun iptal edilmediği ve kullanıcının aktif olduğu kontrol edilir —
  **çıkış ve hesap pasifleştirme anında etkilidir.**
- Yenileme jetonu: çerez `sy_refresh`, `Path=/api/v1/auth`, httpOnly, SameSite=Lax, üretimde
  Secure. Her `/auth/refresh`'te döner; eski jeton tekrar gelirse oturum iptal edilir.
  Çerezle çalışan uçlar `Origin` başlığı varsa `CORS_ORIGINS` dışını 403 ile reddeder (CSRF).
- Yanlış parola ile bilinmeyen e-posta **aynı** yanıtı (401, "E-posta veya parola hatalı.") ve
  yaklaşık aynı süreyi alır. Pasif hesap da aynı yanıtı alır. Kilitli hesap 429.
- Kilit sayacı paralel denemelerle atlatılamaz (kullanıcı satırı `FOR UPDATE`).
- **Pasif açık üyelik** o sitedeki türetilmiş (şirket) erişimini de kapatır — bir sitedeki
  erişimi kaldırmanın güvenilir yolu.
- **Platform yöneticisinin** kayıtta site üyeliği olsa bile yok sayılır (§5).
- **IP bazlı hız sınırı** (paylaşılan depo PostgreSQL, `login_throttle`): bir adresten 15 dakikada
  20 hatalı deneme (`LOGIN_IP_MAX_FAILURES`, `LOGIN_IP_WINDOW_MINUTES`) → 429
  `too_many_attempts`, parola denenmez. Parola püskürtmeye (çok hesaba az deneme) karşı; hesap
  kilidinin yanında ikinci katman. Adresin sayaç satırı giriş boyunca kilitlenir — aynı
  adresten girişler sıraya girer, paralel denemeler sınırı aşamaz. Yalnız hatalı deneme
  sayılır; başarılı giriş sayacı **sıfırlamaz** (geçerli bir hesapla araya giriş sokarak sınır
  atlatılamaz). Ters vekil arkasında `FORWARDED_ALLOW_IPS` verilmezse bütün istekler vekilin
  adresinden gelmiş sayılır.
- **Geçici parola:** platformun açtığı ilk yetkili `must_change_password` ile başlar. Değiştirene
  kadar yalnız `/me`, `/auth/*` ve `POST /auth/change-password` çalışır; diğer her uç 403
  `password_change_required` (varsayılan kapı `password_changed`, `tests/architecture`).
  Değişiklikte mevcut parola doğrulanır (yanlışsa hesap kilidi sayacı artar), diğer oturumlar
  iptal edilir.
- Henüz yok: mobil için gövdeyle yenileme, OTP/2FA, parola sıfırlama (e-posta altyapısı yok).

## 9. Demo hesapları

`10-demo-veri.md`.

## Referans

`brhnnkaraa6/siteyonetimi`:
- İzinler ve roller: `src/SiteYonetimi.Domain/Access/Permissions.cs`
- Erişim çözümleme: `src/SiteYonetimi.Infrastructure/Identity/AccessService.cs`
- İstek filtresi (404/403): `src/SiteYonetimi.Web/Infrastructure/SiteContext.cs`
- Platform yöneticisi: `src/SiteYonetimi.Web/Controllers/PlatformController.cs` (`RequirePlatformAdminAttribute`)


### 8.3 SMS koduyla giriş, iki adımlı doğrulama, step-up (P5 — 27.10.2026)

- **Telefonla giriş** (sakin, saha): `POST /auth/otp/request` → `POST /auth/otp/verify`. Kayıtlı
  olsun olmasın aynı yanıt; kodun yalnız HMAC özeti saklanır (`otp_challenges`); sınırlar
  Yazılım Dokümanı §4.7 (60 sn, günde 10, 5 hatada 15 dk kilit) + IP başına istek sınırı.
- **İki adımlı doğrulama** (TOTP, RFC 6238): yönetici rollerinde zorunlu (`domain/mfa.py`
  `MFA_SITE_ROLES`, şirket rolü, platform yöneticisi). 2FA kurulu kullanıcının girişi **bekleyen
  oturum** açar; kod girilene dek her uç 401 `mfa_required` (`api/deps.mfa_passed`). Sır
  `core/secretbox` ile şifreli (`DATA_ENCRYPTION_KEY`, yoksa JWT sırrından türetilir); yedek
  kodların yalnız özeti; aynı TOTP adımı iki kez geçmez.
- **Geçiş süresi:** kurmamış yönetici ilk girişinden itibaren `MFA_GRACE_DAYS` gün uyarıyla
  girer (`mfa_setup_deadline`); süre dolunca `password_changed` kapısı 403 `mfa_setup_required`
  döner — açık kalanlar: `/me`, `/me/security`, `/auth/mfa/setup|enable`, parola değişikliği.
- **Step-up:** `Depends(require_step_up())` — oturumun son güçlü doğrulaması (`verified_at`) 5
  dakikadan eskiyse 403 `step_up_required`; `financial=True, sensitive=False` yalnız telefon son
  24 saatte değiştiyse ister. Yeniden doğrulama `POST /auth/step-up`.
- **Davet:** yeni kullanıcıya geçici parola yerine 72 saatlik tek kullanımlık bağlantı
  (`user_invitations`, jetonun yalnız özeti); kabul edince parola belirlenir.
- Kimlik olaylarının hepsi `auth_events`'e yazılır (hedef telefon/e-posta yazılmaz).
- İzinler: `notifications.manage` (yönetici — SMS hesabı, kota, sessiz saat, teslim kayıtları),
  `reports.schedule` (yönetici, muhasebe — planlı raporlar).

### Şeffaflık raporu izinleri (P12, 27.10.2026 — K32)

| İzin | Roller | Ne |
|---|---|---|
| `transparency.manage` | Yönetici, Muhasebe | şeffaflık raporu taslağı hazırlama, silme, yayına gönderme |
| `transparency.publish` | Yönetici | "Şeffaflık raporu" onay kuralı yoksa doğrudan yayın |

Acil durum: başlatma/bitirme `announcements.publish` ya da `security.incidents`; pano ve yoklama ayrıca `security.visitors`. Anket isimli dökümü (K31) `polls.manage`.
