"""Web ダッシュボードを起動する。

    uv run python scripts/run_web_dashboard.py [--host H] [--port P]
        [--profile {report,m5stack,rt,cad}]
        [--server-url URL | --chat-url URL | --chat-config-url URL | --app {espnow,dance,setup}]
        [--espnow-role {receiver,sender}] [--espnow-channel N] [--espnow-id N]
        [--wifi SSID [PASSWORD [FAULT]]]
        [--chat-token TOKEN] [--camera FILE] [--no-browser]
        [--memory-file FILE | --no-memory]

M5Stack 製品版の MCP ツールも /mcp で使えます。--server-url を付けると、製品版の本体として
遠隔操作サーバーに接続します。--chat-url を付けると、画面を押したときに会話サーバー
(xiaozhi の WebSocket) に接続します。--chat-config-url では、その接続先を起動時に設定サーバーへ
問い合わせます。--app を付けると、製品版の無線のアプリを開き、電波の代わりの
WebSocket (/radio/espnow か /radio/ble) で命令を受けます。setup の周りの Wi-Fi は
--wifi で決めます。
"""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from stackchan_sim import params
from stackchan_sim.console import print_safely
from stackchan_sim.web import contract, listening, m5stack_apps, m5stack_mcp, m5stack_radio, m5stack_wifi
from stackchan_sim.web.device_memory import DeviceMemory
from stackchan_sim.web.m5stack_agent import AgentClient
from stackchan_sim.web.m5stack_camera import Camera
from stackchan_sim.web.m5stack_remote import RemoteClient
from stackchan_sim.web.server import ConnectionManager, create_app
from stackchan_sim.web.simloop import SimLoop
from stackchan_sim.web.traffic import public_url


#: Where the robot's settings are kept between runs (not under version control).
MEMORY_FILE = Path(__file__).resolve().parents[1] / "artifacts" / "device_memory.json"


def _wifi_network(
    ap: argparse.ArgumentParser, ssid: str, password: str = "", fault: str | None = None, *more: str
) -> m5stack_wifi.WifiNetwork:
    if more:
        ap.error("--wifi は、名前、パスワード、不具合の順に3つまでです")
    network = m5stack_wifi.WifiNetwork(
        ssid, password, int(fault) if fault and fault.isdecimal() else fault
    )
    if network.fault not in (None, *m5stack_wifi.FAULTS, *m5stack_wifi.REASONS):
        ap.error(f"--wifi の不具合は {'、'.join(m5stack_wifi.FAULTS)} か 1〜255 の番号です: {fault}")
    return network


def _check_address(ap: argparse.ArgumentParser, option: str, url: str | None, *schemes: str) -> None:
    if url is not None and not url.lower().startswith(tuple(f"{s}://" for s in schemes)):
        ap.error(f"{option} は {' か '.join(f'{s}://' for s in schemes)} で始めてください: {public_url(url)}")


def _warn_unused(args: argparse.Namespace, profile: str) -> None:
    """Say which options have no effect in this combination."""
    espnow = (args.espnow_role, args.espnow_channel, args.espnow_id)
    unused = {
        "--wifi は --app setup": args.wifi and args.app != contract.APP_SETUP,
        "--espnow-role、--espnow-channel、--espnow-id は --app espnow":
            espnow != (contract.ESPNOW_RECEIVER, 1, 1) and args.app != contract.APP_ESPNOW,
        "--chat-token は --chat-url か --chat-config-url":
            args.chat_token and not (args.chat_url or args.chat_config_url),
        "--camera は --profile m5stack": args.camera and profile != "m5stack",
    }
    for text, is_unused in unused.items():
        if is_unused:
            print(f"注意: {text} と一緒に使います。今の指定では効きません。")


def main() -> None:
    print_safely()
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--profile", choices=params.MASS_PROFILES,
                    help="起動時の機体構成 (m5stack は M5Stack 製品版。既定は report、"
                         "--server-url、--chat-url、--chat-config-url、--app を付けたときは m5stack)")
    server = ap.add_mutually_exclusive_group()  # the device opens one app at a time
    server.add_argument("--server-url",
                        help="M5Stack 製品版の本体として接続する遠隔操作サーバー "
                             "(例: http://127.0.0.1:12800)")
    server.add_argument("--chat-url",
                        help="M5Stack 製品版の本体として接続する会話サーバー "
                             "(例: ws://127.0.0.1:8000/xiaozhi/v1/)")
    server.add_argument("--chat-config-url",
                        help="会話サーバーの接続先を教える設定サーバー。起動時に、本体と同じ手順で"
                             "問い合わせる (例: http://127.0.0.1:8002/xiaozhi/ota/)")
    server.add_argument("--app", choices=contract.PRODUCT_APPS,
                        help="M5Stack 製品版で開く無線のアプリ "
                             "(espnow は ESP-NOW の遠隔操作、dance は BLE のダンス、"
                             "setup は BLE での Wi-Fi の設定)")
    ap.add_argument("--espnow-role", choices=contract.ESPNOW_ROLES,
                    default=contract.ESPNOW_RECEIVER,
                    help="espnow で受ける側か送る側か (既定は %(default)s)")
    ap.add_argument("--espnow-channel", type=int, default=1, choices=m5stack_radio.CHANNELS,
                    metavar="N", help="espnow のチャンネル (1〜13。既定は %(default)s)")
    ap.add_argument("--espnow-id", type=int, default=1, choices=m5stack_radio.TARGET_IDS,
                    metavar="N", help="espnow の自分の番号。送る側では相手の番号で、0 は全員 "
                                      "(0〜254。既定は %(default)s)")
    ap.add_argument("--wifi", action="append", nargs="+", metavar="VALUE",
                    help="setup で見つかる Wi-Fi。名前、パスワード (ないときは \"\")、不具合の順。"
                         f"不具合は {'、'.join(m5stack_wifi.FAULTS)} か理由の番号 (1〜255)。"
                         "繰り返して指定できる")
    ap.add_argument("--chat-token", default="",
                    help="会話サーバーに送る認証の文字列 (ないときは送らない。"
                         "設定サーバーが文字列を返したら、そちらを使う)")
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
    if args.espnow_role == contract.ESPNOW_RECEIVER and args.espnow_id == 0:
        ap.error("受ける側の --espnow-id は 1〜254 です")
    _check_address(ap, "--server-url", args.server_url, "http", "https", "ws", "wss")
    _check_address(ap, "--chat-url", args.chat_url, "ws", "wss")
    _check_address(ap, "--chat-config-url", args.chat_config_url, "http", "https")
    profile = args.profile or (
        "m5stack" if args.server_url or args.chat_url or args.chat_config_url or args.app else "report"
    )
    _warn_unused(args, profile)
    networks = [_wifi_network(ap, *values) for values in args.wifi or []]
    if args.app == contract.APP_SETUP and not networks:
        networks = [m5stack_wifi.WifiNetwork("stackchan-test", "password")]
        print("つながる Wi-Fi: 名前 stackchan-test、パスワード password")

    try:
        camera = Camera(args.camera)
    except (OSError, ValueError) as exc:
        ap.error(f"--camera の画像を読めません: {exc}")
    try:
        sock = listening.listen(args.host, args.port)
    except OSError as exc:
        sys.exit(f"ポートを開けませんでした。--host と --port を確かめてください: {exc}")
    address = listening.address(args.host, sock.getsockname()[1])
    url = f"http://{address}"
    print(f"ダッシュボード: {url}")
    print(f"MCP ツール:     {url}{m5stack_mcp.PATH}")
    print("終了するには Ctrl+C を押してください", flush=True)

    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    manager = ConnectionManager()
    memory = DeviceMemory(None if args.no_memory else args.memory_file)
    sim = SimLoop(manager.broadcast, profile=profile, memory=memory)
    sim.camera = camera
    remote = RemoteClient(sim, args.server_url) if args.server_url else None
    agent = None
    if args.chat_url or args.chat_config_url:
        agent = AgentClient(sim, args.chat_url or "", args.chat_token, args.chat_config_url or "")
    radio = None
    if args.app:
        radio = m5stack_apps.create_app(sim, args.app, role=args.espnow_role,
                                         channel=args.espnow_channel, robot_id=args.espnow_id,
                                        networks=networks)
        path = contract.ESPNOW_PATH if args.app == contract.APP_ESPNOW else contract.BLE_PATH
        print(f"電波の代わり:   ws://{address}{path}")
    app = create_app(sim, manager, remote, agent=agent, radio=radio)
    listening.run(app, sock, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
