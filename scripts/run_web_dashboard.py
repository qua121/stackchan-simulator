"""Launch the Stack-chan web dashboard (FastAPI + three.js frontend).

    uv run python scripts/run_web_dashboard.py [--host H] [--port P]
        [--profile {report,m5stack,rt,cad}] [--no-browser]

M5Stack 製品版の MCP ツールも /mcp で使えます。
"""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import uvicorn

from stackchan_sim import params
from stackchan_sim.web import m5stack_mcp
from stackchan_sim.web.server import ConnectionManager, create_app
from stackchan_sim.web.simloop import SimLoop


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--profile", default="report", choices=params.MASS_PROFILES,
                    help="起動時の機体構成 (m5stack は M5Stack 製品版)")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"ダッシュボード: {url}")
    print(f"MCP ツール:     {url}{m5stack_mcp.PATH}")

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    manager = ConnectionManager()
    app = create_app(SimLoop(manager.broadcast, profile=args.profile), manager)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
