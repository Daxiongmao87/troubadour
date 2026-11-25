"""FastAPI app factory: REST, WS chat, desktop proxy, static web/."""
import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .bus import Hub
from .deps import engine, hub
from .desktop import proxy_ws, router as desktop_router
from .routes import router
from .ws import ws_chat

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.setup_logging()
    hub.bind_loop(asyncio.get_running_loop())
    stop = threading.Event()
    cron = threading.Thread(target=engine.cron_loop, args=(stop,),
                            name="tb-cron", daemon=True)
    cron.start()
    if config.PROJECT_ENABLED:
        # gh #72: supervision wakes on its own thread; a tick only
        # launches checks, so one long project never blocks this loop.
        pt = threading.Thread(target=engine.project_loop, args=(stop,),
                              name="tb-projects", daemon=True)
        pt.start()
    if config.SANDBOX_MODE == "always-on":
        # gh #39: one daemon thread, sequential ensure() over accounts.
        threading.Thread(target=engine.warm_start, name="tb-warm",
                         daemon=True).start()
    if config.NIGHTLY_ENABLED:
        from . import nightly as _nightly
        nt = threading.Thread(target=_nightly.nightly_loop,
                             args=(stop,), name="tb-nightly", daemon=True)
        nt.start()
    if config.HEARTBEAT_ENABLED:
        from . import heartbeat as _heartbeat
        ht = threading.Thread(target=_heartbeat.heartbeat_loop,
                              args=(stop,), name="tb-heartbeat",
                              daemon=True)
        ht.start()
    yield
    stop.set()


def create_app() -> FastAPI:
    app = FastAPI(title="Troubadour", lifespan=lifespan)
    app.include_router(router)
    app.include_router(desktop_router)

    @app.websocket("/ws/chat/{chat_id}")
    async def ws_chat_route(ws: WebSocket, chat_id: int):
        await ws_chat(ws, chat_id, hub, engine)

    @app.websocket("/websockify")
    async def ws_desktop_root(ws: WebSocket):
        await proxy_ws(ws)

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.BIND, port=config.PORT)
