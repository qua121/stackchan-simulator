# Stack-chan Dynamics Simulator

[日本語 (the full documentation)](README.md)

An **unofficial** simulator of **Stack-chan** (スタックチャン), the palm-sized desktop robot for M5Stack.
It lets you develop and test software for Stack-chan without the robot:

- a MuJoCo model of its two-axis head (pan and tilt), with servo torque and speed limits
- a web dashboard that shows the robot and its face in 3D
- a device emulator that answers the same HTTP requests as AI_StackChan2 or AI_StackChan_Ex
- a model of the official M5Stack product, with its MCP tools, remote control and wireless apps

> **Language support:** Japanese is the only officially supported language. The dashboard,
> command-line help, messages and full documentation are in Japanese. This page is a guide
> that helps English speakers use them. If it differs from the [Japanese README](README.md),
> the Japanese README is correct.

> **This project is unofficial.** It is developed independently of the Stack-chan project and
> its rights holders. Stack-chan was created by [Shishikawa](https://x.com/stack_chan)
> (Shinya Ishikawa): <https://github.com/stack-chan/stack-chan>

## Setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or later.

```sh
git clone https://github.com/qua121/stackchan-simulator.git
cd stackchan-simulator
uv sync
```

## Running it

```sh
# Web dashboard; opens http://127.0.0.1:8000
uv run python scripts/run_web_dashboard.py

# Device emulator: dashboard (:8000) and the AI_StackChan2-compatible API (:80)
uv run python scripts/run_device_emulator.py

# Interactive MuJoCo viewer with pan and tilt sliders
uv run python scripts/run_gui_manual.py

# PD step response; saves artifacts/pd_step_response.png
uv run python scripts/run_pd_demo.py --no-show

# The head follows a moving target; numbers only
uv run python scripts/run_gaze_demo.py --headless

# Tests
uv run pytest
```

On macOS, start the two scripts that open a viewer (`run_gui_manual.py`, and `run_gaze_demo.py` without
`--headless`) with `uv run mjpython` instead of `uv run python`.

Common options (`--help` lists them all, in Japanese):

| Option | Script | Meaning |
|---|---|---|
| `--profile {report,m5stack,rt,cad}` | dashboard, emulator, viewer | Robot: `report` is the standard 187.2 g model (default), `m5stack` the official product, `rt` the 145 g RT version, `cad` the 316 g CAD masses |
| `--firmware {ai-stackchan2,ai-stackchan-ex,ai-stackchan-ex-realtime}` | emulator | Which firmware's API to serve |
| `--port` | dashboard, emulator | Port of the dashboard; for the emulator, port of the device API |
| `--dashboard-port` | emulator | Port of the dashboard |
| `--speed N` | emulator | Run up to N times faster than real time, for automated tests |
| `--like-device` | emulator | Also copy the inconvenient behavior of a real AI_StackChan2, for a last check before using a device |
| `--no-idle-motion` | emulator | Start without the small idle head movements |
| `--camera FILE` | dashboard, emulator | Image that the product's camera sees |
| `--no-browser` | dashboard, emulator | Do not open a browser |
| `--no-memory` | dashboard, emulator | Start from the defaults and keep no settings |

## Dashboard words

Your browser's page translation may help with the longer hints. These are the main words on the screen:

| On screen | English |
|---|---|
| 機体構成 | Robot profile |
| サーボ | Servo |
| 総質量 | Total mass |
| 頭部質量比率 | Head's share of the mass |
| 接続済み | Connected |
| モード切替 | Mode |
| 手動 | Manual: move the head with the sliders |
| 注視 | Gaze: the head follows a target; click in the 3D view to place it |
| 待機 | Idle: the head moves a little now and then |
| 視線（顔の瞳） | Eye movement |
| 追従 | Eyes follow the head |
| サッケード | Random quick eye movements (saccades) |
| 両立 | Both |
| 手動制御 | Manual control |
| パン | Pan (left and right) |
| チルト | Tilt (up and down) |
| 首を手で持つ | Hold the head by hand |
| 音声対話 | Voice conversation |
| 音声を再生 | Play speech |
| マイクで話す | Talk through the microphone |
| 本体の画面 | The device's own screen |
| 独り言 | Monologue: talks by itself from time to time (calls the LLM repeatedly) |
| 首を正面に固定 | Keep the head facing forward |
| 電池残量を話す | Say the battery level |
| 音声合成を失敗させる | Make speech synthesis fail |
| ウェイクワードを登録 | Register a wake word |
| ウェイクワードを話す | Say the wake word |
| 電池残量 | Battery level |
| 充電中 | Charging |
| PDゲイン | PD gains |
| リセット | Reset |
| トルク負荷率 | Torque load (100% is the stall limit) |
| 数値テレメトリ | Telemetry |
| 関節角 | Joint angle |
| 角速度 | Angular velocity |
| 追従誤差 | Gaze error |
| シミュレーション時間 | Simulated time |
| 頭のタッチと振る動作 | Head touch and shaking |
| 本体を振る | Shake the robot |
| 会話サーバーとの会話 | Talk with a conversation server |
| 顔を押す | Press the face |
| 本体の LED | LEDs on the body |
| 通信ログ | Traffic log: requests from your app and the replies |
| 消去 | Clear |
| JSON書き出し | Export as JSON |
| 記録開始 | Start recording |
| 記録停止 | Stop recording |
| 再生 | Play |
| 一時停止 | Pause |
| CSV書き出し | Export as CSV |

The browser's speech output and speech recognition are set to Japanese (`ja-JP`).

## Using it in place of a device

`run_device_emulator.py` serves the HTTP API of [AI_StackChan2](https://github.com/robo8080/AI_StackChan2).
Point your app at it instead of the robot:

```sh
curl "http://127.0.0.1/speech?say=Hello"
curl "http://127.0.0.1/face?expression=1"
```

If port 80 is not available, add `--port 8080` and use `http://127.0.0.1:8080/`.

| Endpoint | Method | Purpose |
|---|---|---|
| `/speech?say=&voice=` | GET | Speak (speech bubble and mouth movement) |
| `/face?expression=0-5` | GET | 0 neutral, 1 happy, 2 sleepy, 3 doubt, 4 sad, 5 angry |
| `/chat?text=&voice=` | GET | Talk with an LLM; without one, your text is echoed |
| `/setting?volume=&speaker=&led=` | GET | Volume, speaker and LED |
| `/role_set`, `/role_get` | POST, GET | The character's role; send it as `Content-Type: text/plain` |
| `/apikey_set` | POST | API keys |

Like the device, it handles one request at a time and makes the next one wait until it has finished
speaking. `/chat` can return these Japanese texts:

| Reply | Meaning |
|---|---|
| `わかりません` ("I don't know") | The LLM call failed |
| `エラーです` ("It's an error") | The LLM's answer was unreadable or too long (over 2000 bytes) |

To connect an OpenAI-compatible LLM, set these variables before starting. Do not end the URL with `/v1`, and
set some key even if your server needs none.

```sh
export STACKCHAN_LLM_BASE_URL="http://localhost:3001"
export STACKCHAN_LLM_API_KEY="..."
export STACKCHAN_LLM_MODEL="gpt-4o-mini"
```

You are responsible for the LLM service's terms and costs. Conversations appear in the traffic log, so
check an exported log before you share it.

`--firmware ai-stackchan-ex` serves the API of [AI_StackChan_Ex](https://github.com/ronron-gh/AI_StackChan_Ex)
instead. See [the Japanese section](README.md#ai_stackchan_ex-の-api-を使う).

## Automated tests of your app

The dashboard's port also serves JSON that a test in any language can read:

| URL | Content |
|---|---|
| `/healthz` | Whether it has started |
| `/api/status.json` | Head angles (degrees), expression, speech, LEDs and reminder |
| `/api/traffic.json` | What your app sent and what it got back |

```sh
uv run python scripts/run_device_emulator.py --no-browser --port 8080 --speed 10
curl "http://127.0.0.1:8080/face?expression=1"
curl "http://127.0.0.1:8000/api/status.json"
```

For Python, add your local clone to your project together with pytest. Each test that uses the `stackchan`
fixture then gets a new virtual robot:

```sh
uv add --dev pytest
uv add --dev --editable ../stackchan-simulator
```

```python
import httpx


def test_greeting(stackchan):
    httpx.get(f"{stackchan.api_url}/speech", params={"say": "Hello"})
    assert stackchan.status().last_speech == "Hello"
```

Without pytest, use `with Emulator() as stackchan:` from `stackchan_sim.emulator`.

## The official M5Stack product

With `--profile m5stack`, the simulator uses the product's shape, joint limits, face and motion. These
parts are described in detail in the Japanese README:

| Feature | How to start it | Japanese section |
|---|---|---|
| MCP tools (head, LEDs, reminders, volume, camera and more) at `http://127.0.0.1:8000/mcp` | `--profile m5stack` | [MCP ツール](README.md#m5stack-製品版の-mcp-ツール) |
| Conversation through your own xiaozhi server | `--chat-url` or `--chat-config-url` | [会話](README.md#m5stack-製品版の会話xiaozhi) |
| Remote control through a server | `--server-url`; `scripts/run_remote_relay.py` is a local server | [遠隔操作](README.md#m5stack-製品版の遠隔操作) |
| ESP-NOW, BLE and Wi-Fi setup, over WebSockets instead of radio | `--app espnow`, `--app dance`, `--app setup` | [無線のアプリ](README.md#m5stack-製品版の無線のアプリesp-now-と-ble) |

All of these options belong to `run_web_dashboard.py`. For example, to use the MCP tools from Claude Code:

```sh
uv run python scripts/run_web_dashboard.py --profile m5stack
claude mcp add --transport http stackchan http://127.0.0.1:8000/mcp
```

In the MCP tools, yaw is positive to the robot's left. The simulator's own `pan_deg` has the opposite sign
(`pan_deg = -yaw`).

## Accuracy

The physical parameters come from an internal report that is not distributed. How the mass is divided
between the base, neck and head is an estimate. The Japanese README lists the known differences from real
devices under each feature (実機と違う点, "differences from the device").

## License and credits

The project is released under the [Apache License 2.0](LICENSE). It includes work by others: part of the
model and meshes from [rostack-chan](https://github.com/Ar-Ray-code/rostack-chan) (Apache-2.0), a mesh of the
original [Stack-chan](https://github.com/stack-chan/stack-chan) (Apache-2.0), meshes from
[M5_Hardware](https://github.com/m5stack/M5_Hardware) (MIT) and three.js (MIT). See [NOTICE](NOTICE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the details, in English.

"スタックチャン" and "stack-chan" are registered trademarks of Shishikawa (Shinya Ishikawa). Other product
names are trademarks of their respective owners.
