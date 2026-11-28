# EVA test sunucusu kurulumu

Tek VPS, Docker Compose. Kutular: `caddy` (https kapısı), `web` (Next.js), `api` (FastAPI + arka
plan işçisi), `agent` (görüşme ajanı), `db` (Postgres + pgvector). WebRTC LiveKit Cloud'da;
sunucuda yalnızca 80 ve 443 açık. Önerilen makine: 2 çekirdek, 4 GB RAM, Ubuntu 24.04.

## 1. Alan adı
Alan adı panelinde iki **A kaydı**, ikisi de sunucunun IP'sine:
- `alanadi.com`
- `api.alanadi.com`

## 2. Sunucu (bir kez)
```bash
ssh root@SUNUCU_IP
curl -fsSL https://get.docker.com | sh          # Docker + compose
git clone <repo adresi> /root/EVA
cd /root/EVA/deploy
cp server.env.example .env && nano .env         # DOMAIN, POSTGRES_PASSWORD, anahtarlar
```

## 3. Git'e girmeyen ayarları laptoptan kopyala (bir kez, değişince tekrar)
Laptopta, EVA klasöründe:
```bash
scp config/providers.local.yaml config/media.local.yaml root@SUNUCU_IP:/root/EVA/config/
scp -r config/media root@SUNUCU_IP:/root/EVA/config/
```

## 4. Başlat
```bash
cd /root/EVA/deploy
docker compose up -d --build      # ilk derleme birkaç dakika sürer
docker compose ps                 # hepsi "running" / api "healthy" olmalı
```
Sonra `https://alanadi.com` aç. Sertifikayı Caddy ilk açılışta kendisi alır (birkaç saniye).

Kendini admin yap (yüz/ses kaydını onaylamak için), önce sitede bir kez giriş yap:
```bash
docker compose exec api python scripts/make_admin.py <e-posta|ad>
```

## 5. Güncelleme
Laptopta `git push`, sonra sunucuda:
```bash
cd /root/EVA && git pull && cd deploy && docker compose up -d --build
```

## 6. Yedek (bir kez kur)
```bash
chmod +x /root/EVA/deploy/backup.sh
crontab -e      # şu satırı ekle:
# 0 4 * * * /root/EVA/deploy/backup.sh >> /root/EVA/deploy/backups/backup.log 2>&1
```
Yedek; veritabanını, şifreli ses/yüz dosyalarını ve onları açan ana anahtarı birlikte alır.

## Sık kullanılanlar
```bash
docker compose logs -f api        # ya da agent / web / caddy
docker compose restart agent
```
**`docker compose down -v` yazma:** `-v` veritabanını, dosyaları ve ana anahtarı siler.

## Notlar
- Sunucu laptoptaki gibi `EVA_ENV=dev` çalışır; şifresiz giriş ucu (`/auth/dev-login`) kapalı.
- Google girişi için Google Cloud Console'da OAuth istemcisine `https://alanadi.com` eklenmeli.
- Laptoptaki veriler (SQLite) sunucuya taşınmaz; sunucuda yeni hesap ve yeni ses/yüz kaydı yapılır.
