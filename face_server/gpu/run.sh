#!/usr/bin/env bash
# Yüz + ses sunucusunu seçilen yüz modeliyle başlatır (port 8100).
# Kullanım:  FACE_SERVER_API_KEY=... bash face_server/gpu/run.sh avtr1|ditto
# Model değiştirmek: Ctrl+C, sonra diğer adla yeniden çalıştır (backend ayarı değişmez).
set -euo pipefail

MODEL="${1:?kullanım: run.sh avtr1|ditto}"
W="${EVA_WORK:-/workspace}"
: "${FACE_SERVER_API_KEY:?FACE_SERVER_API_KEY gerekli (backend ile aynı değer)}"

export FACE_GENERATOR="$MODEL"
# Kod imajdaki /opt/eva'dan (EVA_REPO) çalışsın. Ağ diskindeki ortamlara eva_face, kurulum
# sırasında "pip install -e" ile diskteki eski bir kopyadan ($W/EVA) bağlanmıştı; PYTHONPATH
# o bağlantının önüne geçer. (2026-12-05: worker'lar bu yüzden eski kodla açılıyordu: Nano
# hiç denenmiyor, ses temposu ve gecikme logu çalışmıyordu.)
export PYTHONPATH="${EVA_REPO:-$W/EVA}/face_server${PYTHONPATH:+:$PYTHONPATH}"
export FACE_VOICE="${FACE_VOICE:-voxcpm2}"
export FACE_VOICE_DIR="$W/eva_voices"
# Sunucu yalnızca kendi LiveKit Cloud adresimize bağlanabilsin.
export FACE_ALLOWED_LIVEKIT_HOSTS="${FACE_ALLOWED_LIVEKIT_HOSTS:-.livekit.cloud}"
export HF_HOME="$W/hf_cache"
# Ses modeli (VoxCPM2) açılışta PyTorch ile derlenir. Varsayılan önbellek /tmp'de ve worker
# kapanınca siliniyor; ağ diskine yazınca sonraki soğuk açılışlar derlemeyi baştan yapmaz.
# Derlenmiş çekirdekler GPU mimarisine özel: her mimari kendi klasörünü kullanır.
GPU_ARCH="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -c '0-9\n' '_' || true)"
export TORCHINDUCTOR_CACHE_DIR="$W/torch_cache/sm${GPU_ARCH:-unknown}"
export TRITON_CACHE_DIR="$TORCHINDUCTOR_CACHE_DIR/triton"
export TORCHINDUCTOR_FX_GRAPH_CACHE=1 TORCHINDUCTOR_AUTOGRAD_CACHE=1
mkdir -p "$TRITON_CACHE_DIR"
# RunPod'un HTTPS vekili (https://<pod>-8100.proxy.runpod.net) dışarıdan buraya ulaşır.
export FACE_SERVER_HOST=0.0.0.0
# Serverless yük dengeleyicisi portu PORT ile verir.
export FACE_SERVER_PORT="${PORT:-${FACE_SERVER_PORT:-8100}}"

case "$MODEL" in
  avtr1)
    export AVTR1_DIR="$W/avtr-1" AVTR1_LOCAL_STORAGE="$W/avtr1_storage"
    # Telefondaki görüşme kutusu 3:4 dik; kare görüntüde dik fotoğraf basık görünüyordu.
    export FACE_WIDTH="${FACE_WIDTH:-576}" FACE_HEIGHT="${FACE_HEIGHT:-768}"
    # Ses motoru: nano (Nano-vLLM, hızlı; kurulu değilse ya da açılamazsa kendiliğinden torch'a
    # düşer) ya da torch (VoxCPM'in kendi paketi). Endpoint ortamından değiştirilir.
    export VOXCPM_BACKEND="${VOXCPM_BACKEND:-nano}"
    cd "$W/avtr-1"
    # AVTR-1'in asıl ortamı "renderer" (TensorRT orada); "default" ortamı kullanılmaz.
    exec .pixi/envs/renderer/bin/python -m eva_face
    ;;
  ditto)
    export DITTO_DIR="$W/ditto-talkinghead"
    # Ditto'nun SDK'sı tek akışlı: GPU başına bir görüşme; dinleme hareketi (sessizlikten kare)
    # bu modelde gecikmeli geldiği için kapalı.
    export FACE_SESSIONS_PER_GPU=1 FACE_IDLE_MOTION=0
    cd "$W/ditto-talkinghead"
    exec .venv/bin/python -m eva_face
    ;;
  *) echo "bilinmeyen model: $MODEL"; exit 2 ;;
esac
