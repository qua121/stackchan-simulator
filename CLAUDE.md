# CLAUDE.md

Guidance for working in this repository. Keep it short and high-signal: for each
line ask "would removing this make Claude mistake-prone?" If not, cut it. Detailed
how-to belongs in skills (loaded on demand) or README, not here.

## What this is

An **UNOFFICIAL** MuJoCo dynamics simulator of the Stack-chan 2-DOF (pan/tilt)
robot head, plus a web dashboard and an AI_StackChan2-compatible device emulator.
Default config: CoreS3 + Feetech SCS0009, standard model (187.2 g).

The authoritative source for all physical parameters is the "report"
(`reference/stackchan_physics_param_identification_report.md`) — a **local,
internal document that is NOT distributed** (gitignored). `params.py` keeps
section-level citations to it.

## Environment

- Package manager: **uv** (`.venv`). Run everything via `uv run ...`. Never pip
  into system/anaconda Python.
- Physics engine: **MuJoCo 4.2** (Python wheel; PyBullet was rejected — no
  prebuilt wheel for Py3.12 on Windows).

## Architecture (invariants)

- `params.py` is the **single source of truth** for physical numbers; facts
  (servo specs, official mass, ROM) are kept separate from estimates (per-link
  mass split, kinematics).
- `model.py` generates the MJCF from `params`. `models/stackchan/stackchan.xml`
  is a committed snapshot — **generated, never hand-edited** (a hook enforces
  this; regenerate via the `regenerate-model` skill).
- `robot.py` / `controller.py` / `ik.py` / `sim.py` sit on top. Scripts/tests add
  `src` to `sys.path` (`tests/conftest.py`).
- `emulator.py` runs the whole device in a background thread for other programs;
  `pytest_plugin.py` offers it as the `stackchan` fixture (public API: other projects'
  tests depend on it and on `contract.Status`).
- Web (`web/`): **Python owns all physics/IK/control; the browser only renders.**
  `web/contract.py` is the **single source of truth** for the API/WS interface —
  change it (not ad-hoc strings) when touching the protocol. `web/compat.py` is a
  independent AI_StackChan2-compatible HTTP API and `web/ai_stackchan_ex/` one like its
  successor's, both on `web/device_http.py`; `web/m5stack_mcp.py` serves the official
  product's MCP tools at `/mcp`; `web/m5stack_remote.py` connects to a remote
  control server as that product (`web/m5stack_relay.py` is a local one) and
  `web/m5stack_agent.py` to a conversation server, and `web/m5stack_radio.py` is its
  ESP-NOW and BLE apps over WebSockets (`m5stack_setup.py`: Wi-Fi setup); `web/ai/` holds swappable LLM/TTS/STT
  providers. three.js is vendored (no runtime CDN). UI text is
  written in Japanese; its English lives in `static/js/i18n.js` (tests fail if one is missing).

## Automation map (what lives where)

Prefer these over redoing work by hand. Project config under `.claude/` is shared
(committed); `.claude/settings.local.json` is personal (gitignored).

- **Hooks** (`.claude/hooks/`, deterministic, run automatically):
  - `block_generated.py` (PreToolUse): blocks hand-edits to `stackchan.xml`.
  - `run_tests.py` (PostToolUse): runs `uv run pytest` after editing `src/**`.
  - `artifact_guard.py` (PostToolUse): warns when an artifact-looking file is
    written outside gitignore coverage.
- **Skills** (`.claude/skills/<name>/`, invoke with `/<name>`):
  - `regenerate-model`: regenerate `stackchan.xml` from `params.py`.
  - `verify-dashboard`: launch the emulator + Playwright screenshots to
    `artifacts/` to visually verify the UI / on-monitor face.
  - `oss-release-audit`: pre-publish checks (gitignore/secrets/LICENSE/tests).
  - `add-servo-profile`: add a servo/mass profile to `params.py` + regenerate +
    verify.
- **Subagents** (`.claude/agents/`):
  - `params-auditor`: verifies `params.py` values trace to the report and that
    facts vs estimates stay separated.
  - `contract-checker`: verifies backend/frontend stay consistent with
    `web/contract.py`.
- **Docs**: `README.md` = user-facing detail (run commands, compat-API table,
  face spec, license). `README.en.md` = short English guide (Japanese is the only
  supported language): update it when its options or endpoints change. `reference/…report.md` = physics primary source (internal,
  not distributed).

## Agent operating rules (most important)

- **Plan first for non-trivial work.** Use plan mode for multi-file or uncertain
  changes; do small obvious edits directly.
- **Make changes verifiable, show evidence.** Run `uv run pytest`; for UI/face
  changes use `/verify-dashboard` and report the screenshot. Don't claim success
  without a check.
- **Test first.** For a new feature or a fix, write the test, see it fail for the right
  reason, then make it pass. Asyncio tests run on `tests/virtual_time.py` (never on fixed
  real sleeps); `evaluation/flaky_check.py` before a PR, as each CI failure notifies the owner.
- **Generated/runtime output goes to `artifacts/`** (gitignored). Never hand-edit
  `stackchan.xml` — use `/regenerate-model`.
- **Change API/WS only via `contract.py`** (no ad-hoc message strings). Don't
  reimplement physics/IK/control in JS.
- **Turn repeated work into skills** (one skill = one function). Keep this file
  lean; when a section becomes a *procedure* rather than a *fact*, move it to a
  skill.
- **Primary-source only.** Physical params/specs must trace to the report or an
  official source — don't guess; mark unknowns as unknown.
- **Run via uv** (not anaconda). Keep CLI/UI **Japanese** (English is a reference translation of the dashboard only). Run `/oss-release-audit`
  before publishing; never commit secrets or the internal report.

## Key modeling decisions (gotchas — and why)

- **Inertia from mesh geometry** (`inertiafromgeom`): the report's uniform-density
  method; avoids the suspicious rostack-chan auto-inertials. Keep
  `<mesh inertia="exact">`: MuJoCo's default (`legacy`) overcounts concave meshes
  and misplaces the head's centre of mass.
- **Mass profiles** reuse the rostack-chan CAD distribution (head 43.8%) rescaled
  to the official total: `report`=187.2 g, `rt`=145 g, `cad`=316 g. Per-part
  masses are unknown in primary sources (documented estimate).
- **`m5stack` profile** (official product, K151): own shape (`params.K151_SHAPE`,
  assembled from M5Stack's STLs by mating features), own joint limits plus the
  firmware's spring motion for manual targets (`m5stack_motion.py`). Its device
  yaw is positive to the robot's left, so `pan = -yaw`.
- **Collisions disabled on meshes** (`contype=0`): MuJoCo's convex hulls made the
  concave shell spuriously overlap base/floor and pin tilt. ROM safety comes from
  the report's joint limits, not contact.
- **Gaze convention** (verified by `mj_forward` sweep): head looks along local
  **+z**, `azimuth = -pan`, `elevation = tilt`. IK inverts and clamps.
- **Servo limits**: stall torque via actuator `forcerange`; no-load speed via
  `ServoController` rate-limiting the commanded position.
- **`/face` expression index** (0=neutral,1=happy,2=sleepy,3=doubt,4=sad,5=angry)
  matches AI_StackChan2's handler and **differs from m5stack-avatar's `enum`
  order** — trust the `/face` mapping (`contract.EXPRESSION_BY_INDEX`).
- **Face is rendered on the 3D head's screen** (CanvasTexture child of
  `headGroup`, +z), not a separate panel. Eye-gaze mode is a client-side render
  choice (not synced to the sim).

## Behavior note

Base is fixed to the world, so the head can't fall; static hold torque is small
(~14 mN·m at 85° tilt, grows with tilt). The top-heavy effect is **dynamic**: fast slews / high
PD gains saturate the actuator at the stall limit (~226 mN·m for SCS0009) and, with
low D-gain, oscillate — reproduced by `scripts/run_pd_demo.py`.

## Commands

```sh
uv sync
uv run pytest
uv run python evaluation/compat_check.py          # score vs official firmware (rules: evaluation/規則.md)
uv run python scripts/run_web_dashboard.py         # dashboard (http://127.0.0.1:8000)
uv run python scripts/run_remote_relay.py          # local remote control server (:12800)
uv run python scripts/run_device_emulator.py       # dashboard + AI_StackChan2 API (:80)
uv run python scripts/run_pd_demo.py --no-show     # saves artifacts/pd_step_response.png
uv run python scripts/run_gaze_demo.py --headless
uv run python scripts/run_gui_manual.py            # interactive viewer
```

## Provenance / licensing

STL meshes and the kinematic skeleton come from rostack-chan
(github.com/Ar-Ray-code/rostack-chan, Apache-2.0); see `LICENSE`, `NOTICE`,
`THIRD_PARTY_NOTICES.md`. Project license: Apache-2.0. When primary-source data is
missing, fetch from M5Stack official docs / official or derived repos and record
it in `params.py` with a comment.
