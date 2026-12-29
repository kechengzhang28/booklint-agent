import re
import subprocess
import time
from pathlib import Path

import httpx

from .books import ROOT


def docker(*args):
    return subprocess.run(
        ["docker", *args],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf8",
        errors="replace",
    ).stdout.strip()


def compose(folder, *args):
    if not re.fullmatch("[0-9a-f]{16}", folder.name):
        raise ValueError("invalid project")
    return docker("compose", "-f", "compose.yaml", "-p", "ble-" + folder.name, *args)


def prepare(folder):
    compose(folder, "build", "app", "migrate")
    compose(folder, "up", "-d", "--wait", "db")
    compose(folder, "run", "--rm", "--no-deps", "migrate")


def clean_env(folder):
    # Compose down does not consistently remove one-off containers.
    ids = compose(folder, "ps", "--all", "--quiet", "app").splitlines()
    for identifier in ids:
        if not re.fullmatch("[0-9a-f]{12,64}", identifier):
            raise ValueError("Invalid container ID")
        docker("rm", "-f", identifier)
    leftovers = docker(
        "ps",
        "-aq",
        "--filter",
        f"label=com.docker.compose.project=ble-{folder.name}",
        "--filter",
        "label=com.docker.compose.service=app",
    )
    for identifier in leftovers.splitlines():
        docker("rm", "-f", identifier)
    compose(folder, "down", "--volumes", "--remove-orphans", "--rmi", "local")


def start(folder, tenant, level):
    name = "ble-" + folder.name + "-" + tenant
    bootstrap = Path(__file__).with_name("bootstrap.py")
    compose(
        folder,
        "run",
        "--no-deps",
        "-d",
        "--name",
        name,
        "-p",
        "127.0.0.1::8000",
        "-v",
        f"{bootstrap}:/app/bootstrap.py:ro",
        "app",
        "python",
        "/app/bootstrap.py",
        tenant,
        level,
    )
    return connect(name)


def connect(name):
    url = "http://" + docker("port", name, "8000/tcp")
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+", url):
        raise RuntimeError("Expected loopback")
    with httpx.Client(trust_env=False) as client:
        for _ in range(90):
            try:
                if client.get(url + "/api/health").is_success:
                    return url
            except httpx.TransportError:
                pass
            time.sleep(1)
    raise TimeoutError("Service unavailable")
