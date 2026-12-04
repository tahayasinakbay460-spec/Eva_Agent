#!/usr/bin/env bash
# GPU makinesinde (RunPod, Ubuntu + CUDA 12.x) yüz + ses sunucusunu kurar.
# Kullanım:  bash face_server/gpu/setup.sh [avtr1|ditto|nano|all]   (varsayılan: all; nano =
# hızlı ses motoru, avtr1'in üstüne eklenir)
#
# Her model kendi Python ortamında (bağımlılıkları çakışıyor); ikisine de face_server ve
# VoxCPM2 (ses) kurulur. Her şey /workspace altında: pod durdurulup açılınca kalır.
# AVTR-1 indirmesi Hugging Face girişi istiyor: HF_TOKEN ortamda olmalı (huggingface.co →
# Settings → Access Tokens, "Read"; model sayfasında lisans kabul edilmiş olmalı).
set -euo pipefail

WHICH="${1:-all}"
# Pod'da /workspace; serverless'ta ağ diski /runpod-volume (EVA_WORK ile verilir).
# Docker imajında kod /opt/eva altında (EVA_REPO).
W="${EVA_WORK:-/workspace}"
EVA="${EVA_REPO:-$W/EVA}"
export DEBIAN_FRONTEND=noninteractive

echo "== sistem paketleri"
# Docker imajında zaten kurulu; pod'da her açılışta yeniden kurulmalı (konteyner diski sıfırlanır).
if ! command -v ffmpeg >/dev/null || ! command -v git-lfs >/dev/null; then
  apt-get update -qq
  apt-get install -y -qq git git-lfs ffmpeg curl >/dev/null
fi
git lfs install --skip-repo >/dev/null
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"

setup_avtr1() {
  echo "== AVTR-1 (pixi ortamı, Python 3.12, TensorRT 10)"
  [ -d "$W/avtr-1" ] || git clone -q https://github.com/avaturn-live/avtr-1.git "$W/avtr-1"
  command -v pixi >/dev/null || curl -fsSL https://pixi.sh/install.sh | sh
  export PATH="$HOME/.pixi/bin:$PATH"
  cd "$W/avtr-1"
  export AVTR1_LOCAL_STORAGE="$W/avtr1_storage"
  pixi install
  # "pixi run download" önce etkileşimli "hf auth login" istiyor; token ortamdan okunur.
  : "${HF_TOKEN:?AVTR-1 için HF_TOKEN gerekli}"
  pixi run python scripts/download_artifacts.py
  # TensorRT motorları bu GPU'ya özel derlenir (birkaç dakika sürer).
  pixi run build-trt-engines-avtr1
  pixi run build-trt-engines-renderer
  pixi run build-trt-engines-hubert
  # AVTR-1'in asıl ortamı "renderer". PyTorch sabit kalmalı: voxcpm aksi halde CUDA 13'lü
  # torch çekip ortamı bozuyor (2026-11-28). torchcodec 0.5 = torch 2.7 ile uyumlu sürüm.
  uv pip install -q --python .pixi/envs/renderer/bin/python     --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match     "torch==2.7.1+cu128" "torchaudio==2.7.1+cu128" "numpy==2.0.0" "torchcodec==0.5"     "voxcpm==2.0.3" -e "$EVA/face_server"
  cd "$W"
}

setup_ditto() {
  echo "== Ditto (venv, Python 3.10, TensorRT 8.6.1)"
  [ -d "$W/ditto-talkinghead" ] || git clone -q https://github.com/antgroup/ditto-talkinghead.git "$W/ditto-talkinghead"
  cd "$W/ditto-talkinghead"
  [ -d checkpoints ] || git clone -q https://huggingface.co/digital-avatar/ditto-talkinghead checkpoints
  [ -d .venv ] || uv venv -q --python 3.10 .venv
  # shellcheck disable=SC1091
  . .venv/bin/activate
  uv pip install -q torch==2.5.1 torchvision==0.20.1 torchaudio==2.5.1 \
    --index-url https://download.pytorch.org/whl/cu121
  # tensorrt==8.6.1 üst paketi uv ile derlenemiyor (2026-12-01): alt paketleri NVIDIA deposundan
  # kurup "tensorrt" modülünü ince bir sarmalayıcıyla oluşturuyoruz.
  uv pip install -q --extra-index-url https://pypi.nvidia.com \
    tensorrt_libs==8.6.1 tensorrt_bindings==8.6.1
  # TensorRT 8.6 cuDNN 8 ister; torch cuDNN 9 kullanıyor, aynı pakette çakışırlar: ayrı klasör.
  [ -d cudnn8 ] || uv pip install -q --no-deps --target "$W/ditto-talkinghead/cudnn8" \
    nvidia-cudnn-cu12==8.9.2.26
  SP=".venv/lib/python3.10/site-packages"
  mkdir -p "$SP/tensorrt"
  cat > "$SP/tensorrt/__init__.py" <<EOF
# tensorrt==8.6.1 üst paketinin yerine (EVA setup.sh): cuDNN 8 + TensorRT kütüphanelerini yükler.
import ctypes, glob, os
for _lib in sorted(glob.glob("$W/ditto-talkinghead/cudnn8/nvidia/cudnn/lib/libcudnn*.so.8")):
    try:
        ctypes.CDLL(_lib, mode=ctypes.RTLD_GLOBAL)
    except OSError:
        pass
import tensorrt_libs as _libs
for _lib in sorted(glob.glob(os.path.join(os.path.dirname(_libs.__file__), "*.so*"))):
    try:
        ctypes.CDLL(_lib, mode=ctypes.RTLD_GLOBAL)
    except OSError:
        pass
from tensorrt_bindings import *  # noqa
from tensorrt_bindings import __version__  # noqa
EOF
  # cuda-python 13 "from cuda import cuda" yolunu kaldırdı; Ditto onu kullanıyor.
  uv pip install -q librosa tqdm filetype imageio opencv_python_headless \
    scikit-image cython "cuda-python==12.4.0" imageio-ffmpeg colored polygraphy "numpy==2.0.1" \
    onnxruntime-gpu
  uv pip install -q -e "$EVA/face_server" voxcpm
  deactivate
  cd "$W"
}

setup_nano() {
  # Hızlı ses motoru (Nano-vLLM, eva_face/voice_nano.py) AVTR-1'in "renderer" ortamına eklenir;
  # mevcut VoxCPM kurulumu, model ağırlıkları ve derleme önbelleği olduğu gibi kalır.
  # Kurulu paketlerin sürümleri kilitlenir (torch, numpy...): yalnızca eksik paketler eklenir,
  # yüz modeli bozulmaz. flash-attn derlemesi saatler sürer; hazır paketi torch'un ABI'sine
  # göre seçilir (Dao-AILab/flash-attention v2.8.3.post2, torch 2.7 + CUDA 12 + Python 3.12).
  echo "== Nano-vLLM ses motoru"
  local py="$W/avtr-1/.pixi/envs/renderer/bin/python"
  [ -x "$py" ] || { echo "önce: setup.sh avtr1"; return 1; }
  local abi
  abi="$("$py" -c 'import torch; print("TRUE" if torch._C._GLIBCXX_USE_CXX11_ABI else "FALSE")')"
  local fa="https://github.com/Dao-AILab/flash-attention/releases/download/v2.8.3.post2/flash_attn-2.8.3.post2+cu12torch2.7cxx11abi${abi}-cp312-cp312-linux_x86_64.whl"
  local pins
  pins="$(mktemp)"
  uv pip freeze --python "$py" | grep -v -e '^-e ' -e ' @ ' > "$pins"
  uv pip install -q --python "$py" -c "$pins"     --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match     "$fa" "nano-vllm-voxcpm==2.0.5"
  rm -f "$pins"
  "$py" -c 'import flash_attn, nanovllm_voxcpm; print("nano hazır", nanovllm_voxcpm.__version__)'
}

case "$WHICH" in
  avtr1) setup_avtr1 ;;
  nano) setup_nano ;;
  ditto) setup_ditto ;;
  all) setup_avtr1; setup_ditto ;;
  *) echo "kullanım: setup.sh [avtr1|ditto|nano|all]"; exit 2 ;;
esac
mkdir -p "$W/eva_voices" && chmod 700 "$W/eva_voices"
echo "== kurulum bitti. Başlatmak için: bash $EVA/face_server/gpu/run.sh avtr1   (ya da ditto)"
