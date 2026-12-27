"""手動操作デモ: パン/チルトのスライダー付きインタラクティブビューアを開く。

MuJoCoビューアの「Control」パネルには各アクチュエータ(パン、チルト)ごとの
スライダーが表示されます。スライダーを動かすと、レポートの可動範囲内で
頭部の姿勢を変更できます。

    uv run python scripts/run_gui_manual.py [--profile report|m5stack|rt|cad] [--servo SCS0009|...]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from stackchan_sim import params, sim
from stackchan_sim.console import print_safely
from stackchan_sim.robot import StackchanRobot


def main() -> None:
    print_safely()
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--profile", default=params.DEFAULT_PROFILE, choices=params.MASS_PROFILES,
                    help="質量プロファイル")
    ap.add_argument("--servo", default=params.DEFAULT_SERVO, choices=params.SERVOS,
                    help="使用するサーボモデル")
    args = ap.parse_args()

    robot = StackchanRobot(args.profile, args.servo)
    mp = params.MASS_PROFILES[args.profile]
    print(f"プロファイル={args.profile} 総重量={mp.total*1000:.1f}g 頭部比率={mp.head_fraction*100:.1f}% "
          f"サーボ={robot.servo_spec.name}")
    print("ビューアの「Control」パネルのスライダーでパン/チルトを操作してください。")
    sim.launch_viewer(robot)


if __name__ == "__main__":
    main()
