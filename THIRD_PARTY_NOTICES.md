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

## Referenced (NOT bundled) projects

These projects were used only as references for behaviour/interface. No source
code or assets from them are included in this repository.

### AI_StackChan2
The AI_StackChan2-compatible HTTP API (`web/compat.py`) is an independent
implementation written to match the publicly observable API behaviour, for
interoperability. No AI_StackChan2 source code is copied.

- Reference: https://github.com/robo8080/AI_StackChan2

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
