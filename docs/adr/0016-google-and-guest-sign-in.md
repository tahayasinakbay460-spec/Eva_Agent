# ADR 0016: Google ile giriş ve misafir girişi

Tarih: 2026-11-25 · Durum: kabul edildi (sahip: "passkey'i bizim insanlar anlamaz; Google,
telefon, Apple ile giriş olsun; deneme yapacağım, millet direkt girebilsin")

## Bağlam

ADR 0002'deki giriş (passkey önerilen, e-posta + şifre + kod) teknik olarak güçlü ama hedef
kullanıcıya yabancı: "passkey" kelimesi tanınmıyor, e-posta kodu Brevo anahtarı girilene kadar
gitmiyor. Sahip yakında kullanıcı denemesi yapacak; giriş en az sürtünmeyle olmalı.

## Karar

**Karşılama ekranı** (`frontend/src/components/auth/Welcome.tsx`): Google, Apple, telefon,
e-posta ve "Misafir olarak dene". Apple ve telefon şimdilik "yakında" (Apple yıllık 99 $
geliştirici hesabı, telefon bir SMS sağlayıcısı ister; §15). Passkey kaldırılmadı, e-posta
ekranında küçük bir bağlantının arkasında.

**Onay:** yeni hesap açan her yolda tek kutu: "18 yaşından büyüğüm ve EVA'nın yapay zekâ olduğunu
biliyorum" (§7, §12). Backend iki beyanı da ayrı alanlar olarak zorunlu tutar.

**Google** (`POST /auth/google`, `services/social_auth_service.py`):
- Tarayıcıda Google Identity Services düğmesi (Google'ın script'i, `ux_mode: popup`); dönen kimlik
  token'ı (JWT) backend'e gider. Doğrulama Google'ın resmi kütüphanesiyle (`google-auth`,
  `id_token.verify_oauth2_token`: imza, süre, `aud`); `iss` ayrıca kontrol edilir (Google
  dokümanı, 2026-11-25'te okundu). Kütüphane senkron olduğu için ayrı iş parçacığında çalışır.
- Kullanıcı `sub` ile tanınır (`users.google_sub`, tekil), e-postayla değil.
- **Hesap birleştirme yalnızca Google adresin sahibiyse:** `email_verified` + (`@gmail.com` ya da
  `hd`). Aksi halde, başkasının e-postasıyla Google hesabı açan biri o kişinin EVA hesabına
  girebilirdi; bu durumda 409 `email_in_use`. Başka bir Google hesabına bağlı hesap da alınamaz.
- `EVA_GOOGLE_CLIENT_ID` (gizli değil) yoksa uç 404 döner, düğme "yakında" görünür
  (`GET /auth/providers`).
- Nonce şimdilik kullanılmıyor (token tek seferlik oturuma çevriliyor, ömrü kısa); ileride eklenebilir.

**Misafir** (`POST /auth/guest`):
- Bilgi istemeden hesap açar (`users.is_guest`); beyanlar yine zorunlu.
- IP başına saatte `EVA_GUEST_SIGNUPS_PER_HOUR` (5). Plan sınırları (günlük mesaj) geçerli.
- Görüntülü görüşme açamaz (403 `sign_in_required`): dakikası ~0,23 $ ve sınırsız misafir
  hesabıyla kolayca yakılır.

## Sonuçlar

- (+) Tek tıkla giriş; deneme kullanıcıları için sıfır sürtünme.
- (−) Misafirlerin hesabı tarayıcıdaki çereze bağlı; çerez silinirse hesap kaybolur.
  Sıradaki adım: misafir Google'ı bağlayınca aynı hesap devam etsin (anılar korunur).
- (−) Kullanılmayan misafir hesaplarının temizliği (ör. 30 gün hareketsiz) henüz yok.
- Kurulum: Google Cloud Console → APIs & Services → Credentials → OAuth client ID (Web
  application); "Authorized JavaScript origins"a `http://localhost:3000` ve canlı adres;
  çıkan istemci kimliği `backend/.env`'de `EVA_GOOGLE_CLIENT_ID`.
