"""A loopback Streamable HTTP MCP service owned by the GUI."""
import ctypes
import socket
import threading


HOST = "127.0.0.1"
DEFAULT_PORT = 17867


class LocalService:
    def __init__(self, port):
        self.port = port
        self.url = f"http://{HOST}:{port}/mcp"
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
                from .mcp_server import create_server, reset_observations, warm_native_runtime

                warm_native_runtime()
                reset_observations()
                mcp = create_server(host=HOST, port=self.port, stateless_http=True, json_response=True)
                config = Config(mcp.streamable_http_app(), host=HOST, port=self.port,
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
