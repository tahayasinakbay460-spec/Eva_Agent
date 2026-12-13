"""Chatterbox'ın iki ağır döngüsünü CUDA graph ile çalıştırır.

Ölçüm (2026-12-13): süreyi GPU değil, Python'un GPU'ya tek tek komut göndermesi belirliyordu
(A10 ile H100 aynı hızda, token ~20 ms, çözücü ~450 ms). CUDA graph, komut dizisini açılışta bir
kez kaydeder; sonra tek komutla oynatır. ``torch.compile`` değildir: derleme yok, kayıt birkaç
saniye sürer ve diskte önbellek gerektirmez. Graph'ın giriş boyutları sabittir, bu yüzden:

- ``TokenLoop`` (T3): Llama katmanları sabit boylu bir KV önbelleğiyle çalışır.
- ``graph_solver`` (S3Gen çözücüsü): girişler bir üst sabit uzunluğa (``BUCKETS``) doldurulur.
  Ağ nedensel ve maskeli olduğu için dolgu sonucu değiştirmez.
"""

from collections.abc import Iterator
from typing import Any

import torch
import torch.nn.functional as F  # noqa: N812

MAX_LEN = 1536
BUCKETS = (384, 512, 640, 768, 896, 1024, 1280)
PENALTY, TEMPERATURE, MIN_P = 1.2, 0.8, 0.05  # resmi ``generate`` varsayılanları


def _rotate(x: torch.Tensor) -> torch.Tensor:
    a, b = x.chunk(2, dim=-1)
    return torch.cat((-b, a), dim=-1)


class TokenLoop:
    def __init__(self, t3: Any, cfg: float) -> None:
        self.t3, self.cfg = t3, cfg
        # Katmanlar yarım duyarlıkta (modelin kendi ayarı da bf16): GPU yükü azalır, yüz modeliyle
        # aynı GPU'yu paylaşırken ses geri kalmaz. Olasılıklar tam duyarlıkta hesaplanır.
        dev, dtype = t3.device, torch.bfloat16
        conf = t3.cfg
        self.heads, self.dim = conf.num_attention_heads, conf.head_dim
        shape = (2, self.heads, MAX_LEN, self.dim)
        with torch.inference_mode():
            self.cache = [
                (
                    torch.zeros(shape, device=dev, dtype=dtype),
                    torch.zeros(shape, device=dev, dtype=dtype),
                )
                for _ in t3.tfmr.layers
            ]
            self.slots = torch.arange(MAX_LEN, device=dev)
            # Konum tablosu tam duyarlıkta hesaplanmalı: katmanlar çevrilmeden önce.
            cos, sin = t3.tfmr.rotary_emb(t3.speech_head.weight, self.slots[None])
            t3.tfmr.to(dtype)
            self.cos, self.sin = cos[0].to(dtype), sin[0].to(dtype)
            self.tok = torch.zeros(1, 1, dtype=torch.long, device=dev)
            self.pos = torch.zeros(1, dtype=torch.long, device=dev)
            self.speech_pos = torch.zeros(1, 1, dtype=torch.long, device=dev)
            self.seen = torch.zeros(1, t3.speech_head.out_features, dtype=torch.bool, device=dev)
            for _ in range(2):
                self._step()
            torch.cuda.synchronize()
            self.graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(self.graph):
                self.probs = self._step()

    def _layers(self, x: torch.Tensor, pos: torch.Tensor) -> torch.Tensor:
        cos, sin = self.cos[pos], self.sin[pos]
        mask = (self.slots[None] <= pos[:, None])[None, None]
        b, n, _ = x.shape
        x = x.to(self.cos.dtype)
        for layer, (keys, values) in zip(self.t3.tfmr.layers, self.cache, strict=True):
            attn = layer.self_attn
            h = layer.input_layernorm(x)
            q, k, v = (
                p(h).view(b, n, self.heads, self.dim).transpose(1, 2)
                for p in (attn.q_proj, attn.k_proj, attn.v_proj)
            )
            q, k = q * cos + _rotate(q) * sin, k * cos + _rotate(k) * sin
            keys.index_copy_(2, pos, k)
            values.index_copy_(2, pos, v)
            out = F.scaled_dot_product_attention(q, keys, values, attn_mask=mask)
            x = x + attn.o_proj(out.transpose(1, 2).reshape(b, n, -1))
            x = x + layer.mlp(layer.post_attention_layernorm(x))
        normed: torch.Tensor = self.t3.tfmr.norm(x)
        return normed

    def _probs(self, hidden: torch.Tensor) -> torch.Tensor:
        logits = self.t3.speech_head(hidden[:, -1].float())
        cond, uncond = logits[:1], logits[1:]
        logits = cond + self.cfg * (cond - uncond)
        logits = torch.where(
            self.seen, torch.where(logits < 0, logits * PENALTY, logits / PENALTY), logits
        )
        probs = torch.softmax(logits / TEMPERATURE, dim=-1)
        return torch.where(probs < MIN_P * probs.amax(-1, keepdim=True), 0.0, probs)

    def _step(self) -> torch.Tensor:
        self.seen.scatter_(1, self.tok, True)
        x = self.t3.speech_emb(self.tok) + self.t3.speech_pos_emb.emb(self.speech_pos)
        return self._probs(self._layers(x.expand(2, -1, -1), self.pos))

    def run(self, embeds: torch.Tensor, limit: int) -> Iterator[int]:
        """``embeds``: koşul + metin + başlangıç token'ı (2, n, dim). Bitişte durur."""
        hp = self.t3.hp
        n = embeds.shape[1]
        limit = min(limit, MAX_LEN - n)
        if limit <= 0:
            raise ValueError("text too long")
        with torch.inference_mode():
            self.seen.zero_()
            self.seen[0, hp.start_speech_token] = True
            probs = self._probs(self._layers(embeds, self.slots[:n]))
        for i in range(limit):
            # inference_mode, yield sırasında açık kalmasın diye her adımda yeniden açılır.
            with torch.inference_mode():
                new = torch.multinomial(probs, num_samples=1)
                token = int(new)
                if token == hp.stop_speech_token:
                    return
                self.tok.copy_(new)
                self.pos.fill_(n + i)
                self.speech_pos.fill_(i + 1)
                if n + i < MAX_LEN:
                    self.graph.replay()
                probs = self.probs
            yield token


def graph_solver(cfm: Any, steps: int) -> None:
    """``cfm.forward``'ı (10 adımlı çözücü) graph'lı hâliyle değiştirir. Gürültü (``noised_mels``)
    dışarıdan ve tam boy verilmelidir; en büyük boydan uzun cümlede eski yol kullanılır."""
    from chatterbox.models.s3gen import decoder

    # Paketin maskesi her adımda GPU'yu bekletip boş satır arıyor; bizde maske hiç boş değil.
    decoder.add_optional_chunk_mask = lambda _xs, masks, *_a, **_k: masks
    plain = cfm.forward
    weight = cfm.estimator.final_proj.weight
    dev, dtype = weight.device, weight.dtype
    graphs: dict[int, tuple[Any, dict[str, torch.Tensor], torch.Tensor]] = {}
    with torch.inference_mode():
        span = torch.linspace(0, 1, steps + 1, device=dev, dtype=dtype)
        if cfm.t_scheduler == "cosine":
            span = 1 - torch.cos(span * 0.5 * torch.pi)
        pool = None
        for size in sorted(BUCKETS, reverse=True):  # büyükten küçüğe: bellek paylaşılır
            inputs = {
                "x": torch.zeros(1, 80, size, device=dev, dtype=dtype),
                "mu": torch.zeros(1, 80, size, device=dev, dtype=dtype),
                "mask": torch.ones(1, 1, size, device=dev, dtype=dtype),
                "spks": torch.zeros(1, 80, device=dev, dtype=dtype),
                "cond": torch.zeros(1, 80, size, device=dev, dtype=dtype),
                # Graph bellek adresini kaydeder: ``span`` burada tutulmazsa silinir ve graph
                # o adresteki rastgele veriyi okur (2026-12-13'te ses bozuluyordu).
                "t_span": span,
            }
            cfm.solve_euler(**inputs)
            torch.cuda.synchronize()
            graph = torch.cuda.CUDAGraph()
            with torch.cuda.graph(graph, pool=pool):
                out = cfm.solve_euler(**inputs)
            pool = pool or graph.pool()
            graphs[size] = (graph, inputs, out)

    def forward(
        mu: torch.Tensor,
        mask: torch.Tensor,
        n_timesteps: int,
        temperature: float = 1.0,
        spks: Any = None,
        cond: Any = None,
        noised_mels: Any = None,
        meanflow: bool = False,
    ) -> tuple[torch.Tensor, None]:
        n = mu.shape[2]
        size = next((s for s in BUCKETS if s >= n), None)
        if size is None or n_timesteps != steps:
            result: tuple[torch.Tensor, None] = plain(
                mu, mask, n_timesteps, temperature, spks, cond, noised_mels, meanflow
            )
            return result
        graph, inputs, out = graphs[size]
        with torch.inference_mode():
            for name, value in (("x", noised_mels), ("mu", mu), ("mask", mask), ("cond", cond)):
                inputs[name].zero_()
                inputs[name][:, :, :n].copy_(value)
            inputs["spks"].copy_(spks)
            graph.replay()
            return out[:, :, :n].clone(), None

    cfm.forward = forward
