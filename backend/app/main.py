"""FastAPI uygulamasını kuran fabrika (create_app).

Lokalde çalıştırmak için:  uv run uvicorn app.main:app --reload --port 8000
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.billing.catalog import load_plan_catalog
from app.core.config import Settings, get_settings
from app.core.middleware import RequestContextMiddleware
from app.core.ratelimit import MemoryRateLimiter
from app.core.telemetry import setup_telemetry
from app.database import create_engine, create_session_factory
from app.legacy.keys import LegacyConfigError, pepper_from_settings
from app.persona.compiler import PersonaCompiler
from app.providers.registry import ProviderKind, ProviderRegistry, build_registry
from app.routers import (
    account,
    admin,
    admin_panel,
    announcements,
    auth,
    billing,
    biometrics,
    characters,
    chat,
    health,
    legacy,
    media,
    memories,
    personas,
    voice,
)
from app.services import persona_service, social_auth_service
from app.services.chat_service import ChatService
from app.storage.factory import build_encrypted_store, check_storage
from app.worker import handlers, queue  # noqa: F401 - iş işleyicilerini kaydeder
from app.worker.jobs import LEGACY_POSTHUMOUS_SWEEP
from app.worker.runner import WorkerContext, run_forever

log = logging.getLogger("eva")

# Gerçekte hiç e-posta/SMS göndermeyen adaptörler; staging/prod'da kabul edilmez.
DEV_ONLY_MESSAGING = frozenset({"mock", "dev_mailbox"})


async def seed_defaults(app: FastAPI) -> None:
    async with app.state.session_factory() as db:
        await persona_service.ensure_default_eva(db)
        await persona_service.ensure_builtin_characters(db)


async def schedule_background(app: FastAPI) -> None:
    """Periyodik işleri başlatır (yalnızca gerçek açılışta; testler kendisi çağırır)."""
    async with app.state.session_factory() as db:
        # Vefat sonrası Miras taraması (ADR 0011): kendini saatlik yeniden sıraya koyar.
        await queue.enqueue(db, LEGACY_POSTHUMOUS_SWEEP, {}, dedupe_key=LEGACY_POSTHUMOUS_SWEEP)
        await db.commit()


# Staging/prod'da sahte (mock) olamayacak özellikler: kullanıcıya gerçek cevap, ses, görüntü
# ve güvenlik kontrolü bunlarla geliyor.
_REAL_REQUIRED: tuple[tuple[ProviderKind, str], ...] = (
    ("stt", "realtime"),
    ("tts", "realtime"),
    ("avatar", "realtime"),
    ("moderation", "default"),
    ("embedding", "memory"),
    # Sahte ödeme sağlayıcısıyla herkes planı bedavaya açabilirdi.
    ("payment", "default"),
)
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")


def production_problems(settings: Settings, registry: ProviderRegistry) -> list[str]:
    """Canlıya çıkmaya engel ayarlar (boşsa sorun yok). Hepsi birden listelenir ki tek tek
    deneyerek bulmak gerekmesin."""
    problems: list[str] = []
    if registry.provider_name("messaging", "default") in DEV_ONLY_MESSAGING:
        problems.append("a real messaging provider is required outside dev/test")
    if settings.llm_provider_override == "mock" or any(
        registry.llm(feature)[0].name == "mock" for feature in ("chat", "realtime", "background")
    ):
        problems.append("llm must not be mock")
    for kind, feature in _REAL_REQUIRED:
        if registry.provider_name(kind, feature) == "mock":
            problems.append(f"{kind}.{feature} must not be mock")
    if settings.admin_read_messages:
        problems.append("EVA_ADMIN_READ_MESSAGES must be off")
    if settings.webauthn_rp_id in _LOCAL_HOSTS:
        problems.append("EVA_WEBAUTHN_RP_ID must be the real domain")
    for origin in [*settings.cors_origins, *settings.webauthn_origins]:
        if not origin.startswith("https://") or any(h in origin for h in _LOCAL_HOSTS):
            problems.append(f"origin {origin!r} must be an https production origin")
    return problems


def check_production_providers(app: FastAPI) -> None:
    """Staging/prod, sahte adaptörlerle ya da yerel ayarlarla açılmasın diye durdurur."""
    settings: Settings = app.state.settings
    registry: ProviderRegistry = app.state.registry
    if not settings.is_dev:
        problems = production_problems(settings, registry)
        if problems:
            raise RuntimeError("refusing to start: " + "; ".join(problems))
    check_storage(app.state.store)
    if app.state.legacy_pepper is None:
        raise LegacyConfigError("EVA_LEGACY_KEY_PEPPER is required outside dev/test")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=logging.INFO if settings.is_dev else logging.WARNING)
    setup_telemetry(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        check_production_providers(app)
        await seed_defaults(app)
        await schedule_background(app)
        stop = asyncio.Event()
        worker: asyncio.Task[None] | None = None
        if settings.run_worker_inprocess:
            # Geliştirmede ayrı terminal açmamak için işçi API'nin içinde de döner (ADR 0003).
            worker = asyncio.create_task(run_forever(app.state.worker_context, stop))
        log.info("eva api ready", extra={"env": settings.env, "version": __version__})
        yield
        stop.set()
        if worker is not None:
            await worker
        await app.state.engine.dispose()

    app = FastAPI(
        title="EVA API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if settings.is_dev else None,
        redoc_url=None,
    )

    engine = create_engine(settings.database_url)
    registry = build_registry(settings)
    # Planlar dosyası bozuksa uygulama hiç açılmasın (ilk görüşmede değil, şimdi).
    load_plan_catalog(settings.plans_config)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.rate_limiter = MemoryRateLimiter()
    # Google ile giriş (ADR 0016); istemci kimliği yoksa kapalı. Testler sahtesini koyar.
    app.state.google_verifier = (
        social_auth_service.GoogleTokenVerifier(settings.google_client_id)
        if settings.google_client_id
        else None
    )
    app.state.registry = registry
    app.state.store = build_encrypted_store(settings)
    # Miras anahtar özetlerinin biberi; gerçek ortamda yoksa uygulama açılışta durur (ADR 0010).
    try:
        app.state.legacy_pepper = pepper_from_settings(settings)
    except LegacyConfigError:
        app.state.legacy_pepper = None
    app.state.worker_context = WorkerContext(
        session_factory=app.state.session_factory,
        registry=registry,
        settings=settings,
        store=app.state.store,
    )
    app.state.chat_service = ChatService(
        registry=registry, compiler=PersonaCompiler(), settings=settings
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-EVA-CSRF"],
    )
    app.add_middleware(RequestContextMiddleware, hsts=not settings.is_dev)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(personas.router)
    app.include_router(characters.router)
    app.include_router(legacy.router)
    app.include_router(chat.router)
    app.include_router(memories.router)
    app.include_router(voice.router)
    app.include_router(media.router)
    app.include_router(biometrics.router)
    app.include_router(admin.router)
    app.include_router(admin_panel.router)
    app.include_router(announcements.router)
    app.include_router(account.router)
    app.include_router(billing.router)
    return app


app = create_app()
