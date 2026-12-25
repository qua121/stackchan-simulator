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

### three.js — MIT License
Bundled under `web/static/vendor/` (no runtime CDN).

- Source: https://github.com/mrdoob/three.js
- License: MIT (Copyright the three.js authors)
- Files: `three.module.js`, `OrbitControls.js`, `STLLoader.js`

### M5Stack StackChan — MIT License
The names, descriptions and arguments of the MCP tools in
`src/stackchan_sim/web/m5stack_mcp.py` are taken from the official firmware so that
an LLM sees the same tools. No other source code or assets are included.

- Source: https://github.com/m5stack/StackChan (`firmware/main/hal/hal_mcp.cpp`)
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

These projects were used only as references for behaviour/interface. No source
code or assets from them are included in this repository.

### AI_StackChan2
The AI_StackChan2-compatible HTTP API (`web/compat.py`) is an independent
implementation written to match the publicly observable API behaviour, for
interoperability. No AI_StackChan2 source code is copied.

- Reference: https://github.com/robo8080/AI_StackChan2

### xiaozhi-esp32
The JSON-RPC behaviour of `src/stackchan_sim/web/m5stack_mcp.py` is an independent
implementation written to match the MCP server that the M5Stack StackChan firmware
embeds. No xiaozhi-esp32 source code is copied.

- Reference: https://github.com/78/xiaozhi-esp32

### m5stack-avatar
The browser face rendering (`web/static/js/face_renderer.js`) is an independent
approximation inspired by m5stack-avatar's concepts (expressions, gaze,
lip-sync). No m5stack-avatar source code or image assets are included.

- Reference: https://github.com/meganetaaan/m5stack-avatar

## Python dependencies

All runtime dependencies are under permissive licenses (MIT / BSD / Apache-2.0).
Notable: MuJoCo (Apache-2.0). The only weak-copyleft component is `certifi`
(MPL-2.0, a CA-certificate bundle), which is redistributed unmodified and does
not affect this project's licensing. No GPL/AGPL/SSPL dependencies are present.

Key packages: `fastapi`, `starlette`, `uvicorn`, `httpx`, `numpy`, `pydantic`,
`matplotlib`, `mujoco`, `pillow`, `pyyaml`, `pytest`. For the exact resolved set
and versions, see `pyproject.toml` and `uv.lock`.
