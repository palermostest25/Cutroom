#!/usr/bin/env python3
"""Lightweight native desktop launcher for Cutroom (macOS / Windows / Linux).

Starts the local Cutroom FastAPI server (with Apple VideoToolbox GPU on MacBook or
NVIDIA NVENC on GPU desktops) and opens either a native pywebview window (if installed)
or your default browser directly.
"""
from __future__ import annotations

import importlib.util
import os
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from server import app

HOST = "127.0.0.1"
PORT = int(os.environ.get("CUTROOM_PORT", "8780"))
URL = f"http://{HOST}:{PORT}"


def _run_server() -> None:
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


def _wait_ready(timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{URL}/api/health", timeout=0.5) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.15)


def main() -> None:
    t = threading.Thread(target=_run_server, daemon=True)
    t.start()
    _wait_ready()

    if importlib.util.find_spec("webview") is not None:
        import webview  # type: ignore[import-not-found]

        webview.create_window(
            "Cutroom",
            URL,
            width=1440,
            height=900,
            min_size=(1020, 680),
            background_color="#0f1012",
        )
        webview.start()
    else:
        print(f"Cutroom Studio running at {URL} (Ctrl+C to quit)")
        webbrowser.open(URL)
        try:
            while t.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
