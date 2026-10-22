# ADR 0013: Planlar, dakika kotası ve ödeme altyapısı

Tarih: 2026-10-22 · Durum: kabul edildi (sahip: abonelik + ek dakika paketi, Türkiye + yurt dışı;
gerçek ödeme sağlayıcısı şirket kurulunca seçilecek)

## Bağlam

En pahalı şey görüntülü görüşme dakikası (avatar), sonra sesli görüşme (STT + TTS), en ucuzu
yazışma. Şu an tek sınır "kişi başı günde 30 dk görüntülü" (`video_daily_quota_s`); ödeme yok,
herkes bedava kullanıyor. Sahip yayından önce ücretli planlar istiyor; kendisi (admin) gösterim için
ücretsiz kullanacak. Ödeme sağlayıcısı henüz yok (şirket kurulacak; büyük ihtimalle Türkiye için
iyzico/PayTR, yurt dışı için Paddle gibi bir aracı satıcı). Sistem, anahtar gelince tak-çalıştır
olmalı.

## Karar

- **Planlar ve paketler config'de:** `config/plans.yaml`. Her plan: aylık görüntülü dakika, aylık
  sesli dakika, günlük mesaj sınırı (boş = sınırsız) ve para birimine göre fiyat. Paketler: tek
  seferlik ek dakika (görüntülü ya da sesli), son kullanma süresiyle. Fiyat değiştirmek kod
  değişikliği değildir. Planı olmayan herkes `free` planındadır.
- **Dönem:** abonelikte sağlayıcının bildirdiği dönem; ücretsiz planda takvim ayı (UTC).
- **Harcama sırası:** önce planın bu dönemki dakikaları, bitince en eski paket (süresi geçmemiş).
- **Ölçüm görüşme kaydından:** `call_sessions` gerçeğin kaynağıdır. Biten bir görüşme sonradan
  "faturalanır" (`billed_at`): süresi (`max_duration_s` ile sınırlı) `usage_charges` tablosuna
  plan / paket satırları olarak yazılır. Görüşme hangi yoldan biterse bitsin (kullanıcı, ajan,
  yeni görüşme, Miras iptali) yeni bir görüşme başlarken ya da bakiye sorulurken hesaplanır;
  böylece hiçbir kapanış yolu unutulmaz. Kullanıcı aynı anda tek görüşme yapabildiği için
  harcanmamış süre iki kez kullanılamaz.
- **Görüşme süresi bakiyeye göre:** görüşme başlarken `max_duration_s = min(tek görüşme sınırı,
  kalan bakiye)`; bakiye 30 sn altındaysa görüşme açılmaz (`minutes_exhausted`, 402).
- **Mesaj sınırı:** plan günlük mesaj sınırı koyuyorsa kullanıcının bugünkü (UTC) mesajları sayılır;
  dolunca 402 `chat_limit_reached`. Kriz bandı ve 112 yönlendirmesi sınırdan bağımsızdır: sınır
  yeni mesajı engeller, ama kullanıcı ekranda her zaman kriz kaynaklarını görebilir.
- **Admin sınırsız ve ücretsiz:** görüşmeleri `admin` kaynağıyla kaydedilir (maliyet ölçümünde görünür).
- **Sağlayıcı bütçe kilidi:** `EVA_VIDEO_TOTAL_BUDGET_S` verilirse tüm kullanıcıların toplam görüntülü
  süresi bu sınırı geçemez (ör. LemonSlice'ta deneme için 41 dk = 2460). Admin de dahildir; para
  sağlayıcıya gider.
- **Ödeme sağlayıcısı arayüzü (`PaymentProvider`):** ödeme sayfası oluştur, imzalı webhook'u doğrula
  ve bizim olay tipimize çevir, aboneliği iptal et. İlk adaptör `mock` (ağsız, dev/test); staging/prod
  mock ödemeyle açılmaz. Kart bilgisi hiçbir zaman bizim sunucumuza gelmez (sağlayıcının sayfası).
  Abonelik ve paketler yalnızca doğrulanmış webhook olayıyla açılır, istemcinin "ödedim" demesiyle değil.

## Sonuçlar

- `video_daily_quota_s` kalkar; yerini plan kotası alır. Tek görüşme sınırı (`video_max_duration_s`)
  ve boşta kalma sınırı kalır.
- Fiyatlar taslaktır; gerçek maliyet ölçüldükten sonra sahip belirler (§15 "Gelir modeli").
- Mobil uygulamada mağaza içi satın alma kuralları ayrıca ele alınacak (web önce).
- Persona hiçbir zaman abonelik satmaz, bakiye bitince duygusal baskı kurmaz (§5.1, §8.4); bakiye
  uyarısı yalnızca ürün arayüzündedir.
