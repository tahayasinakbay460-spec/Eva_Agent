#!/bin/sh
# Günlük yedek: veritabanı + şifreli dosyalar + ana anahtar. Son 14 gün saklanır.
# Ana anahtar olmadan şifreli ses/yüz dosyaları açılmaz; bu yüzden ikisi birlikte yedeklenir.
# Her gece 04:00'te kendiliğinden çalışması için (crontab -e ile eklenir):
#   0 4 * * * /root/EVA/deploy/backup.sh >> /root/EVA/deploy/backups/backup.log 2>&1
# Geri yükleme:
#   gunzip -c backups/db-TARIH.sql.gz | docker compose exec -T db psql -U eva eva
#   docker compose run --rm -T --entrypoint tar api -xzf - -C / < backups/data-TARIH.tar.gz
set -e
cd "$(dirname "$0")"
mkdir -p backups
STAMP=$(date +%Y-%m-%d_%H%M)
docker compose exec -T db pg_dump -U eva eva | gzip > "backups/db-$STAMP.sql.gz"
docker compose exec -T api tar -czf - -C / data > "backups/data-$STAMP.tar.gz"
chmod 600 backups/*-"$STAMP".*
find backups -name 'db-*.sql.gz' -mtime +14 -delete
find backups -name 'data-*.tar.gz' -mtime +14 -delete
echo "$(date) yedek alındı"
