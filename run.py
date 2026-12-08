"""Serve Shamwari on the local network: ``python run.py [--host 0.0.0.0] [--port 5000]``.

Uses waitress (many threads, because every open dashboard holds one for its live
stream); falls back to Flask's threaded server if waitress is not installed.
"""

import argparse

from app import create_app


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="0.0.0.0", help="0.0.0.0 so the ESP32 on the Wi-Fi network can reach it")
    p.add_argument("--port", type=int, default=5000)
    args = p.parse_args()
    app = create_app()
    from app.notify import start_notifier

    start_notifier(app, args.port)  # email alerts, if instance/mail.json switches them on
    try:
        from waitress import serve
    except ImportError:
        app.run(host=args.host, port=args.port, threaded=True)
        return
    print(f"Shamwari on http://{args.host}:{args.port}")
    serve(app, host=args.host, port=args.port, threads=32, channel_timeout=120)


if __name__ == "__main__":
    main()
