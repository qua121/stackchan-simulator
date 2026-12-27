# Third-Party Notices

This project (Apache License 2.0) includes or depends on the third-party
components listed below. Each component remains under its own license.

## Bundled / derived assets

### rostack-chan — Apache License 2.0
Model skeleton (link transforms, joint axes) and STL meshes are derived from
rostack-chan.

- Source: https://github.com/Ar-Ray-code/rostack-chan
- License: Apache License 2.0 (see `models/stackchan/LICENSE`)
- Derived / redistributed files:
  - `models/stackchan/meshes/feet_SCS0009.stl`
  - `models/stackchan/meshes/bracket_SCS0009_marged.stl`
  - `models/stackchan/meshes/stackchan_shell.stl`
  - `models/stackchan/stackchan.xml`
- Modifications: conversion/positioning for MuJoCo MJCF, adjustment of link
  transforms and joint axes, inertia computed from mesh geometry, integration
  into this simulation model.

### Stack-chan — Apache License 2.0
`models/stackchan/meshes/feet_SCS0009.stl` (taken from rostack-chan) is identical
to `case/case_SCS0009/feet_SCS0009.stl` of the original Stack-chan.

- Source: https://github.com/stack-chan/stack-chan
- Copyright 2021 Shinya Ishikawa
- License: Apache License 2.0 (see `models/stackchan/LICENSE`)

### M5Stack M5_Hardware — MIT License
The shape of the official product (K151): 10 STL files of its body, and the housing
of the CoreS3.

- Source: https://github.com/m5stack/M5_Hardware (`Products/K151_StackChan/Structures/`,
  `Products/K128_CoreS3/Structures/CoreS3.stl`, commit 474c5e4)
- License: MIT
- Files in `models/stackchan/meshes/`: `StackChan-*.stl` (unmodified) and
  `CoreS3-Frame.stl`
- Modifications: `CoreS3-Frame.stl` holds only one part of `CoreS3.stl`, the housing
  without the base and small parts; its triangles are unchanged. How the parts fit
  together (`K151_SHAPE` in `src/stackchan_sim/params.py`) was worked out by this
  project and is not from M5Stack.

  Copyright (c) 2021 M5Stack

  Permission is hereby granted, free of charge, to any person obtaining a copy
  of this software and associated documentation files (the "Software"), to deal
  in the Software without restriction, including without limitation the rights
  to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
  copies of the Software, and to permit persons to whom the Software is
  furnished to do so, subject to the following conditions:

  The above copyright notice and this permission notice shall be included in all
  copies or substantial portions of the Software.

  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
  IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
  AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
  LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
  OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
  SOFTWARE.

### three.js — MIT License
Bundled under `web/static/vendor/` (no runtime CDN).

- Source: https://github.com/mrdoob/three.js
- License: MIT (also in `src/stackchan_sim/web/static/vendor/LICENSE`)
- Files: `three.module.js`, `OrbitControls.js`, `STLLoader.js` (r160)

  Copyright © 2010-2023 three.js authors

  Permission is hereby granted, free of charge, to any person obtaining a copy
  of this software and associated documentation files (the "Software"), to deal
  in the Software without restriction, including without limitation the rights
  to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
  copies of the Software, and to permit persons to whom the Software is
  furnished to do so, subject to the following conditions:

  The above copyright notice and this permission notice shall be included in
  all copies or substantial portions of the Software.

  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
  IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
  AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
  LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
  OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
  THE SOFTWARE.

### M5Stack StackChan — MIT License
The names, descriptions and arguments of the `self.robot` MCP tools in
`src/stackchan_sim/web/m5stack_mcp.py` are taken from the official firmware so that
an LLM sees the same tools.

The following files are written for this project, but use constants and follow the
behaviour of the official firmware and server:

- `src/stackchan_sim/m5stack_avatar.py` and the official product's face in
  `src/stackchan_sim/web/static/js/face_renderer.js` (layout, expressions, blinking,
  breathing, mouth, call screen)
- `src/stackchan_sim/m5stack_motion.py` and `m5stack_animation.py` (head motion and LED
  fades; the latter also follows the behaviour of `smooth_ui_toolkit`,
  https://github.com/Forairaaaaa/smooth_ui_toolkit, MIT) and `M5STACK_LIMITS` in
  `src/stackchan_sim/params.py` (angle limits)
- `src/stackchan_sim/m5stack_reactions.py` (reactions to touch and shaking)
- `src/stackchan_sim/web/reminders.py` (reminders)
- `src/stackchan_sim/web/m5stack_remote.py` (remote control messages)
- `src/stackchan_sim/web/m5stack_agent.py` (face and LED during a conversation)
- `src/stackchan_sim/web/m5stack_setup.py` and `m5stack_wifi.py` (Wi-Fi setup over
  Bluetooth, with its texts on the screen and for errors)
- `src/stackchan_sim/web/m5stack_relay.py` (message routing and notification texts of
  the official server, `server/internal/web_socket/`)

No image, sound or 3D assets from that repository are included.

- Source: https://github.com/m5stack/StackChan (`firmware/main/hal/`,
  `firmware/main/apps/app_avatar/`,
  `firmware/main/stackchan/`)
- License: MIT

  Copyright (c) 2026 M5Stack Technology CO LTD

  Permission is hereby granted, free of charge, to any person obtaining a copy
  of this software and associated documentation files (the "Software"), to deal
  in the Software without restriction, including without limitation the rights
  to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
  copies of the Software, and to permit persons to whom the Software is
  furnished to do so, subject to the following conditions:

  The above copyright notice and this permission notice shall be included in all
  copies or substantial portions of the Software.

  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
  IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
  AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
  LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
  OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
  SOFTWARE.

## Referenced (NOT bundled) projects

These projects were used only as references for behaviour/interface, including by
reading their published source code. No source code or assets from them are included
in this repository.

### AI_StackChan2
The AI_StackChan2-compatible HTTP API (`web/compat.py`) is an independent
implementation written with reference to the published source code, for
interoperability. The idle head motion (`idle.py`) and the conversation flow
(`web/conversation.py`) follow the same firmware. No AI_StackChan2 source code is
copied.

- Reference: https://github.com/robo8080/AI_StackChan2

### AI_StackChan_Ex
The AI_StackChan_Ex-compatible HTTP API (`web/ai_stackchan_ex/`) is an independent
implementation written with reference to the published source code, for
interoperability. It answers with the same short messages, such as the default role.
No AI_StackChan_Ex source code, page or tool description is copied.

- Reference: https://github.com/ronron-gh/AI_StackChan_Ex

### xiaozhi-esp32
The JSON-RPC behaviour and the general tools (all but `self.robot`) of
`src/stackchan_sim/web/m5stack_mcp.py` are an independent implementation written to
match the MCP server that the M5Stack StackChan firmware embeds. The same applies to
the conversation protocol in `src/stackchan_sim/web/m5stack_agent.py`. No xiaozhi-esp32
source code or tool description is copied.

- Reference: https://github.com/78/xiaozhi-esp32

### m5stack-avatar
The browser face rendering (`web/static/js/face_renderer.js`) is written for this
project, but uses the positions, sizes and movements of m5stack-avatar's default face
(expressions with their marks, gaze, blinking, breathing, mouth). No m5stack-avatar source
code or image assets are included.

- Reference: https://github.com/meganetaaan/m5stack-avatar

## Python dependencies

All runtime dependencies are under permissive licenses (MIT / BSD / Apache-2.0).
Notable: MuJoCo (Apache-2.0). The only weak-copyleft component is `certifi`
(MPL-2.0, a CA-certificate bundle), which is redistributed unmodified and does
not affect this project's licensing. No GPL/AGPL/SSPL dependencies are present.

Key packages: `fastapi`, `starlette`, `uvicorn`, `httpx`, `numpy`, `pydantic`,
`matplotlib`, `mujoco`, `pillow`, `pyyaml`, `pytest`. For the exact resolved set
and versions, see `pyproject.toml` and `uv.lock`.
