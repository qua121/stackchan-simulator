"""M5Stack 製品版の遠隔操作を手元で試すための中継サーバーを起動する。

    uv run python scripts/run_remote_relay.py [--host H] [--port P]

アプリと本体の間で命令を中継します。シミュレータを本体としてつなぐには、別の端末で
次を実行します。

    uv run python scripts/run_web_dashboard.py --server-url http://127.0.0.1:12800

認証はありません。--host で外部に公開すると、同じネットワークの誰でも操作できます。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import uvicorn

from stackchan_sim.web import m5stack_relay


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=m5stack_relay.PORT)
    args = ap.parse_args()

    base = f"ws://{args.host}:{args.port}{m5stack_relay.PATH}"
    print(f"本体の接続先:   {base}?deviceType=StackChan")
    print(f"アプリの接続先: {base}?deviceType=App&deviceId=好きな名前")

    # Like the official server, use the protocol's own heartbeat only.
    uvicorn.run(
        m5stack_relay.create_app(),
        host=args.host,
        port=args.port,
        ws_ping_interval=None,
    )


if __name__ == "__main__":
    main()
