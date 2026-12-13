"""FastAPI app factory: REST, WS chat, desktop proxy, static web/."""
import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.responses import FileResponse, JSONResponse

from . import config, errors, work_cycle_engine
from .deps import engine, hub, node_broker, store
from .access_routes import router as access_router
from .account_routes import router as account_router
from .android import router as android_router
from .audio_routes import router as audio_router
from .card_routes import router as card_router
from .extension_routes import router as extension_router
from .desktop import api_router as desktop_api_router, proxy_ws, router as desktop_router
from .feed_routes import router as feed_router
from .event_hooks import router as event_hooks_router
from .file_preview import router as files_router
from .node_releases import router as node_release_router
from .node_routes import router as node_router, ws_node
from .project_routes import router as project_router
from .routes import router
from .sandbox_routes import router as sandbox_router
from .security import SecurityMiddleware
from .static import CACHE_CONTROL, web_app
from .trigger_routes import router as trigger_router
from .update_routes import router as update_router
from .ws import ws_chat

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.setup_logging()
    work_cycle_engine.reconcile_on_boot(store)
    hub.bind_loop(asyncio.get_running_loop())
    node_broker.bind_loop(asyncio.get_running_loop())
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
    from .trigger_runtime import configured
    engine.triggers = configured(engine)
    runtime = engine.triggers
    if runtime:
        refresh = asyncio.create_task(runtime.reconcile())
    try:
        yield
    finally:
        stop.set()
        if runtime:
            refresh.cancel()
            await asyncio.gather(refresh, return_exceptions=True)
            await runtime.close()
            engine.triggers = None


def create_app() -> FastAPI:
    app = FastAPI(title="Troubadour", lifespan=lifespan,
                  telemetry={"tracing": False, "metrics": False, "logs": False})
    errors.install(app)
    app.add_middleware(SecurityMiddleware)
    app.include_router(account_router)
    app.include_router(access_router)
    app.include_router(router)
    app.include_router(sandbox_router)
    app.include_router(feed_router)
    app.include_router(event_hooks_router)
    app.include_router(files_router)
    app.include_router(project_router)
    app.include_router(desktop_api_router)
    app.include_router(desktop_router)
    app.include_router(extension_router)
    app.include_router(android_router)
    app.include_router(audio_router)
    app.include_router(card_router)
    app.include_router(node_router)
    app.include_router(node_release_router)
    app.include_router(update_router)
    app.include_router(trigger_router)

    @app.websocket("/ws/chat/{chat_id}")
    async def ws_chat_route(ws: WebSocket, chat_id: int):
        await ws_chat(ws, chat_id, hub, engine)

    @app.websocket("/ws/nodes")
    async def ws_node_route(ws: WebSocket):
        await ws_node(ws)

    @app.websocket("/websockify")
    async def ws_desktop_root(ws: WebSocket):
        await proxy_ws(ws)

    @app.get("/healthz")
    def healthz():
        """gh #11: liveness for a watchdog or a deploy gate: the process
        answers AND its database does (the static root answers even when the
        store is dead). Unauthenticated, cheap, and says nothing else."""
        try:
            store._conn.execute("SELECT 1").fetchone()
        except Exception:  # noqa: BLE001 - any failure is "not healthy"
            return JSONResponse({"ok": False, "store": "down"}, status_code=503,
                                headers={"Cache-Control": "no-store"})
        return JSONResponse({"ok": True, "store": "ok"},
                            headers={"Cache-Control": "no-store"})

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html",
                            headers={"Cache-Control": CACHE_CONTROL})

    app.mount("/", web_app(WEB_DIR), name="web")
    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.BIND, port=config.PORT)
