#!/usr/bin/env bash
# RunPod serverless (yük dengeleyicili endpoint) worker'ının açılış betiği; Docker imajının
# giriş noktası. Ağır her şey (model ağırlıkları, Python ortamları, TensorRT motorları) ağ
# diskinde durur; imajda yalnızca kod ve sistem araçları var.
#
# İlk açılışta (bu diskte bu model + bu GPU tipi için hiç kurulum yoksa) setup.sh çalışır:
# uzun sürer (~20-40 dk). Bu sırada /ping 204 ("hazırlanıyor") döner ki RunPod worker'ı
# bozuk sanmasın. Sonraki açılışlar doğrudan sunucuyu başlatır (birkaç dakika: model yükleme).
set -euo pipefail

MODEL="${FACE_GENERATOR:-avtr1}"
if [ -d /runpod-volume ]; then
  export EVA_WORK=/runpod-volume
else
  export EVA_WORK=/workspace
fi
export EVA_REPO=/opt/eva
export PORT="${PORT:-8100}"

# TensorRT motorları GPU mimarisine özel derlenir (compute capability: 4090, L40S, RTX 6000 Ada
# hepsi 8.9 = aynı motorlar). Endpoint'te birden çok GPU tipi olabilir; mimari değişirse
# (ör. 5090 = 12.0) kurulum o mimari için yeniden yapılır.
GPU_ARCH="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -1 | tr -c '0-9\n' '_')"
MARK="$EVA_WORK/.eva_ready_${MODEL}_sm${GPU_ARCH}"

if [ ! -f "$MARK" ]; then
  # Kurulum sürerken sağlık kontrolüne "hazırlanıyor" de.
  python3 - <<'PY' &
import http.server, os
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(204)
        self.end_headers()
    def log_message(self, *args):
        pass
http.server.HTTPServer(("0.0.0.0", int(os.environ["PORT"])), H).serve_forever()
PY
  STUB=$!
  # Aynı diske aynı anda iki worker kurulum yapmasın.
  (
    flock 9
    [ -f "$MARK" ] || { bash "$EVA_REPO/face_server/gpu/setup.sh" "$MODEL" && touch "$MARK"; }
  ) 9>"$EVA_WORK/.eva_setup.lock"
  kill "$STUB" 2>/dev/null || true
  wait "$STUB" 2>/dev/null || true
fi

# Hızlı ses motoru (Nano-vLLM; VOXCPM_BACKEND=nano, run.sh'de varsayılan). Bu diskte bir kez
# kurulur (~1-3 dk). Kurulum başarısız olursa bir daha denenmez; sunucu VoxCPM'in kendi
# motoruyla açılır (eva_face.voice.load_engine). Yeniden denemek için .eva_nano_failed silinir.
if [ "$MODEL" = avtr1 ] && [ "${VOXCPM_BACKEND:-nano}" = nano ]; then
  NANO_MARK="$EVA_WORK/.eva_ready_nano"
  NANO_FAIL="$EVA_WORK/.eva_nano_failed"
  if [ ! -f "$NANO_MARK" ] && [ ! -f "$NANO_FAIL" ]; then
    (
      flock 9
      [ -f "$NANO_MARK" ] || [ -f "$NANO_FAIL" ] || {
        if bash "$EVA_REPO/face_server/gpu/setup.sh" nano; then touch "$NANO_MARK"
        else echo "nano kurulumu başarısız; standart ses motoruyla devam"; touch "$NANO_FAIL"; fi
      }
    ) 9>"$EVA_WORK/.eva_setup.lock"
  fi
fi

exec bash "$EVA_REPO/face_server/gpu/run.sh" "$MODEL"
