"""Sağlayıcıların ortak HTTP/WebSocket bağlantı yardımcıları (hız, §4.4).

Ölçüm (2026-11-25, Windows laptop): her yeni ``httpx.AsyncClient`` sertifika deposunu yeniden
yükler (~200 ms) ve bunu olay döngüsünü bloklayarak yapar; görüşmede bu süre boyunca ses de
takılır. Üstüne her istek yeni bir TLS el sıkışması (~150-300 ms) öder. Kriz kontrolü her turda
bunu ödüyordu.

- ``ssl_context()``: sertifika deposu süreç başına bir kez yüklenir. Olay döngüsüne bağlı değildir;
  ses ajanı onu ısınmada (görüşme gelmeden) hazırlar.
- ``SharedClient``: sağlayıcı başına tek istemci; bağlantılar açık kalır (keep-alive), sonraki
  istekler el sıkışma ödemez.
"""

import asyncio
import ssl
from functools import lru_cache
from typing import Any

import certifi
import httpx
from websockets.asyncio.client import connect


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


# Bağlantı kapanırken karşı tarafın "kapandı" cevabı en fazla bu kadar beklenir. Kütüphanenin
# varsayılanı 10 sn: kullanıcı EVA'nın sözünü kesince TTS bağlantısı kapanırken bunu bekliyordu,
# yavaş internette LiveKit 5 sn sonra sesi zorla kesiyor ve EVA o süre donuyordu ("speech not
# done in time after interruption", 2026-11-25). Bu oturumların düzgün kapanmasına ihtiyacımız yok.
WS_CLOSE_TIMEOUT_S = 0.5


def ws_connect(url: str, **options: Any) -> connect:
    """``websockets`` bağlantısı, paylaşılan sertifika bağlamıyla (yalnızca ``wss://``)."""
    options.setdefault("close_timeout", WS_CLOSE_TIMEOUT_S)
    return connect(url, ssl=ssl_context() if url.startswith("wss://") else None, **options)


class SharedClient:
    """Bağlantıları açık tutan, sağlayıcı başına tek ``httpx.AsyncClient``.

    İstemcinin bağlantı havuzu ilk kullandığı olay döngüsüne bağlanır. Döngü değişirse (ör.
    testlerde her test kendi döngüsünde) yeni istemci kurulur; eskisi o döngüyle birlikte gider.
    Uygulamada (API ve ses ajanı) süreç başına tek döngü vardır.
    """

    def __init__(self, **options: Any) -> None:
        self._options = options
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def get(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._loop is not loop or self._client.is_closed:
            self._client = httpx.AsyncClient(verify=ssl_context(), **self._options)
            self._loop = loop
        return self._client
