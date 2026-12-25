"""実機互換モードで仮想スタックチャンを起動する。

ダッシュボード(既定 :8000) と AI_StackChan2 互換 HTTP API(既定 :80) を、同一の
シミュレーションを共有して同時に起動します。互換APIに送られた /face や /speech は
ダッシュボードの3D/顔表示にそのまま反映されます。

    uv run python scripts/run_device_emulator.py [--host H] [--port P]
        [--dashboard-port P] [--no-idle-motion] [--no-browser]

例(外部アプリからの利用):
    curl "http://127.0.0.1/speech?say=こんにちは"
    curl "http://127.0.0.1/face?expression=1"
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import uvicorn

from stackchan_sim.web import contract
from stackchan_sim.web.compat import create_compat_app
from stackchan_sim.web.server import ConnectionManager, create_app
from stackchan_sim.web.simloop import SimLoop


async def _serve(args: argparse.Namespace) -> None:
    manager = ConnectionManager()
    sim = SimLoop(manager.broadcast)
    if not args.no_idle_motion:
        sim.set_mode(contract.MODE_IDLE)

    # The dashboard app owns the sim's run loop (started in its lifespan); the
    # compat app shares the same sim object and only mutates its state.
    dashboard = create_app(sim=sim, manager=manager)
    compat = create_compat_app(sim)

    dash_server = uvicorn.Server(
        uvicorn.Config(dashboard, host=args.host, port=args.dashboard_port,
                       log_level="info")
    )
    compat_server = uvicorn.Server(
        uvicorn.Config(compat, host=args.host, port=args.port,
                       log_level="warning")
    )
    # Avoid duplicate signal-handler installation across the two servers.
    compat_server.config.install_signal_handlers = False

    await asyncio.gather(dash_server.serve(), compat_server.serve())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=80,
                    help="AI_StackChan2 互換 API のポート (実機は 80)")
    ap.add_argument("--dashboard-port", type=int, default=8000,
                    help="ダッシュボードのポート")
    ap.add_argument("--no-idle-motion", action="store_true",
                    help="待機中の首の動きを止めて起動する (手動モード)")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    dash_url = f"http://{args.host}:{args.dashboard_port}"
    api_url = f"http://{args.host}:{args.port}"
    print(f"ダッシュボード:   {dash_url}")
    print(f"互換API (実機相当): {api_url}  (例: {api_url}/face?expression=1)")

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(dash_url)).start()

    try:
        asyncio.run(_serve(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
