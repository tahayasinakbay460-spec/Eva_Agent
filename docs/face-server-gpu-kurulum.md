# Yüz sunucusunu GPU'da kurma tarifi (FlashHead)

2026-11-23'te RunPod'da birlikte yaptığımız kurulumun adım adım hali. Amaç: bir dahaki sefere
sahip bu komutları **kendisi** yazabilsin, her adımın ne işe yaradığını bilsin.

## 0. Makineyi açmadan önce

- RunPod'da GPU seç: 24 GB ve üstü bellek (RTX 4090, L40S). Fiyatı ve ülkesini kontrol et
  (Avrupa → Türkiye'ye daha yakın). **Makine kapatılana kadar saat başı ücret işler.**
- Şablon: `Runpod Pytorch 2.8.0` (imaj `runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404`).
  Bu, içinde CUDA (GPU sürücü kütüphanesi) ve Python olan hazır bir Linux makinesi.
- Açılacak port: `8100/http` (yüz sunucusu). RunPod bunu
  `https://<pod-id>-8100.proxy.runpod.net` adresinden internete açar (HTTPS'i RunPod halleder).

## 1. FlashHead'i indir ve ortamını kur

```bash
cd /root
git clone --depth 1 https://github.com/Soul-AILab/SoulX-FlashHead.git   # modelin kodu
cd SoulX-FlashHead
uv venv -p 3.10 .venv            # ayrı Python ortamı (3.10: mediapipe 3.12'yi desteklemiyor)
. .venv/bin/activate

# PyTorch'un CUDA 12.8 sürümü + FlashHead'in paketleri. requirements.txt'teki nvidia-nccl satırı
# xformers ile çakışıyor (yalnızca çoklu GPU için), o yüzden çıkarılıyor:
grep -v '^nvidia-nccl' requirements.txt > /root/req.txt
uv pip install torch==2.7.1 torchvision==0.22.1 -r /root/req.txt \
  --index-url https://download.pytorch.org/whl/cu128 --extra-index-url https://pypi.org/simple \
  --index-strategy unsafe-best-match

# xfuser'in en yeni sürümü torch 2.7.1 ile çalışmıyor (custom_op 'tags' hatası):
uv pip install 'xfuser==0.4.5'
```

## 2. Model ağırlıklarını indir (~15 GB)

```bash
uv pip install 'huggingface_hub[cli]' hf_transfer   # imajda hızlı indirme açık, paketi lazım
python -c "from huggingface_hub import snapshot_download as s; \
  s('Soul-AILab/SoulX-FlashHead-1_3B', local_dir='models/SoulX-FlashHead-1_3B'); \
  s('facebook/wav2vec2-base-960h', local_dir='models/wav2vec2-base-960h')"
```

## 3. Hızlandırıcı: flash-attention

```bash
uv pip install ninja packaging wheel setuptools psutil
uv pip install flash_attn==2.8.0.post2 --no-build-isolation
```

## 4. Modeli kendi örneğiyle dene

```bash
bash inference_script_single_gpu_lite.sh
```
İlk çalıştırmada 1-2 dakika "derleme" olur (`torch.compile`), sonra her 24 karelik paket
L40S'te ~0,2 sn sürer. Sonuç `sample_results/` klasörüne mp4 olarak düşer.

## 5. Bizim yüz sunucusunu kur ve başlat

```bash
# face_server/ klasörünü makineye kopyala (ör. git clone ya da dosya aktarımı), sonra:
uv pip install 'livekit-agents~=1.8.8' 'fastapi>=0.115' 'uvicorn>=0.30' 'python-multipart>=0.0.9'
uv pip install --no-deps -e /root/face_server

export FACE_SERVER_API_KEY=...          # backend/.env'deki ile aynı (en az 16 karakter)
export FACE_GENERATOR=flashhead FLASHHEAD_DIR=/root/SoulX-FlashHead FLASHHEAD_MODEL=lite
export FACE_SERVER_HOST=0.0.0.0 FACE_SERVER_PORT=8100
export FACE_GPUS=all FACE_SESSIONS_PER_GPU=3        # her GPU'da modelin bir kopyası
export FACE_ALLOWED_LIVEKIT_HOSTS=<proje>.livekit.cloud  # sunucu yalnızca bizim LiveKit'e bağlanır
cd /root/face_server && python -m eva_face
```
Kontrol: `curl localhost:8100/health` → `{"status":"ok"}`. Ayrıntı (GPU sayısı, yük, açılışta ölçülen
kare hızı) anahtarla: `curl -H "Authorization: Bearer $FACE_SERVER_API_KEY" localhost:8100/status`.
`bench_fps` 25'in altındaysa bu GPU gerçek zamanı tutmuyor: kullanıcıya test açma.
Birden çok makine: `providers.local.yaml`'da `api_url` bir liste olabilir; dolu sunucu atlanır.

## 6. EVA'yı bu sunucuya bağla (kendi bilgisayarında)

`config/providers.local.yaml`:
```yaml
avatar:
  realtime: { provider: eva_face, api_url: "https://<pod-id>-8100.proxy.runpod.net", timeout_s: 60 }
avatar_enrollment:
  default: { provider: eva_face }
```
LiveKit Cloud adresi (`LIVEKIT_URL`) internetten erişilebilir olmalı; GPU makinesi odaya oradan
katılır. Test bitince ayarı geri al ve **makineyi sil** (RunPod → Pods → Terminate).

## Bilinen uyarılar (zararsız)

- `AttributeError: 'MessageFactory' object has no attribute 'GetPrototype'`: mediapipe ile yeni
  protobuf arasında; yüz kırpma kapalı olduğu için etkisi yok.
- `Frame capture was behind schedule`: kareler geç kalıyor demek. Çıkarsa takılma vardır.

## Sonraki iyileştirme

Bu adımların hepsini bir Docker imajına koymak: makine her şey kurulu açılır (bkz. GECMIS.md).
