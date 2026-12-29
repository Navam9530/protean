"""Application factory and CLI entry point (`protean`)."""

import logging
import socket
import sys
import threading
import webbrowser
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import APIRouter, FastAPI, Request
from fastapi.staticfiles import StaticFiles

from protean import config
from protean.core import instance, network, ports
from protean.core.errors import install_error_handlers
from protean.core.logger import setup_logging
from protean.core.security import install_local_guard
from protean.core.storage import ensure_workspace
from protean.modules.account.router import router as account_router
from protean.modules.chats.router import router as chats_router
from protean.modules.families.drafts_router import router as drafts_router
from protean.modules.families.router import router as families_router
from protean.modules.items.router import router as items_router
from protean.modules.marketplace.router import router as marketplace_router
from protean.modules.models.router import router as models_router
from protean.modules.publish.router import router as publish_router
from protean.providers import clients
from protean.runtime import loop

log = logging.getLogger(__name__)

WEB_DIST = Path(__file__).parent / "web_dist"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    ensure_workspace()
    if config.OPEN_BROWSER:
        threading.Timer(
            0.5, webbrowser.open, args=[f"http://localhost:{config.PORT}"]
        ).start()
    yield
    await loop.shutdown()  # agents stop and say so, then the chats close
    await network.close()
    await clients.close()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Protean",
        description=config.DESCRIPTION,
        version=config.VERSION,
        lifespan=lifespan,
        docs_url=None,  # Swagger/ReDoc load scripts from a CDN; keep openapi.json only
        redoc_url=None,
    )
    install_error_handlers(app)
    install_local_guard(app)

    api = APIRouter(prefix="/api")
    api.include_router(account_router)
    api.include_router(marketplace_router)
    api.include_router(drafts_router)
    api.include_router(families_router)
    api.include_router(publish_router)
    api.include_router(items_router)
    api.include_router(models_router)
    api.include_router(chats_router)
    app.include_router(api)

    if (WEB_DIST / "index.html").exists():  # built UI shipped inside the package
        app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="ui")

        @app.middleware("http")
        async def ui_caching(request: Request, call_next):
            """index.html is not named by its content, so a browser must ask again each time (a 304
            when it is unchanged); without a rule it keeps a copy for a guessed time and keeps
            loading the old build. The files in assets/ are named by their content: keep them."""
            response = await call_next(request)
            path = request.url.path
            if response.status_code < 400 and not path.startswith("/api"):
                response.headers["Cache-Control"] = (
                    "public, max-age=31536000, immutable"
                    if path.startswith("/assets/")
                    else "no-cache"
                )
            return response

    return app


class _Server(uvicorn.Server):
    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # agents first: uvicorn waits for open streams, and theirs end with them
        await loop.shutdown()
        await super().shutdown(sockets)


def server(app: FastAPI) -> uvicorn.Server:
    """How Protean is served."""
    return _Server(
        uvicorn.Config(
            app,
            log_level="warning",
            log_config=None,
            # whatever is still open then (a sign-in waiting for a browser) is cut
            timeout_graceful_shutdown=config.SHUTDOWN_SECONDS,
        )
    )


def main() -> None:
    setup_logging()
    lock = instance.acquire()  # held until the process ends
    if lock is None:
        port = instance.running_port()
        where = f" at http://localhost:{port}" if port else ""
        log.info("Protean is already running%s", where)
        if port and config.OPEN_BROWSER:
            webbrowser.open(f"http://localhost:{port}")
        return

    sock = ports.bind_free()
    if sock is None:
        last = config.PORT + config.PORT_TRIES - 1
        log.error(
            "Ports %s-%s are all in use. Free one, or set PROTEAN_PORT.",
            config.PORT,
            last,
        )
        sys.exit(1)
    config.PORT = sock.getsockname()[1]  # may differ from the default
    instance.publish(lock, config.PORT)
    log.info("Protean is running at http://localhost:%s", config.PORT)
    try:
        server(create_app()).run(sockets=[sock])
    except KeyboardInterrupt:
        log.info("Protean stopped")
