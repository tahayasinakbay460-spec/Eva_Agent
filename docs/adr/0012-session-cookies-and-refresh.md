# ADR 0012: Oturumlar — httpOnly çerez, kısa ömürlü erişim, dönen yenileme token'ı, cihazlar

Tarih: 2026-10-21 · Durum: kabul edildi (sahip güvenlik açıklarının kapatılmasını istedi)

## Bağlam

Web istemcisi 7 gün geçerli tek bir token'ı `localStorage`'da tutuyordu: sayfaya sızan tek bir
betik (XSS) token'ı çalıp bir hafta kullanabilirdi. §11.2 kısa ömürlü erişim token'ı, yenileme
token'ı rotasyonu, yeniden kullanım tespiti ve cihaz/oturum yönetimi istiyor. İstek sınırı da
fiilen yalnızca IP'ye göre çalışıyordu (kullanıcı kimliği sınırdan sonra belirleniyordu).

## Karar

- **İki token, ikisi de opak ve yalnızca özetleri saklı** (`sessions` satırı = bir cihazdaki oturum):
  erişim token'ı 15 dk (`access_ttl_s`); yenileme token'ı oturum boyunca (son yenilemeden 30 gün,
  `session_ttl_hours`). Her yenilemede ikisi de değişir.
- **Yeniden kullanım tespiti:** bir önceki yenileme token'ı tekrar gelirse oturum kapanır. İstisna:
  aynı tarayıcının iki sekmesi aynı anda yenilerse ikincisi eski token'la gelir; son yenilemeden
  60 sn (`refresh_grace_s`) içindeyse 409 döner, istemci güncel çerezle isteği tekrarlar.
- **Web: httpOnly çerezler.** `eva_at` (erişim, `path=/`), `eva_rt` (yenileme, yalnızca
  `/auth/refresh`), `eva_device` (kalıcı rastgele cihaz kimliği). Hepsi `SameSite=Strict`,
  dev dışında `Secure`. Çerezle yenilemede token'lar gövdede **dönmez**.
- **CSRF:** çerezle kimlik doğrulanan, veri değiştiren her istek `X-EVA-CSRF` başlığı ister. Başka
  bir site bu başlığı ekleyemez (CORS ön kontrolüne takılır); `SameSite=Strict` ikinci katman.
- **Mobil / testler:** aynı erişim token'ı `Authorization: Bearer` ile; yenileme gövdeyle
  (`{"refresh_token": ...}`), yeni token'lar gövdede döner. Mobilde Keychain/Keystore'da tutulur.
- **Cihazlarım:** `GET /auth/sessions`, `DELETE /auth/sessions/{id}`, `POST /auth/sessions/revoke-others`.
  Etiket yalnızca "Chrome · Windows" düzeyinde; IP saklanmaz. Daha önce hiç girilmemiş bir
  cihazdan girişte (kullanıcının başka oturumu olduysa) e-postaya `new_device_login` bildirimi.
- **İstek sınırı oturuma göre:** sınır kimlik doğrulamadan önce çalıştığı için token'ın özetiyle
  anahtarlanır. Giriş, kod ve Miras anahtarı denemeleri ise her zaman IP'ye göre (`per_ip`);
  yoksa her yeni oturumla sayaç sıfırlanır.
- **Canlıya çıkış kontrolü:** staging/prod, sahte LLM/STT/TTS/avatar/moderasyon/embedding/e-posta,
  `localhost` WebAuthn RP ID'si ya da https olmayan origin'lerle açılmaz; sorunların hepsi
  birlikte listelenir.

## Sonuçlar

- Frontend ve API **aynı siteden** (ör. `eva.app` + `api.eva.app`) sunulmalı; yoksa
  `SameSite=Strict` çerezler gitmez. Farklı sitelerde barındırma gerekirse bu ADR yeniden ele alınır.
- Yenileme sırasında oturum kapanırsa kullanıcı giriş ekranına döner; veri kaybı yok.
- Sayaçlar hâlâ süreç belleğinde; birden çok sunucuda Redis'e taşınmalı (§3).
