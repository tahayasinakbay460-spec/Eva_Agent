# API kutusu (FastAPI). Dev modunda arka plan işçisi de bunun içinde döner (hafıza çıkarma vb.).
# Klasör düzeni repodakiyle aynı (/app/backend, /app/config): ayarlardaki göreli yollar çalışsın.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app/backend

# Önce yalnızca paket listesi: kod değişip paketler değişmediyse bu katman önbellekten gelir.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY backend/ ./
RUN uv sync --frozen --no-dev

# Root olmayan kullanıcı. /data: şifreli dosyalar ve ana anahtar (kalıcı volume bağlanır).
RUN useradd --create-home eva && mkdir -p /data && chown -R eva /app /data
USER eva

ENV PATH="/app/backend/.venv/bin:$PATH"

# 1) Veritabanını güncelle (yeni migration varsa uygular, veri silinmez)  2) sunucuyu aç.
# --proxy-headers: Caddy gerçek kullanıcı IP'sini X-Forwarded-For ile iletir; hız sınırı
# (misafir girişi IP başına saatte 5 vb.) buna bakar. Bu olmasa herkes tek kişi sayılırdı.
CMD alembic upgrade head && \
    uvicorn app.main:app --host 0.0.0.0 --port 8000 \
      --proxy-headers --forwarded-allow-ips='*' --no-access-log
