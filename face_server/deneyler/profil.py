"""Chatterbox: graph'lı yol orijinalle aynı mı, adımlar ne kadar sürüyor? (geçici Modal işi)
modal run deneyler/profil.py
"""

import modal
from modal_ses_sunucusu import KOD, ses_imaji

app = modal.App("eva-profil")
imaj = (
    ses_imaji.env({"PYTHONPATH": "/root"})
    .add_local_dir(KOD, remote_path="/root/eva_face", ignore=["__pycache__"])
    .add_local_python_source("modal_ses_sunucusu")
)
METIN = "Geçen hafta anlattığın o sınav vardı ya, nasıl geçti merak ettim doğrusu."


def _olc(ad: str) -> list[str]:
    import time

    import torch
    from chatterbox.models.s3gen.flow_matching import CausalConditionalCFM

    from eva_face.voice_chatterbox import ChatterboxEngine

    t0 = time.perf_counter()
    e = ChatterboxEngine()
    satir = [
        f"{ad}: açılış {time.perf_counter() - t0:.1f} sn,"
        f" bellek {torch.cuda.memory_reserved() / 1e9:.1f} GB"
    ]
    gen = e._default_conds.gen
    for _ in range(2):
        t = time.perf_counter()
        zaman = [(time.perf_counter() - t, tok) for tok in e._tokens(METIN, e._default_conds.t3)]
    toks = [z[1] for z in zaman]
    adim = (zaman[-1][0] - zaman[0][0]) / (len(zaman) - 1) * 1000
    coz = e._decoder(gen)
    sure = []
    for n in (16, 16, 41, 66):
        t = time.perf_counter()
        coz(toks[:n], False)
        sure.append((time.perf_counter() - t) * 1000)
    satir.append(
        f"{ad}: ilk token {zaman[0][0] * 1000:.0f} ms, token {adim:.1f} ms,"
        f" çözücü 16/41/66 {sure[1]:.0f}/{sure[2]:.0f}/{sure[3]:.0f} ms, {len(toks)} token"
    )
    for _ in range(3):
        t = time.perf_counter()
        ilk, boy = None, 0
        for p in e.stream(METIN, None, lambda: False):
            ilk = ilk or time.perf_counter() - t
            boy += len(p)
        top = time.perf_counter() - t
        satir.append(f"{ad}: ilk ses {ilk * 1000:.0f} ms, rtf {top / (boy / 24000):.2f}")

    with torch.inference_mode():
        # Doğruluk 2: aynı gürültüyle graph'lı çözücü = orijinal çözücü
        cfm = e._model.s3gen.flow.decoder
        n = int(gen["prompt_feat"].shape[1]) + 2 * len(toks)
        g = dict(
            token=torch.tensor([toks], device="cuda"),
            token_len=torch.tensor([len(toks)], device="cuda"),
            finalize=True,
            noised_mels=torch.randn(1, 80, n, device="cuda"),
            n_timesteps=e._steps,
            **gen,
        )
        a, _ = e._model.s3gen.flow.inference(**g)
        hizli, cfm.forward = cfm.forward, CausalConditionalCFM.forward.__get__(cfm)
        b, _ = e._model.s3gen.flow.inference(**g)
        cfm.forward = hizli
        satir.append(
            f"{ad}: mel ortalama fark {float((a - b).abs().mean()):.1e},"
            f" en büyük {float((a - b).abs().max()):.1e} (değer aralığı {float(b.std()):.1f})"
        )
    return satir


AYAR = dict(image=imaj, cpu=4, memory=16384, timeout=600, scaledown_window=2)


@app.function(gpu="L40S", **AYAR)
def l40s() -> list[str]:
    return _olc("L40S")


@app.function(gpu="L40S", **AYAR)
def l40s6() -> list[str]:
    import os

    os.environ["CHATTERBOX_CFM_STEPS"] = "6"
    return _olc("L40S 6 adım")


@app.local_entrypoint()
def main() -> None:
    for c in [f.spawn() for f in (l40s, l40s6)]:
        try:
            print("\n".join("SONUC " + s for s in c.get(timeout=400)), flush=True)
        except Exception as exc:
            print("SONUC hata", type(exc).__name__, str(exc)[:300])
