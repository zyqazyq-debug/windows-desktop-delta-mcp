"""A loopback Streamable HTTP MCP service owned by the GUI."""
import ctypes
import socket
import threading
from contextlib import AsyncExitStack, asynccontextmanager

from .recipe_activity import RecipeActivity


HOST = "127.0.0.1"
DEFAULT_PORT = 17867


def http_app(port, allow_actions, documents, page_map=None, recipe_activity=None, *, tasks_only=False,
             paired_key=None):
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from .mcp_server import create_server

    settings = dict(host=HOST, port=port, stateless_http=True, json_response=True,
                    selected_export=documents, page_map=page_map, recipe_activity=recipe_activity)
    servers, routes = [], []

    def endpoint(mount, **flags):
        server = create_server(**flags, **settings)
        servers.append(server)
        app = server.streamable_http_app()
        routes.append(Mount(mount, app=app))
        return app

    if tasks_only or allow_actions:
        active = endpoint("/tasks", tasks_only=True)
    if not tasks_only:
        reader_app = endpoint("/read-only", read_only=True)
        if allow_actions:
            active = endpoint("/")
        else:
            active = reader_app
            routes.append(Mount("/", app=reader_app))
    if paired_key is not None:
        # Same SDK application and session manager, with the exact current permissions.
        routes.insert(0, Mount("/active", app=active))

    @asynccontextmanager
    async def lifespan(_):
        async with AsyncExitStack() as stack:
            for server in servers:
                await stack.enter_async_context(server.session_manager.run())
            yield

    app = Starlette(routes=routes, lifespan=lifespan)
    if paired_key is not None:
        from .pairing import PairedService
        return PairedService(app, paired_key, getattr(recipe_activity, "stop_event", None))
    return app


class LocalService:
    def __init__(self, port, allow_actions=False, documents=None, page_map=None, *, tasks_only=False,
                 paired=False):
        self.port = port
        self.allow_actions = allow_actions and not tasks_only
        self.tasks_only = tasks_only
        self.paired = paired
        self.documents = documents
        self.page_map = page_map
        path = "/tasks/mcp" if tasks_only else "/mcp" if allow_actions else "/read-only/mcp"
        if self.paired:
            path = "/active/mcp"
        self.url = f"http://{HOST}:{port}{path}"
        self.error = None
        self.detail = ""
        self.server = None
        self.stop_requested = threading.Event()
        self.recipe_activity = RecipeActivity(self.stop_requested)
        self.thread = threading.Thread(target=self._run, name="Windows desktop MCP", daemon=True)

    def start(self):
        self.thread.start()

    @property
    def ready(self):
        return (self.thread.is_alive() and not self.stop_requested.is_set()
                and self.server is not None and self.server.started)

    def stop(self):
        self.stop_requested.set()
        if self.server is not None:
            self.server.should_exit = True

    def _run(self):
        ole = ctypes.windll.ole32
        initialized = False
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind((HOST, self.port))
                initialized = ole.CoInitializeEx(None, 0) in (0, 1)
                if not initialized:
                    self.error = "com_error"
                    return
                from uvicorn import Config, Server
                from .mcp_server import reset_observations, warm_native_runtime

                warm_native_runtime()
                reset_observations()
                key = None
                if self.paired:
                    from .pairing import local_key
                    try:
                        key = local_key(create=True)
                    except Exception:
                        self.error = "pairing_error"
                        return
                app = http_app(self.port, self.allow_actions, self.documents, self.page_map, self.recipe_activity,
                               tasks_only=self.tasks_only, paired_key=key)
                config = Config(app, host=HOST, port=self.port,
                                http="h11", ws="none", loop="asyncio", lifespan="on",
                                access_log=False, log_config=None, timeout_graceful_shutdown=3)
                self.server = Server(config)
                if not self.stop_requested.is_set():
                    self.server.run(sockets=[listener])
        except OSError as exc:
            if getattr(exc, "winerror", None) in (10013, 10048):
                self.error = "port_unavailable"
            else:
                self.error, self.detail = "runtime_error", str(exc)
        except (Exception, SystemExit) as exc:
            self.error, self.detail = "runtime_error", f"{type(exc).__name__} · {exc}"
        finally:
            if initialized:
                ole.CoUninitialize()
