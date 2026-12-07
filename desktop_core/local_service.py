"""A loopback Streamable HTTP MCP service owned by the GUI."""
import ctypes
import socket
import threading
from contextlib import AsyncExitStack, asynccontextmanager


HOST = "127.0.0.1"
DEFAULT_PORT = 17867


def http_app(port, allow_actions, documents):
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from .mcp_server import create_server

    settings = dict(host=HOST, port=port, stateless_http=True, json_response=True, selected_export=documents)
    reader = create_server(read_only=True, **settings)
    reader_app = reader.streamable_http_app()
    servers = [reader]
    default_app = reader_app
    if allow_actions:
        operator = create_server(read_only=False, **settings)
        default_app = operator.streamable_http_app()
        servers.append(operator)

    @asynccontextmanager
    async def lifespan(_):
        async with AsyncExitStack() as stack:
            for server in servers:
                await stack.enter_async_context(server.session_manager.run())
            yield

    return Starlette(routes=[Mount("/read-only", app=reader_app), Mount("/", app=default_app)],
                     lifespan=lifespan)


class LocalService:
    def __init__(self, port, allow_actions=False, documents=None):
        self.port = port
        self.allow_actions = allow_actions
        self.documents = documents
        path = "/mcp" if allow_actions else "/read-only/mcp"
        self.url = f"http://{HOST}:{port}{path}"
        self.error = None
        self.detail = ""
        self.server = None
        self.stop_requested = threading.Event()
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
                app = http_app(self.port, self.allow_actions, self.documents)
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
