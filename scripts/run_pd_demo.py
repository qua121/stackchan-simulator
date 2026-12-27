"""PDステップ応答デモ: 低ゲインと高ゲインでのチルトのステップ動作。

レポートの観察(3.2節)を再現します。高いPDゲインはサーボをストールトルク
(出力)限界まで駆動し、オーバーシュートや振動を引き起こします。また、頭部が
トップヘビーであるため、その慣性によって過渡トルクが静的トルクを大きく上回ります。

    uv run python scripts/run_pd_demo.py [--servo SCS0009] [--no-show]

プロットを ``artifacts/pd_step_response.png`` に保存します。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from stackchan_sim import controller, params, sim
from stackchan_sim.console import print_safely
from stackchan_sim.robot import StackchanRobot

#: Windows、macOS、Linux によくある日本語フォント
JAPANESE_FONTS = ("Yu Gothic", "Meiryo", "MS Gothic", "Hiragino Sans", "Noto Sans CJK JP",
                  "Noto Sans JP", "IPAexGothic", "IPAPGothic", "IPAGothic", "TakaoPGothic", "VL PGothic")


def run(servo: str, kp: float, kv: float, t_from: float, t_to: float, dur: float):
    robot = StackchanRobot(servo=servo)
    robot.reset(0.0, t_from)
    controller.set_pd_gains(robot, kp=kp, kv=kv)

    def control(r, t):
        r.set_target(0.0, t_to)

    return robot, sim.rollout(robot, dur, control)


def main() -> None:
    print_safely()
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--servo", default=params.DEFAULT_SERVO, choices=params.SERVOS,
                    help="使用するサーボモデル")
    ap.add_argument("--no-show", action="store_true",
                    help="プロットウィンドウを表示せずに画像を保存するだけにする")
    args = ap.parse_args()

    # チルト限界の内側に収まる中間的なステップ(関節のストッパーではなく
    # 応答そのものを観察できるようにする)。
    mid = params.TILT_NEUTRAL
    t_from, t_to = mid - 0.25, mid + 0.25
    stall = params.SERVOS[args.servo].stall_torque_Nm
    dur = 1.5

    runs = {
        "kp=4, kv=0.08 (制動あり)": run(args.servo, 4.0, 0.08, t_from, t_to, dur),
        "kp=120, kv=0 (制動不足)": run(args.servo, 120.0, 0.0, t_from, t_to, dur),
    }

    import matplotlib
    from matplotlib import font_manager
    # 日本語ラベルを豆腐(□)にせず描画するため、入っている日本語フォントを使う。
    installed = {font.name for font in font_manager.fontManager.ttflist}
    fonts = [name for name in JAPANESE_FONTS if name in installed]
    if not fonts:
        print("日本語のフォントが見つからないため、グラフの文字が □ になります。")
    matplotlib.rcParams["font.family"] = [*fonts, "sans-serif"]
    matplotlib.rcParams["axes.unicode_minus"] = False
    if args.no_show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(9, 7), sharex=True)
    for label, (robot, log) in runs.items():
        ax1.plot(log["t"], np.degrees(log["tilt"]), label=label)
        ax2.plot(log["t"], log["tilt_torque"] * 1000, label=label)
    ax1.axhline(np.degrees(t_to), ls="--", c="k", lw=0.8, label="目標値")
    ax1.set_ylabel("チルト角 [deg]")
    ax1.set_title(f"スタックチャン チルトのステップ応答 ({params.SERVOS[args.servo].name})")
    ax1.legend(fontsize=8)
    for s in (stall, -stall):
        ax2.axhline(s * 1000, ls=":", c="r", lw=0.8)
    ax2.text(0.02, stall * 1000, "ストールトルク", color="r", va="bottom", fontsize=8)
    ax2.set_ylabel("チルトトルク [mN*m]")
    ax2.set_xlabel("時間 [s]")
    ax2.legend(fontsize=8)
    fig.tight_layout()

    out = Path("artifacts") / "pd_step_response.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=110)
    print(f"保存しました: {out.resolve()}")

    for label, (robot, log) in runs.items():
        peak = np.abs(log["tilt_torque"]).max() * 1000
        overshoot = np.degrees(log["tilt"]).max() - np.degrees(t_to)
        print(f"{label:20s} トルクのピーク {peak:6.1f} mN*m (ストール {stall*1000:.0f})  "
              f"オーバーシュート {overshoot:+.1f} deg")
    if not args.no_show:
        plt.show()


if __name__ == "__main__":
    main()
