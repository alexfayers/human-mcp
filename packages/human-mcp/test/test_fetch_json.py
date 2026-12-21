import http.server
import threading
from collections.abc import Iterator
from urllib.error import HTTPError

import pytest

from human_mcp.cli import fetch_json


class Recorder(http.server.BaseHTTPRequestHandler):
    seen: list[str | None] = []

    def do_GET(self) -> None:
        type(self).seen.append(self.headers.get("Authorization"))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args: object) -> None:
        pass


def make_redirector(target: str) -> type[http.server.BaseHTTPRequestHandler]:
    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    return Redirector


@pytest.fixture
def target() -> Iterator[http.server.HTTPServer]:
    Recorder.seen = []
    server = http.server.HTTPServer(("127.0.0.1", 0), Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_fetch_json_refuses_a_redirect_and_sends_no_token_to_its_target(
    target: http.server.HTTPServer,
) -> None:
    destination = f"http://127.0.0.1:{target.server_port}/"
    source = http.server.HTTPServer(("127.0.0.1", 0), make_redirector(destination))
    threading.Thread(target=source.serve_forever, daemon=True).start()
    try:
        with pytest.raises(HTTPError):
            fetch_json(f"http://127.0.0.1:{source.server_port}/", "secret")
    finally:
        source.shutdown()
        source.server_close()
    assert Recorder.seen == []
