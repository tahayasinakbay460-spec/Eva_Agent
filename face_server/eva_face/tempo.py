"""Konuşma temposu: sesi perdesini bozmadan yavaşlatır / hızlandırır (WSOLA, akışlı).

VoxCPM2'de sayısal hız ayarı yok; metne yazılan tempo tarifi ("biraz yavaş") güvenilir çalışmadı.
WSOLA, sesi kısa pencerelere böler ve pencereleri ``speed`` oranında seyreltip / sıklaştırıp üst
üste bindirir. Her pencere, bir öncekinin doğal devamına en çok benzeyen yerden alınır (çapraz
ilinti), böylece dalga biçimi kopmaz ve tını aynı kalır. ``speed`` 0,9 = %10 daha yavaş.

Akışlıdır: model ses parçası ürettikçe ``push`` çağrılır, ilk çıktı ~30 ms gecikmeyle gelir.
Cümle bitince ``flush`` kalan sesi verir.
"""

import numpy as np

WINDOW_S = 0.030  # pencere: konuşmada ses perdesinin birkaç periyodu
TOLERANCE_S = 0.010  # benzer yer arama payı (en düşük ses perdesinin bir periyodu kadar)


class TimeStretch:
    def __init__(self, sample_rate: int, speed: float) -> None:
        if not 0.5 <= speed <= 2.0:
            raise ValueError("speed must be within 0.5-2.0")
        self.speed = speed
        n = int(sample_rate * WINDOW_S) // 2 * 2
        self._n = n
        self._hop_out = n // 2  # %50 bindirmeli Hann pencereleri toplamda 1 verir
        self._hop_in = self._hop_out * speed
        self._tol = int(sample_rate * TOLERANCE_S)
        # periyodik Hann: yarım adımla toplandığında sabit 1
        self._win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / n)).astype(np.float32)
        self._buf = np.zeros(0, dtype=np.float32)
        self._buf_start = 0  # _buf[0]'ın girişteki mutlak konumu
        self._k = 0  # üretilen pencere sayısı
        self._natural: int | None = None  # önceki pencerenin doğal devamının konumu
        self._tail = np.zeros(self._hop_out, dtype=np.float32)
        self._in_total = 0
        self._out_total = 0

    def push(self, audio: np.ndarray) -> np.ndarray:
        if self.speed == 1.0:
            return audio
        self._buf = np.concatenate([self._buf, audio.astype(np.float32, copy=False)])
        self._in_total += len(audio)
        return self._run(final=False)

    def flush(self) -> np.ndarray:
        if self.speed == 1.0:
            return np.zeros(0, dtype=np.float32)
        # Girişin sonu sessizlikle uzatılır; çıktı tam giriş/speed uzunluğunda kesilir.
        self._buf = np.concatenate(
            [self._buf, np.zeros(self._n + 2 * self._tol + self._hop_out, dtype=np.float32)]
        )
        body = self._run(final=True)
        out = np.concatenate([body, self._tail])
        want = round(self._in_total / self.speed) - (self._out_total - len(body))
        return out[: max(0, want)]

    def _run(self, *, final: bool) -> np.ndarray:
        n, tol, bs = self._n, self._tol, self._buf_start
        end = bs + len(self._buf)
        out: list[np.ndarray] = []
        while True:
            ideal = round(self._k * self._hop_in)
            if final and ideal >= self._in_total:
                break
            lo = max(0, ideal - tol)
            hi = ideal + tol
            if self._natural is None:
                if ideal + n > end:
                    break
                pos = ideal
            else:
                if max(hi, self._natural) + n > end:
                    break
                template = self._buf[self._natural - bs : self._natural - bs + n]
                region = self._buf[lo - bs : hi - bs + n]
                pos = lo + int(np.argmax(np.correlate(region, template, mode="valid")))
            frame = self._buf[pos - bs : pos - bs + n] * self._win
            acc = frame.copy()
            acc[: self._hop_out] += self._tail
            out.append(acc[: self._hop_out])
            self._tail = acc[self._hop_out :]
            self._natural = pos + self._hop_out
            self._k += 1
            # Artık gerekmeyen baş kısım atılır.
            keep_from = min(self._natural, round(self._k * self._hop_in) - tol) - 1
            if keep_from > bs:
                self._buf = self._buf[keep_from - bs :]
                bs = self._buf_start = keep_from
        result = np.concatenate(out) if out else np.zeros(0, dtype=np.float32)
        self._out_total += len(result)
        return result
