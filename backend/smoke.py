"""Exercise the built UI and API over a temporary loopback port."""

import re
import socket
import threading
import time

import httpx2
import uvicorn

from booklint.app import app


def main():

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Server failed to start")
                time.sleep(0.05)
            with httpx2.Client(base_url=base, trust_env=False, timeout=10) as client:
                page = client.get("/").raise_for_status().text
                script = re.search(r'src="(/assets/[^"]+\.js)"', page)
                assert script and "BookLint Agent" in page
                assert (
                    b"/api/sessions" in client.get(script[1]).raise_for_status().content
                )
                assert client.get("/dev").status_code == 404
                assert client.get("/api/health").raise_for_status().json() == {
                    "service": "booklint-agent",
                    "status": "ok",
                }
            print("OK: homepage, JS bundle, health API")
        finally:
            server.should_exit = True
            worker.join(timeout=5)


if __name__ == "__main__":
    main()
