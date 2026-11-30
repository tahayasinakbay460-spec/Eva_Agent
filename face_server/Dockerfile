# EVA yüz + ses sunucusu: RunPod serverless (yük dengeleyicili endpoint) imajı.
# Model ağırlıkları ve Python ortamları imajda DEĞİL, ağ diskinde (/runpod-volume): imaj küçük
# kalır, worker açılışı hızlı olur. Ayrıntı: gpu/SERVERLESS.md
#
# Derleme (VPS'te, depo kökünden):  docker build -t <kayıt>/eva-face:latest face_server
FROM nvidia/cuda:12.8.1-cudnn-devel-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive \
    PATH=/root/.local/bin:/root/.pixi/bin:$PATH \
    PYTHONUNBUFFERED=1

RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends \
       git git-lfs ffmpeg curl ca-certificates python3 util-linux \
    && git lfs install --skip-repo \
    && rm -rf /var/lib/apt/lists/*

# uv (Python ortamları) ve pixi (AVTR-1'in ortam yöneticisi)
RUN curl -LsSf https://astral.sh/uv/install.sh | sh \
    && curl -fsSL https://pixi.sh/install.sh | sh

COPY . /opt/eva/face_server
RUN chmod +x /opt/eva/face_server/gpu/*.sh

# RunPod yük dengeleyicisi: PORT ve PORT_HEALTH aynı (8100); sağlık yolu /ping.
ENV PORT=8100 PORT_HEALTH=8100
EXPOSE 8100

ENTRYPOINT ["/opt/eva/face_server/gpu/serverless_start.sh"]
