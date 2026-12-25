"""Launch the Stack-chan web dashboard (FastAPI + three.js frontend).

    uv run python scripts/run_web_dashboard.py [--host H] [--port P]
        [--profile {report,m5stack,rt,cad}] [--server-url URL] [--no-browser]

M5Stack 製品版の MCP ツールも /mcp で使えます。--server-url を付けると、製品版の本体として
遠隔操作サーバーに接続します。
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
from stackchan_sim.web.m5stack_remote import RemoteClient
from stackchan_sim.web.server import ConnectionManager, create_app
from stackchan_sim.web.simloop import SimLoop


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--profile", choices=params.MASS_PROFILES,
                    help="起動時の機体構成 (m5stack は M5Stack 製品版。既定は report、"
                         "--server-url を付けたときは m5stack)")
    ap.add_argument("--server-url",
                    help="M5Stack 製品版の本体として接続する遠隔操作サーバー "
                         "(例: http://127.0.0.1:12800)")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"ダッシュボード: {url}")
    print(f"MCP ツール:     {url}{m5stack_mcp.PATH}")

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    manager = ConnectionManager()
    profile = args.profile or ("m5stack" if args.server_url else "report")
    sim = SimLoop(manager.broadcast, profile=profile)
    remote = RemoteClient(sim, args.server_url) if args.server_url else None
    app = create_app(sim, manager, remote)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
