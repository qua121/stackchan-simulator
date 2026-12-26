"""実機互換モードで仮想スタックチャンを起動する。

ダッシュボード(既定 :8000) と AI_StackChan2 互換 HTTP API(既定 :80) を、同一の
シミュレーションを共有して同時に起動します。互換APIに送られた /face や /speech は
ダッシュボードの3D/顔表示にそのまま反映されます。

    uv run python scripts/run_device_emulator.py [--host H] [--port P]
        [--dashboard-port P] [--profile NAME] [--speed N]
        [--no-idle-motion] [--no-browser]

例(外部アプリからの利用):
    curl "http://127.0.0.1/speech?say=こんにちは"
    curl "http://127.0.0.1/face?expression=1"
"""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from stackchan_sim import params
from stackchan_sim.emulator import Emulator
from stackchan_sim.web import llm


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=80,
                    help="AI_StackChan2 互換 API のポート (実機は 80)")
    ap.add_argument("--dashboard-port", type=int, default=8000,
                    help="ダッシュボードのポート")
    ap.add_argument("--no-idle-motion", action="store_true",
                    help="待機中の首の動きを止めて起動する (手動モード)")
    ap.add_argument("--profile", choices=params.MASS_PROFILES,
                    default=params.DEFAULT_PROFILE,
                    help="機体構成 (m5stack は M5Stack 製品版。既定は %(default)s)")
    ap.add_argument("--speed", type=int, default=1, choices=range(1, 101), metavar="N",
                    help="実際の N 倍の速さで動かす (1〜100。自動テスト用)")
    ap.add_argument("--no-browser", action="store_true",
                    help="ブラウザを開かない (画面のない環境用)")
    args = ap.parse_args()

    emulator = Emulator(
        profile=args.profile,
        idle_motion=not args.no_idle_motion,
        speed=args.speed,
        host=args.host,
        port=args.port,
        dashboard_port=args.dashboard_port,
        chat_backend=llm.from_env(),
    )
    try:
        emulator.start()
    except OSError as exc:
        sys.exit(f"ポートを開けませんでした。--port と --dashboard-port で変更できます: {exc}")
    try:
        api_url = emulator.api_url
        print(f"ダッシュボード:   {emulator.dashboard_url}")
        print(f"互換API (実機相当): {api_url}  (例: {api_url}/face?expression=1)")
        print("終了するには Ctrl+C を押してください", flush=True)
        if not args.no_browser:
            webbrowser.open(emulator.dashboard_url)
        emulator.wait()
        sys.exit("エミュレータが異常終了しました")
    except KeyboardInterrupt:
        pass
    finally:
        emulator.stop()


if __name__ == "__main__":
    main()
