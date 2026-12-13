"""Chatterbox Multilingual ses motoru (GPU), akışlı. github.com/resemble-ai/chatterbox (MIT)

Türkçe destekli, 5-10 sn kayıttan klon. Resmi paket cümlenin tamamı bitmeden ses vermez; burada
aynı model parça parça çalıştırılır (2026-12-13):

1. T3 (küçük bir dil modeli) saniyede 25 "ses token'ı" üretir (``_tokens``; resmi
   ``T3.inference`` döngüsünün token token veren hali).
2. Yeterince token birikince S3Gen token'ları mel'e çevirir. Son 3 token'ın meli (ileriye bakma
   payı) henüz kesin değildir, atılır; sonraki parçada yeniden hesaplanır. (Paketin bunun için
   ``finalize=False`` seçeneği var ama bozuk: maskeyi kırpmıyor.) Gürültü cümle boyunca
   sabittir: parçalar aynı sesin devamı olur.
3. HiFT mel'i sese çevirir. Parça sınırında 8 mel karesi (160 ms) üst üste bindirilip yumuşak
   geçiş yapılır (CosyVoice'un akış yöntemi; S3Gen ondan türetilmiş).

``torch.compile`` yok: açılışta derleme beklenmez. İki ağır döngü CUDA graph ile hızlanır
(``eva_face.chatterbox_graph``). Klon sesin
işlenmiş hâli (``conds``) ses başına bir kez hazırlanır ve bellekte saklanır. ``design:`` sesleri
bu modelde yok: modelin kendi varsayılan sesi kullanılır. Her parçaya duyulmayan filigran (Perth)
gömülür.

Paket GitHub'da sabit bir commit'ten kurulur (aşağıdaki yol modelin iç parçalarını kullanıyor).

Ortam değişkenleri: ``CHATTERBOX_LANG`` (``tr``), ``CHATTERBOX_EXAGGERATION`` (0.5),
``CHATTERBOX_CFG`` (0.5), ``CHATTERBOX_FIRST_TOKENS`` (ilk parça, 18 token),
``CHATTERBOX_CHUNK_TOKENS`` (sonraki parçalar, 25 token = 1 sn), ``CHATTERBOX_CFM_STEPS`` (10),
``CHATTERBOX_WARM_DIR`` (açılışta hazırlanacak kayıtların klasörü).
"""

import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger("eva_face.voice")

PROMPT_CACHE_SIZE = 64
LOOKAHEAD = 3  # meli henüz kesinleşmemiş son token'lar
MEL_PER_TOKEN = 2
MEL_SAMPLES = 480  # 24 kHz'de bir mel karesi (20 ms)
OVERLAP_MEL = 8
OVERLAP = OVERLAP_MEL * MEL_SAMPLES


def max_tokens(text: str) -> int:
    """Model bazen susmayı unutur; metnin uzunluğuna göre üst sınır (Türkçe ~2 token/harf)."""
    return min(1000, 75 + 4 * len(text))


class ChunkJoiner:
    """Art arda gelen ses parçalarını üst üste binen kısımda yumuşak geçişle birleştirir.
    Parçanın son ``overlap`` örneği bekletilir, sonraki parçanın başıyla karıştırılır."""

    def __init__(self, overlap: int = OVERLAP) -> None:
        self._n = overlap
        self._fade_in = (0.5 - 0.5 * np.cos(np.pi * (np.arange(overlap) + 0.5) / overlap)).astype(
            np.float32
        )
        self._tail: np.ndarray | None = None

    def push(self, audio: np.ndarray, *, final: bool) -> np.ndarray:
        audio = audio.astype(np.float32, copy=True)
        if self._tail is not None:
            n = min(self._n, len(audio))
            fade = self._fade_in[:n]
            audio[:n] = audio[:n] * fade + self._tail[:n] * (1 - fade)
        if final:
            self._tail = None
            return audio
        self._tail = audio[-self._n :]
        return audio[: -self._n]


class ChatterboxEngine:
    name = "chatterbox"
    reads_style = False  # parantez içindeki ses tarifini anlamaz, okur

    def __init__(self) -> None:
        import torch
        import torchaudio
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS

        self._torch = torch
        self._resample_fn = torchaudio.functional.resample
        self._model = ChatterboxMultilingualTTS.from_pretrained(device="cuda", t3_model="v3")
        self.sample_rate = int(self._model.sr)
        self._lang = os.environ.get("CHATTERBOX_LANG", "tr")
        self._exaggeration = float(os.environ.get("CHATTERBOX_EXAGGERATION", "0.5"))
        self._cfg = float(os.environ.get("CHATTERBOX_CFG", "0.5"))
        self._first = int(os.environ.get("CHATTERBOX_FIRST_TOKENS", "18"))
        self._chunk = int(os.environ.get("CHATTERBOX_CHUNK_TOKENS", "25"))
        self._steps = int(os.environ.get("CHATTERBOX_CFM_STEPS", "10"))
        if self._first <= LOOKAHEAD + OVERLAP_MEL // MEL_PER_TOKEN or self._chunk < 1:
            raise RuntimeError("CHATTERBOX_FIRST_TOKENS must be > 7, CHATTERBOX_CHUNK_TOKENS >= 1")
        self.lock = threading.Lock()
        self._default_conds = self._model.conds
        self._conds: OrderedDict[str, Any] = OrderedDict()
        self._accelerate()
        # İlk cümleler GPU ısınması yüzünden yavaş olur; açılışta üretilir.
        for text in ("Merhaba.", "Merhaba, bugün nasılsın? Seni görmek çok güzel."):
            for _ in self.stream(text, None, lambda: False):
                pass
        # Bir sesin ilk kullanımı ~2,5 sn hazırlık ister; hazır seslerinki açılışta yapılır.
        if folder := os.environ.get("CHATTERBOX_WARM_DIR"):
            with self.lock:
                for sample in sorted(Path(folder).glob("*.wav"))[:PROMPT_CACHE_SIZE]:
                    self._conds_for(str(sample))

    def _accelerate(self) -> None:
        from eva_face.chatterbox_graph import TokenLoop, graph_solver

        self._loop = TokenLoop(self._model.t3, self._cfg)
        graph_solver(self._model.s3gen.flow.decoder, self._steps)

    def forget(self, reference_path: str) -> None:
        with self.lock:
            self._conds.pop(reference_path, None)

    def _conds_for(self, reference_path: str | None) -> Any:
        """Kilit tutulurken çağrılır."""
        if reference_path is None:
            return self._default_conds
        conds = self._conds.get(reference_path)
        if conds is None:
            self._model.prepare_conditionals(reference_path, exaggeration=self._exaggeration)
            conds = self._conds[reference_path] = self._model.conds
            while len(self._conds) > PROMPT_CACHE_SIZE:
                self._conds.popitem(last=False)
        else:
            self._conds.move_to_end(reference_path)
        return conds

    def resample(self, audio: np.ndarray, rate: int) -> np.ndarray:
        if rate == self.sample_rate:
            return audio
        tensor = self._torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))
        out: np.ndarray = self._resample_fn(tensor, self.sample_rate, rate).numpy()
        return out

    def stream(
        self, text: str, reference_path: str | None, cancelled: Callable[[], bool]
    ) -> Iterator[np.ndarray]:
        with self.lock:
            if cancelled():
                return
            conds = self._conds_for(reference_path)
            yield from self._speak(" ".join(text.split()), conds, cancelled)

    def _speak(self, text: str, conds: Any, cancelled: Callable[[], bool]) -> Iterator[np.ndarray]:
        decode = self._decoder(conds.gen)
        joiner = ChunkJoiner()
        tokens: list[int] = []
        # İlk parça kısa, ikincisi daha da kısa (ilki çalıp bitmeden yetişsin), sonrakiler uzun.
        ready, grow = self._first, min(12, self._chunk)
        for token in self._tokens(text, conds.t3):
            if cancelled():
                return
            tokens.append(token)
            if len(tokens) >= ready:
                ready, grow = len(tokens) + grow, self._chunk
                yield self._mark(joiner.push(decode(tokens, False), final=False))
        if not tokens or cancelled():
            return
        audio = joiner.push(decode(tokens, True), final=True)
        # Son token cümle bitiminde üretilen ~40 ms gürültüdür (resmi pakette de atılıyor).
        audio = audio[: max(0, len(audio) - MEL_PER_TOKEN * MEL_SAMPLES)]
        if len(audio):
            yield self._mark(audio)

    def _mark(self, audio: np.ndarray) -> np.ndarray:
        out: np.ndarray = self._model.watermarker.apply_watermark(
            audio, sample_rate=self.sample_rate
        )
        return out.astype(np.float32)

    def _decoder(self, gen: Any) -> Callable[[list[int], bool], np.ndarray]:
        """Token listesini sese çeviren işlev: her çağrıda yalnızca yeni kısmın sesi döner
        (önceki parçayla ``OVERLAP`` örnek üst üste biner)."""
        torch, s3 = self._torch, self._model.s3gen
        prompt = int(gen["prompt_feat"].shape[1])
        noise = torch.randn(1, 80, prompt + MEL_PER_TOKEN * 1000, device=s3.device, dtype=s3.dtype)
        done = 0  # sese çevrilmiş mel karesi
        source: Any = None

        def decode(tokens: list[int], final: bool) -> np.ndarray:
            nonlocal done, source
            frames = MEL_PER_TOKEN * (len(tokens) - (0 if final else LOOKAHEAD))
            with torch.inference_mode():
                # Sınıfın kendi ``flow_inference``'ı dışarıdan gürültü almıyor; akış doğrudan
                # çağrılır.
                mel, _ = s3.flow.inference(
                    token=torch.tensor([tokens], dtype=torch.long, device=s3.device),
                    token_len=torch.tensor([len(tokens)], device=s3.device),
                    finalize=True,
                    noised_mels=noise[:, :, : prompt + MEL_PER_TOKEN * len(tokens)],
                    n_timesteps=self._steps,
                    meanflow=False,
                    **gen,
                )
                start = max(0, done - OVERLAP_MEL)
                wav, src = s3.hift_inference(mel[:, :, start:frames].to(dtype=s3.dtype), source)
                if done == 0:
                    wav[:, : len(s3.trim_fade)] *= s3.trim_fade  # kayıttan sızan ilk ses
                source = src[:, :, -OVERLAP:].clone()
                done = frames
                out: np.ndarray = wav.squeeze(0).float().cpu().numpy()
            return out

        return decode

    def _tokens(self, text: str, t3_cond: Any) -> Iterator[int]:
        """Metni hazırlar (resmi ``generate`` ile aynı), token'ları üretildikçe verir."""
        from chatterbox.mtl_tts import punc_norm

        torch, t3 = self._torch, self._model.t3
        with torch.inference_mode():
            ids = self._model.tokenizer.text_to_tokens(punc_norm(text), language_id=self._lang)
            ids = torch.nn.functional.pad(ids.to(t3.device), (1, 0), value=t3.hp.start_text_token)
            ids = torch.nn.functional.pad(ids, (0, 1), value=t3.hp.stop_text_token).long()
            ids = torch.cat([ids, ids])  # CFG: koşullu + koşulsuz
            bos = torch.full((2, 1), t3.hp.start_speech_token, dtype=torch.long, device=t3.device)
            embeds, _ = t3.prepare_input_embeds(
                t3_cond=t3_cond, text_tokens=ids, speech_tokens=bos, cfg_weight=self._cfg
            )
            step = t3.speech_emb(bos) + t3.speech_pos_emb.get_fixed_embedding(0)
            embeds = torch.cat([embeds, step], dim=1)
        for token in self._loop.run(embeds, max_tokens(text)):
            if token < 6561:  # ses sözlüğü dışındaki özel token'lar çözücüye verilmez
                yield token
