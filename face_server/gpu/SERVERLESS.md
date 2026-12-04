# Yüz + ses sunucusu: RunPod serverless

GPU yalnızca biri görüşme ekranını açınca çalışır, boşta para yazmaz (yalnızca ağ diski).

## Nasıl çalışır
- İmaj (`face_server/Dockerfile`): yalnızca kod + sistem araçları. VPS'te derlenir, Docker Hub'a gönderilir.
- Ağır her şey **ağ diskinde** (`/runpod-volume`): model ağırlıkları, Python ortamları, TensorRT motorları, ses kayıtları.
- İlk açılış (disk boşken): `setup.sh` çalışır, ~20-40 dk. Bu sırada `/ping` 204 döner.
  TensorRT motorları GPU tipine özeldir: endpoint'te **tek GPU tipi** seçilmeli.
- Sonraki açılışlar: model yükleme, birkaç dakika. Frontend görüşme ekranı açılınca
  `POST /voice/warmup` çağırır; GPU "Ara"ya basılmadan ısınır. Backend en çok `warm_wait_s` bekler.
- Görüşme sırasında backend her `keepalive_s` saniyede `GET /status` atar (RunPod worker'ı boşta sanıp kapatmasın).

## İmajı derle (VPS)
```bash
cd ~/EVA && git pull
docker build -t <dockerhub-kullanıcı>/eva-face:latest face_server
docker login && docker push <dockerhub-kullanıcı>/eva-face:latest
```

## RunPod ayarları
1. **Network volume**: ~80 GB, GPU'nun olduğu veri merkezinde (Avrupa, Türkiye'ye yakın olanı).
2. **Serverless → New Endpoint → Load Balancer** (kuyruklu değil), imaj yukarıdaki.
   - GPU: tek tip (ör. RTX 4090 / 24 GB), volume'u bağla.
   - Workers: min 0, max 2. Bir worker aynı anda `FACE_SESSIONS_PER_GPU` (4090'da 2) görüşme
     taşır. İkinci worker'a "bitir" isteği düşerse 404 olur, sorun değil: oturum oda kapanınca
     kendi kapanır. Canlı tutma istekleri de iki worker'a dağılır.
   - Idle timeout: 300 sn · FlashBoot: açık.
   - Ortam: `FACE_SERVER_API_KEY` (backend ile aynı), `FACE_GENERATOR=avtr1` (ya da `ditto`),
     `HF_TOKEN` (AVTR-1 indirmesi), `FACE_ALLOWED_LIVEKIT_HOSTS=.livekit.cloud`, `PORT=8100`, `PORT_HEALTH=8100`.
     `FACE_SESSIONS_PER_GPU=2`, `FACE_VOICE_SPEED` (konuşma temposu, varsayılan 0.92),
     `VOXCPM_STYLE` (varsayılan boş). İmajı yeniden derlemeden değişir.
   - Ses motoru `VOXCPM_BACKEND`: `nano` (varsayılan; Nano-vLLM, ~2 kat hızlı, aynı model) ya da
     `torch` (VoxCPM'in kendi paketi). Nano ilk açılışta ağ diskine bir kez kurulur (~1-3 dk,
     `setup.sh nano`; işaret `.eva_ready_nano`). Kurulum ya da açılış başarısız olursa sunucu
     kendiliğinden `torch` motoruyla açılır (log: "nano voice engine failed"); kurulum hatasında
     `.eva_nano_failed` yazılır, yeniden denemek için silinir. Eski motor, model ve derleme
     önbelleği silinmez. Bellek: `VOXCPM_NANO_GPU_UTIL` (0.75; GPU'nun yüz dahil bu oranına
     kadar), `VOXCPM_NANO_MAX_SEQS` (4). Yüz bellek yetmezliği verirse oran düşürülür.
3. Backend (`server.env`): `RUNPOD_API_KEY` = yalnızca bu endpoint'e yetkili kısıtlı anahtar.
   `config/providers.local.yaml`:
   ```yaml
   avatar:
     realtime: { provider: eva_face, api_url: "https://<ENDPOINT_ID>.api.runpod.ai", warm_wait_s: 240, keepalive_s: 30 }
   tts:
     realtime: { provider: eva_voice, api_url: "https://<ENDPOINT_ID>.api.runpod.ai" }
   ```
   (`tts.preview` ve `voice_enrollment.default` da aynı adres.)

## Ekranda GPU durumu
Görüşme ekranı `GET /voice/gpu`'yu 3 sn'de bir sorar (`ready` / `starting` / `unavailable`).
Backend yük dengeleyiciye `GET /status` atar: 4 sn'de cevap yoksa worker açılıyordur (bu istek
onu uyandırır da). `starting` iken "Ara" düğmesi dönen işaretle bekler. `unavailable` genelde
anahtar sorunudur (`RUNPOD_API_KEY` / `FACE_SERVER_API_KEY`) ya da endpoint'te max worker 0.

## Maliyet
Saniye başı ücret; çalışma + model yükleme + idle timeout faturalanır. Boştayken GPU 0, yalnızca ağ diski.
