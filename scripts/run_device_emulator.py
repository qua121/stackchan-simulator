"""実機互換モードで仮想スタックチャンを起動する。

ダッシュボード(既定 :8000) と、AI_StackChan2 か AI_StackChan_Ex の互換 HTTP API(既定 :80) を、同一の
シミュレーションを共有して同時に起動します。互換APIに送られた /face や /speech は
ダッシュボードの3D/顔表示にそのまま反映されます。

    uv run python scripts/run_device_emulator.py [--host H] [--port P]
        [--dashboard-port P] [--firmware NAME] [--profile NAME] [--speed N]
        [--no-idle-motion] [--like-device] [--camera FILE] [--no-browser]
        [--memory-file FILE | --no-memory]

例(外部アプリからの利用):
    curl "http://127.0.0.1/speech?say=こんにちは"
    curl "http://127.0.0.1/face?expression=1"
"""

from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from stackchan_sim import params
from stackchan_sim.console import print_safely
from stackchan_sim.emulator import FIRMWARES, Emulator
from stackchan_sim.web import ai_stackchan_ex, llm
from stackchan_sim.web.m5stack_camera import Camera


#: Where the robot's settings are kept between runs (not under version control).
MEMORY_FILE = Path(__file__).resolve().parents[1] / "artifacts" / "device_memory.json"


def main() -> None:
    print_safely()
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=80,
                    help="互換 API のポート (実機は 80)")
    ap.add_argument("--dashboard-port", type=int, default=8000,
                    help="ダッシュボードのポート")
    ap.add_argument("--firmware", choices=FIRMWARES, default=FIRMWARES[0],
                    help="互換 API を再現するファームウェア (既定は %(default)s)")
    ap.add_argument("--no-idle-motion", action="store_true",
                    help="待機中の首の動きを止めて起動する (手動モード)")
    ap.add_argument("--like-device", action="store_true",
                    help="不便な動きも AI_StackChan2 の実機に合わせる (役割を一度も設定していないと "
                         "会話に答えない、話す文を吹き出しに出さない、LLM に /apikey_set の鍵を使う、"
                         "声を必ず 3.75 秒録音する)")
    ap.add_argument("--profile", choices=params.MASS_PROFILES,
                    default=params.DEFAULT_PROFILE,
                    help="機体構成 (m5stack は M5Stack 製品版。既定は %(default)s)")
    ap.add_argument("--speed", type=int, default=1, choices=range(1, 101), metavar="N",
                    help="実際の N 倍の速さで動かす (1〜100。自動テスト用)")
    ap.add_argument("--camera", type=Path, metavar="FILE",
                    help="M5Stack 製品版のカメラに写る画像。動いている間に差し替えられる (既定はテスト用の画像)")
    ap.add_argument("--no-browser", action="store_true",
                    help="ブラウザを開かない (画面のない環境用)")
    ap.add_argument("--memory-file", type=Path, default=MEMORY_FILE,
                    help="音量、声、役割、本体の名前を次の起動まで残すファイル "
                         "(既定は artifacts/device_memory.json)")
    ap.add_argument("--no-memory", action="store_true",
                    help="設定を残さず、初期値で起動する")
    args = ap.parse_args()
    try:
        Camera(args.camera)
    except (OSError, ValueError) as exc:
        ap.error(f"--camera の画像を読めません: {exc}")

    if args.camera and args.profile != "m5stack":
        print("注意: --camera は --profile m5stack と一緒に使います。今の指定では効きません。")

    is_ex = args.firmware == "ai-stackchan-ex"
    live_url = os.environ.get("STACKCHAN_LIVE_URL") or None
    if args.firmware == "ai-stackchan-ex-realtime" and live_url is None:
        print("会話サーバーの指定がないので、本体は「Connecting...」のままになります。"
              "環境変数 STACKCHAN_LIVE_URL で指定できます。")
    chat = (llm.from_env(ai_stackchan_ex.DEFAULT_MODEL) if is_ex
            else llm.from_env(needs_key=not args.like_device))
    uses_chat = args.firmware != "ai-stackchan-ex-realtime"
    if uses_chat and chat is None and os.environ.get("STACKCHAN_LLM_BASE_URL"):
        print("注意: STACKCHAN_LLM_API_KEY がないので LLM を使わず、入力をそのまま返します。"
              "鍵の要らないサーバーでも、何か値を入れてください。")
    emulator = Emulator(
        firmware=args.firmware,
        profile=args.profile,
        idle_motion=not args.no_idle_motion,
        speed=args.speed,
        host=args.host,
        port=args.port,
        dashboard_port=args.dashboard_port,
        chat_backend=chat,
        live_url=live_url,
        camera_file=args.camera,
        like_device=args.like_device,
        memory_file=None if args.no_memory else args.memory_file,
    )
    try:
        emulator.start()
    except OSError as exc:
        sys.exit(f"ポートを開けませんでした。--host、--port、--dashboard-port を確かめてください: {exc}")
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
