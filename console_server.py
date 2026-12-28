"""Loopback-only authenticated HTTP + SSE bridge for the unified WebView2 UI."""

from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import queue
import re
import secrets
import threading
from urllib.parse import parse_qs, urlparse

from panel_data import APP_ROOT
from panel_plugins import PluginError, Registry
from panel_styles import scoped_style

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
}

# Page path -> handler name.
GET_ROUTES = {
    "/api/state": "get_state",
    "/api/guide": "get_guide",
    "/api/pending": "get_pending",
    "/api/agents/accounts": "get_agent_accounts",
}

# Scripts only from this server, and the page may only talk to this server: a plugin's address is never
# called from the page.
CONTENT_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                  "connect-src 'self'; font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")

PLUGIN_DATA = re.compile(r"/api/plugins/([a-z0-9][a-z0-9-]*)/data(/.*)")


def allow_foreground():
    """A plugin's own program sits in the background, where Windows will not let it bring a window forward.
    This process has just received the user's click, so it may pass that right on."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY


class _ThreadedServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    # Connections waiting to be taken. With the 5 that is the default, pages opened in a dozen browsers at once are
    # refused some of their files and come up incomplete.
    request_queue_size = 128


class ConsoleServer:
    """Serve local UI assets and JSON/SSE APIs exclusively on 127.0.0.1."""

    def __init__(self, handlers, app_root=APP_ROOT, plugins=None):
        self.app_root = Path(app_root).resolve()
        self.plugins = plugins or Registry()
        self.handlers = {"plugins_start": lambda payload: self.plugins.start(payload.get("id")), **handlers}
        self.ui_root = (self.app_root / "ui").resolve()
        self.assets_root = (self.app_root / "assets").resolve()
        self.token = secrets.token_urlsafe(24)
        self.cli_token = secrets.token_urlsafe(24)  # written to a file for console_cli.py; good for /api/cli only
        self._lock = threading.Lock()
        self._subscribers = set()
        self._closed = False
        self._server = _ThreadedServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}/"
        self.entry_url = f"{self.origin}?token={self.token}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.5},
                                        name="console-http", daemon=True)
        self._thread.start()

    def _valid_token(self, provided):
        return isinstance(provided, str) and bool(provided) and hmac.compare_digest(provided, self.token)

    def broadcast(self, event, payload):
        message = f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
        with self._lock:
            subscribers = list(self._subscribers)
        for box in subscribers:
            try:
                box.put_nowait(message)
            except queue.Full:
                # Reconnect and resync instead of silently dropping a wake-up.
                with self._lock:
                    self._subscribers.discard(box)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            subscribers = list(self._subscribers)
            self._subscribers.clear()
        for box in subscribers:
            try:
                box.put_nowait(None)
            except queue.Full:
                pass
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass

    def _resolve_static(self, root, rel_path):
        if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
            return None
        candidate = (root / rel_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return None
        if not candidate.is_file() or candidate.suffix.lower() not in MIME_TYPES:
            return None
        return candidate

    def render_index(self, template):
        """Put the pages, styles and scripts of the plugins in use into the page."""
        data = self.plugins.page_data()
        if "page_guide" in self.handlers:
            data["guide"] = self.handlers["page_guide"]()
        pages = sorted(((page, plugin["id"]) for plugin in data["plugins"] for page in plugin["pages"]), key=lambda row: row[0]["order"])
        views = "\n".join(
            f'        <section class="view-pane{" active" if index == 0 else ""}" id="view-{page["id"]}" data-view="{page["id"]}" '
            f'data-plugin="{owner}" aria-label="{escape(page["title"])}"></section>' for index, (page, owner) in enumerate(pages))
        styles = "\n".join(f'  <link rel="stylesheet" href="{escape(url)}">' for p in data["plugins"] for url in p["styles"])
        scripts = "\n".join(f'  <script src="{escape(url)}"></script>' for p in data["plugins"] for url in p["scripts"])
        payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
        for marker, block in (("<!--plugin-styles-->", styles), ("<!--plugin-views-->", views), ("<!--plugin-scripts-->", scripts),
                              ("<!--first-title-->", escape(pages[0][0]["title"]) if pages else ""),
                              ("<!--plugin-data-->", f'  <script type="application/json" id="pluginData">{payload}</script>')):
            template = template.replace(marker, block)
        return template

    def _make_handler(self):
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):
                return

            def _send_bytes(self, status, body, content_type):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", CONTENT_POLICY)
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status, data):
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, body, "application/json; charset=utf-8")

            def _read_json(self):
                raw_len = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_len)
                except ValueError:
                    return None
                if length < 0 or length > 256 * 1024:
                    return None
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    value = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    return None
                return value if isinstance(value, dict) else None

            def _serve_file(self, path, plugin=None):
                try:
                    body = path.read_bytes()
                    if plugin and path.suffix.lower() == ".css":
                        body = scoped_style(plugin, body.decode("utf-8-sig")).encode("utf-8")
                except (OSError, UnicodeError):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                self._send_bytes(HTTPStatus.OK, body, MIME_TYPES[path.suffix.lower()])

            def _check_api_auth(self, query_params=None):
                header_token = self.headers.get("X-Console-Token", "")
                if bridge._valid_token(header_token):
                    return True
                if query_params is not None:
                    values = query_params.get("token", [])
                    if values and bridge._valid_token(values[0]):
                        return True
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return False

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)

                if path in {"/", "/index.html"}:
                    tokens = query.get("token", [])
                    if not (tokens and bridge._valid_token(tokens[0])):
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                        return
                    index_file = bridge._resolve_static(bridge.ui_root, "index.html")
                    if not index_file:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "missing_ui"})
                        return
                    # Loading the page is when folders are read again, so a newly added plugin shows up.
                    (bridge.handlers.get("plugins_scan") or bridge.plugins.scan)()
                    page = bridge.render_index(index_file.read_text(encoding="utf-8"))
                    self._send_bytes(HTTPStatus.OK, page.encode("utf-8"), MIME_TYPES[".html"])
                    return

                if path.startswith("/ui/"):
                    target = bridge._resolve_static(bridge.ui_root, path[4:])
                    if not target:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                        return
                    self._serve_file(target)
                    return

                if path.startswith("/assets/"):
                    target = bridge._resolve_static(bridge.assets_root, path[8:])
                    if not target:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                        return
                    self._serve_file(target)
                    return

                if path.startswith("/plugins/"):
                    ident, _, relative = path[9:].partition("/")
                    target = bridge.plugins.static_file(ident, relative)
                    if not target:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                        return
                    self._serve_file(target, ident)
                    return

                if PLUGIN_DATA.fullmatch(path):
                    if self._check_api_auth():
                        self._proxy("GET", parsed)
                    return

                if path == "/api/plugins":
                    if self._check_api_auth():
                        self._send_json(HTTPStatus.OK, (bridge.handlers.get("plugins_list") or bridge.plugins.describe)())
                    return

                if path in GET_ROUTES:
                    if not self._check_api_auth():
                        return
                    handler = bridge.handlers.get(GET_ROUTES[path])
                    if not handler:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                        return
                    try:
                        result = handler()
                    except Exception:
                        # One data source failing must not look like the whole console failing.
                        self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "读取失败"})
                        return
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/events":
                    if not self._check_api_auth(query):
                        return
                    self._handle_sse()
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def _proxy(self, method, parsed, payload=None):
                """Forward to a plugin's own interface. The plugin's token is added here and never sent back."""
                ident, path = PLUGIN_DATA.fullmatch(parsed.path).groups()
                if bridge.token in self.path:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "接口路径不对"})
                    return
                try:
                    status, raw = bridge.plugins.call_raw(ident, method, path + ("?" + parsed.query if parsed.query else ""), payload)
                except PluginError as err:
                    self._send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": str(err)})
                    return
                self._send_bytes(status if 200 <= status < 600 else HTTPStatus.BAD_GATEWAY,
                                 raw, "application/json; charset=utf-8")
                if method == "POST" and "plugin_posted" in bridge.handlers:
                    bridge.handlers["plugin_posted"](ident)

            def _handle_sse(self):
                box = queue.Queue(maxsize=64)
                with bridge._lock:
                    if bridge._closed:
                        self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "closing"})
                        return
                    bridge._subscribers.add(box)
                try:
                    self.connection.settimeout(10)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while not bridge._closed:
                        with bridge._lock:
                            if box not in bridge._subscribers:
                                break
                        try:
                            chunk = box.get(timeout=30)
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            continue
                        if chunk is None:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    with bridge._lock:
                        bridge._subscribers.discard(box)

            def do_POST(self):
                parsed = urlparse(self.path)
                path = parsed.path
                # Read the (size-limited) body first: an unread one would cut off a refusal or spoil the next request.
                payload = self._read_json()
                if path == "/api/cli":
                    if not hmac.compare_digest(self.headers.get("X-Console-Token", "").encode("utf-8"), bridge.cli_token.encode("utf-8")):
                        self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                        return
                elif not self._check_api_auth():
                    return
                if payload is None:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                    return
                if PLUGIN_DATA.fullmatch(path):
                    allow_foreground()
                    self._proxy("POST", parsed, payload)
                    return

                routes = {
                    "/api/plugins/enable": "plugins_enable",
                    "/api/plugins/start": "plugins_start",
                    "/api/plugins/alerts": "plugins_alerts",
                    "/api/plugins/plan": "plugins_plan",
                    "/api/plugins/apply": "plugins_apply",
                    "/api/plugins/pick": "plugins_pick",
                    "/api/cli": "cli",
                    "/api/plugins/recover": "plugins_recover",
                    "/api/plugins/sources/add": "plugins_source_add",
                    "/api/plugins/sources/remove": "plugins_source_remove",
                    "/api/ready": "on_ready",
                    "/api/theme": "set_theme",
                    "/api/settings/seen": "settings_seen",
                    "/api/guide": "guide_action",
                    "/api/page": "set_page",
                    "/api/agents/open": "open_agent",
                    "/api/copy": "copy_text",
                }
                handler = bridge.handlers.get(routes.get(path))
                if not handler:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                try:
                    result = handler(payload)
                except ValueError as err:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(err), "code": getattr(err, "code", "")})
                    return
                except OSError as err:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(err)})
                    return
                self._send_json(HTTPStatus.OK, result if isinstance(result, dict) else {"ok": True})

        return Handler
