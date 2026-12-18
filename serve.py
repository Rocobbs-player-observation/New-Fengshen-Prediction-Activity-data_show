"""Run a local dashboard that refreshes the forum snapshot in the background."""

from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from datetime import datetime, timezone, timedelta

from fengshen_poll import collect, save_snapshot

ROOT = Path(__file__).resolve().parent
ACTIVITY_END = datetime(2027, 1, 1, tzinfo=timezone(timedelta(hours=8)))


def update() -> None:
    try:
        snapshot = collect()
        save_snapshot(snapshot, ROOT / "data")
        print(f"Updated: {snapshot['unique_votes']} unique votes / {snapshot['pages_scanned']} pages", flush=True)
    except Exception as exc:
        print(f"Update failed, previous snapshot preserved: {exc}", flush=True)


def refresh_loop(interval: int, stop: threading.Event) -> None:
    while not stop.is_set() and datetime.now(timezone.utc) < ACTIVITY_END.astimezone(timezone.utc):
        update()
        stop.wait(interval)
    if not stop.is_set():
        print('Activity ended; automatic forum updates stopped.', flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the dashboard and refresh public forum data")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=int, default=3600, help="Seconds between full scans (minimum 300)")
    args = parser.parse_args()
    if args.interval < 300:
        parser.error("The minimum scan interval is 300 seconds")
    stop = threading.Event()
    thread = threading.Thread(target=refresh_loop, args=(args.interval, stop), daemon=True)
    thread.start()
    handler = lambda *a, **kw: SimpleHTTPRequestHandler(*a, directory=str(ROOT), **kw)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(f"Open http://127.0.0.1:{args.port}/ (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            server.shutdown()


if __name__ == "__main__":
    main()
