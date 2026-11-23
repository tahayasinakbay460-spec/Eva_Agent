# ADR 0014: Kendi yüz sunucumuz (face_server)

Tarih: 2026-11-23 · Durum: kabul edildi (sahip: modeli ticari olarak kendimiz çalıştırmak ve
geliştirmek istiyor; ücretsiz demoda SoulX-FlashHead'i denedi ve beğendi)

## Bağlam

Görüntülü görüşmede yüzü şu an LemonSlice üretiyor (ADR 0007): dakika başı ücretli, model ve
veri onların elinde. Sahip yüz modelini kendi GPU'muzda çalıştırmak ve zamanla kendi verimizle
geliştirmek istiyor (§14 Faz 7'nin öne alınması).

Aday modeller araştırıldı (2026-11-23). Tek fotoğraf + sesten gerçek zamanlı akış yapan ve ticari
kullanıma izin veren en iyi aday **SoulX-FlashHead** (Soul AI Lab, 1.3B):
- Lisans (model kartı, "Component Licenses"): DiT ağırlıkları, Wan-2.1 VAE ve wav2vec2 Apache-2.0;
  Lite sürümünün LTX-Video-0.9 VAE'si Open-RAIL-M (ticari serbest, kullanım kısıtlarıyla). Pro
  sürümü tamamen Apache-2.0.
- Hız (yazarların ölçümü): Lite tek RTX 4090'da 96 FPS / aynı anda 3 gerçek zamanlı yayın;
  Pro tek 4090'da ~10,8 FPS, gerçek zamanlı için 2× RTX 5090.
- Sahibin denemesi (ücretsiz HF demosu, 13,5 sn): kimlik korunuyor, dudak sese oturuyor; netlik
  düşük (512×512), baş hareketi az, 72 karede bir (2,88 sn) parça birleşim sıçraması var.
- Elenenler: AVTR-1 (renderer/streamer PolyForm Noncommercial + InsightFace lisansı), Kyutai AURA
  (CC BY-NC), Alibaba Live Avatar (14B, çoklu H800), MuseTalk (video ister, tek fotoğraf değil),
  LivePortrait (sesle değil videoyla sürülür).

## Karar

- **Ayrı servis:** `face_server/` (ayrı uv projesi, paket `eva_face`). GPU makinesinde çalışır;
  backend'e ve veritabanına bağımlı değildir.
- **LemonSlice'la aynı sözleşme:** sunucu bizim LiveKit odamıza `eva-avatar` olarak katılır, sesi
  odanın standart avatar kanalından (LiveKit data stream) alır, sesi ve görüntüyü birlikte basar,
  "başladım / bitirdim" bildirimlerini yollar. Ajan tarafında (`realtime/`) hiçbir şey değişmez;
  backend'de yalnızca yeni bir adaptör var (`providers/eva_face.py`, `RoomAvatarSession`).
  Seçim `config/providers.yaml` ile: `avatar.realtime: { provider: eva_face, api_url: ... }`.
- **Model ile tesisat ayrı:** model yalnızca `FaceModel` / `FaceStream` arayüzünü uygular (ses
  girer, RGBA kareler çıkar). Ses-görüntü eşlemesi, söz kesme, boşta kare ve oda yönetimi
  `eva_face.video` / `eva_face.sessions` içinde; LiveKit'in `AvatarRunner` ve
  `DataStreamAudioReceiver` yardımcıları kullanılır. `mock` model GPU istemez (testler ve CI);
  `flashhead` modeli GPU makinesinde, güncel çıkarım koduna bakılarak yazılacak.
- **Güvenlik:**
  - Backend ↔ sunucu ortak gizli anahtarla (`FACE_SERVER_API_KEY`, en az 16 karakter; yoksa
    sunucu açılmaz). Karşılaştırma sabit zamanlı.
  - Sunucuda LiveKit anahtarı yok: backend her görüşme için tek odaya, 5 dakikalık bir avatar
    token'ı üretir.
  - Kullanıcının fotoğrafı yalnızca o görüşme için gönderilir, sunucuda diske yazılmaz, oturum
    bitince bellekten gider; sihirli baytlarla tür kontrolü, 10 MB sınırı, EXIF taşınmaz.
  - Loglara token, fotoğraf, oda adresi yazılmaz.
- **Maliyet sınırları:** sunucu tarafında da aynı anda görüşme sınırı (`FACE_MAX_SESSIONS`,
  varsayılan 3; dolunca 503 `capacity_full` ve görüşme sesli devam eder), boşta kalma ve en uzun
  süre sınırı. Rate limit ayrıca yok: uca yalnızca backend erişir ve kapasite sınırı aynı işi görür.

## Sonuçlar

- Sağlayıcıdan bağımsızlık (§4.2) gerçekleşti: LemonSlice ile kendi sunucumuz arasında geçiş tek
  ayar.
- GPU maliyeti saatlik ve sabit (görüşme olmasa da makine açıksa ücret işler). Kapasite planlaması
  gerekecek.
- Sunucu kiralık GPU'da çalışırken LiveKit adresine oradan ulaşılabilmeli (LiveKit Cloud ya da
  herkese açık bir LiveKit).
- İnce ayar (fine-tuning) için yazarlar ham (distilled olmayan) ağırlıkları henüz yayınlamadı;
  kendi eğitim kodumuzu yazmak mümkün ama veri hakları ve rıza (§11.3) önce çözülmeli.
- Açık: sunucu ile backend arasında TLS (kiralık GPU'da ters vekil ya da tünel), FlashHead
  üreticisi, Pro/Lite seçimi, parça birleşim sıçramasının yumuşatılması.
