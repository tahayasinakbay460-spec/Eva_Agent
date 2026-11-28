# Sesli/görüntülü görüşme ajanı (realtime/, LiveKit Agents). LiveKit Cloud'a kendisi bağlanır;
# dışarıdan ona gelen bağlantı yok, bu yüzden port açmaz. backend'i yerel paket olarak kullanır.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/opt/models

WORKDIR /app/realtime

COPY backend/ /app/backend/
COPY realtime/pyproject.toml realtime/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY realtime/ ./
RUN uv sync --frozen --no-dev

# VAD ve tur sonu modelleri kutunun içine iner: her açılışta yeniden indirilmez.
RUN mkdir -p $HF_HOME && .venv/bin/python -m livekit.agents download-files

RUN useradd --create-home eva && mkdir -p /data && chown -R eva /app /data $HF_HOME
USER eva

ENV PATH="/app/realtime/.venv/bin:$PATH"

# `start` = üretim modu (`dev` gibi kod değişince yeniden başlamaz).
CMD ["python", "-m", "eva_realtime", "start"]
