"""視線IKデモ: サーボ速度モデルを用いて頭部が移動するターゲットを追従する。

ターゲット点がスタックチャンの前方を周回します。各ステップで解析的な視線IKが
ターゲットを見るためのパン/チルトを求め、:class:`ServoController` がコマンドを
サーボの無負荷速度に制限し、モデルのアクチュエータがトルク制限を強制します。
チルト限界を超えるターゲットはクランプされます。

    uv run python scripts/run_gaze_demo.py            # インタラクティブビューア
    uv run python scripts/run_gaze_demo.py --headless  # 数値による追従サマリ
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from stackchan_sim import controller, ik, params, sim
from stackchan_sim.console import print_safely
from stackchan_sim.robot import StackchanRobot


def target_at(t: float, pivot: np.ndarray) -> np.ndarray:
    """ロボットの前方を周回するターゲット(半径0.4m)。"""
    az = 0.8 * math.sin(0.5 * t)          # 左右にスイープ
    el = 0.5 + 0.4 * math.sin(0.9 * t)    # 上下に揺動
    r = 0.4
    d = np.array([math.cos(el) * math.cos(az),
                  math.cos(el) * math.sin(az),
                  math.sin(el)])
    return pivot + r * d


def main() -> None:
    print_safely()
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--headless", action="store_true",
                    help="ビューアを開かずに数値の追従サマリを出力する")
    ap.add_argument("--servo", default=params.DEFAULT_SERVO, choices=params.SERVOS,
                    help="使用するサーボモデル")
    ap.add_argument("--duration", type=float, default=12.0,
                    help="--headless で動かす時間 (秒。0.01 以上。既定は %(default)s)")
    args = ap.parse_args()
    if not 0.01 <= args.duration < math.inf:
        ap.error(f"--duration は 0.01 以上にしてください: {args.duration}")

    robot = StackchanRobot(servo=args.servo)
    ctrl = controller.ServoController(robot)
    pivot = robot.head_pivot()

    def control(r: StackchanRobot, t: float) -> None:
        tgt = target_at(t, pivot)
        pan, tilt, _ = ik.gaze_ik(tgt, r.head_pivot())
        ctrl.command(pan, tilt)

    if args.headless:
        log = sim.rollout(robot, args.duration, control)
        # 追従誤差: 視線方向と目標方向のなす角をサンプリング
        errs = []
        for i in range(0, len(log["t"]), 50):
            t = log["t"][i]
            tgt = target_at(t, pivot)
            want = tgt - pivot
            want /= np.linalg.norm(want)
            g = ik.gaze_direction(log["pan"][i], log["tilt"][i])
            errs.append(math.degrees(math.acos(np.clip(g @ want, -1, 1))))
        errs = np.array(errs)
        print(f"サーボ={robot.servo_spec.name} 継続時間={args.duration}s")
        print(f"視線追従誤差: 平均 {errs.mean():.2f} deg, 最大 {errs.max():.2f} deg")
        print(f"使用したチルト範囲: {np.degrees(log['tilt']).min():.1f}..{np.degrees(log['tilt']).max():.1f} deg")
        print(f"チルトトルクのピーク |値|: {np.abs(log['tilt_torque']).max()*1000:.1f} mN*m")
    else:
        print("移動するターゲットを追従します。終了するにはビューアのウィンドウを閉じてください。")
        sim.launch_viewer(robot, control)


if __name__ == "__main__":
    main()
