"""``uv run python -m eva_face`` — yüz sunucusunu başlatır (varsayılan 127.0.0.1:8100;
GPU makinesinde dışarı açmak için FACE_SERVER_HOST=0.0.0.0)."""

import logging
import os

import uvicorn

from eva_face.api import create_app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(
        create_app(),
        host=os.environ.get("FACE_SERVER_HOST", "127.0.0.1"),
        port=int(os.environ.get("FACE_SERVER_PORT", "8100")),
        log_level="info",
    )


if __name__ == "__main__":
    main()
