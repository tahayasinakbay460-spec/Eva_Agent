"""Model yarışması: aynı fotoğraf + aynı ses -> her yüz modeliyle bir video + hız ölçümü.

GPU makinesinde, modelin kendi Python ortamıyla çalıştırılır (bkz. run.sh):

    # 1) Test sesi (VoxCPM2, Türkçe) — bir kez:
    python compare.py speech --text "Merhaba..." --out /runpod-volume/compare/speech.wav
    # 2) Her model için video:
    python compare.py render --model avtr1 --image foto.jpg --audio speech.wav \
        --out /runpod-volume/compare/avtr1.mp4

Video şu sırayla: 2 sn dinleme (sessizlik), konuşma, 2 sn dinleme. Ses videoya eklenir.
Çıktının sonunda "gerçek zaman katsayısı" yazar: 1'den büyükse model canlı yetişiyor.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np

SAMPLE_RATE = 16_000
FPS = 25
SAMPLES_PER_FRAME = SAMPLE_RATE // FPS


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise RuntimeError("ffmpeg not found")
    return exe


def speech(text: str, out: str) -> None:
    from eva_face.voice import load_engine

    engine = load_engine("voxcpm2")
    parts = list(engine.stream(text, None, lambda: False))
    audio = engine.resample(np.concatenate(parts), SAMPLE_RATE)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    print(f"speech: {len(pcm) / SAMPLE_RATE:.1f} s -> {out}")


def _read_wav16k(path: str) -> np.ndarray:
    # Her biçim ffmpeg ile 16 kHz mono'ya çevrilir.
    raw = subprocess.run(  # noqa: S603 - sabit argümanlar, kabuk yok
        [_ffmpeg(), "-v", "error", "-i", path, "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
        check=True,
        capture_output=True,
    ).stdout
    return np.frombuffer(raw, dtype="<i2").copy()


def render(model_name: str, image_path: str, audio_path: str, out: str) -> None:
    from PIL import Image

    from eva_face.generators import load_model

    pcm = _read_wav16k(audio_path)
    t0 = time.perf_counter()
    model = load_model(model_name, isolate=False)
    print(f"{model_name}: model loaded in {time.perf_counter() - t0:.1f} s")
    stream = model.open(Image.open(image_path).convert("RGB"))

    silence = np.zeros(2 * SAMPLE_RATE, dtype=np.int16)
    frames = []
    # Dinleme: modelin sessizlikten ürettiği hareket (yoksa sabit kare).
    frames += stream.push_audio(silence) + stream.flush()
    lead = len(frames)
    # Konuşma: gerçek görüşmedeki gibi 40 ms'lik parçalar halinde; hız burada ölçülür.
    t1 = time.perf_counter()
    for i in range(0, len(pcm), SAMPLES_PER_FRAME * 5):
        frames += stream.push_audio(pcm[i : i + SAMPLES_PER_FRAME * 5])
    frames += stream.flush()
    speak_s = time.perf_counter() - t1
    speak_frames = len(frames) - lead
    frames += stream.push_audio(silence) + stream.flush()
    stream.close()

    audio_s = len(pcm) / SAMPLE_RATE
    rtf = audio_s / speak_s if speak_s > 0 else 0.0
    print(
        f"{model_name}: {speak_frames} frames for {audio_s:.1f} s audio in {speak_s:.1f} s "
        f"-> {speak_frames / speak_s:.1f} fps, realtime factor {rtf:.2f} (>=1 = canlı yetişir)"
    )

    h, w = frames[0].shape[:2]
    # Ses: baştaki ve sondaki sessizlikle hizalı.
    full = np.concatenate([np.zeros(lead * SAMPLES_PER_FRAME, np.int16), pcm])
    # Sonda da sessizlik: ses videodan kısa kalırsa -shortest ffmpeg'i erken durdurur.
    pad = len(frames) * SAMPLES_PER_FRAME - len(full)
    if pad > 0:
        full = np.concatenate([full, np.zeros(pad, np.int16)])
    # Önce yerel diske yaz (ağ diskine doğrudan yazarken ffmpeg kopuyordu), sonra taşı.
    tmp_dir = tempfile.mkdtemp(prefix="eva_compare_")
    tmp_wav = os.path.join(tmp_dir, "audio.wav")
    tmp_mp4 = os.path.join(tmp_dir, "video.mp4")
    with wave.open(tmp_wav, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(full.tobytes())
    proc = subprocess.Popen(  # noqa: S603 - sabit argümanlar, kabuk yok
        [
            _ffmpeg(),
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgba",
            "-s",
            f"{w}x{h}",
            "-r",
            str(FPS),
            "-i",
            "-",
            "-i",
            tmp_wav,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-shortest",
            tmp_mp4,
        ],
        stdin=subprocess.PIPE,
    )
    assert proc.stdin is not None
    for f in frames:
        proc.stdin.write(np.ascontiguousarray(f).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed")
    shutil.move(tmp_mp4, out)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    print(f"{model_name}: video -> {out} ({len(frames)} frames, {w}x{h})")


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("speech")
    s.add_argument("--text", required=True)
    s.add_argument("--out", required=True)
    r = sub.add_parser("render")
    r.add_argument("--model", required=True)
    r.add_argument("--image", required=True)
    r.add_argument("--audio", required=True)
    r.add_argument("--out", required=True)
    a = p.parse_args()
    if a.cmd == "speech":
        speech(a.text, a.out)
    else:
        render(a.model, a.image, a.audio, a.out)


if __name__ == "__main__":
    sys.exit(main())
