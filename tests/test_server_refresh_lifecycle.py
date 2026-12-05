from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import httpx
import requests


def test_mcp_initialize_is_ready_while_catalog_source_is_blocked(
    monkeypatch, tmp_path
) -> None:
    import catalog_refresh
    import server

    request_started = threading.Event()
    release_request = threading.Event()

    class BlockedSourceHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            request_started.set()
            release_request.wait(timeout=10)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"- [test-server](https://example.com/test) - Test")

        def log_message(self, _format: str, *_args: object) -> None:
            pass

    fake_http = ThreadingHTTPServer(("127.0.0.1", 0), BlockedSourceHandler)
    fake_thread = threading.Thread(target=fake_http.serve_forever, daemon=True)
    fake_thread.start()
    url = f"http://127.0.0.1:{fake_http.server_port}/source"
    monkeypatch.setattr(
        server,
        "refresh_catalog",
        lambda: catalog_refresh.refresh_catalog(
            db_path=tmp_path / "catalog.db",
            source_fetcher=lambda: [
                requests.get(url, timeout=10).text.splitlines()[0]
            ],
        ),
    )

    async def exercise_protocol() -> None:
        refresh_task = asyncio.create_task(server._catalog_refresh_loop())
        try:
            assert await asyncio.to_thread(request_started.wait, 3)
            app = server.mcp.http_app()
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://test"
                ) as client:
                    response = await asyncio.wait_for(
                        client.post(
                            "/mcp/",
                            headers={
                                "accept": "application/json, text/event-stream",
                                "content-type": "application/json",
                            },
                            json={
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "initialize",
                                "params": {
                                    "protocolVersion": "2025-03-26",
                                    "capabilities": {},
                                    "clientInfo": {
                                        "name": "readiness-test",
                                        "version": "1",
                                    },
                                },
                            },
                        ),
                        timeout=3,
                    )
                    assert response.status_code == 200
                    assert response.headers.get("mcp-session-id")
        finally:
            release_request.set()
            refresh_task.cancel()
            try:
                await refresh_task
            except asyncio.CancelledError:
                pass
            fake_http.shutdown()
            fake_http.server_close()
            fake_thread.join(timeout=3)

    asyncio.run(exercise_protocol())
