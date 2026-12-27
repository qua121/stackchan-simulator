"""The picture that the product's camera sees (web/m5stack_camera.py)."""

import asyncio
import base64
import io
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from PIL import Image
from websockets.asyncio.server import serve

from stackchan_sim.emulator import Emulator
from stackchan_sim.web.listening import run_precisely
from stackchan_sim.web.m5stack_camera import Camera, can_show, draw_picture
from stackchan_sim.web.m5stack_remote import DataType, RemoteClient, encode
from stackchan_sim.web.simloop import SimLoop


def _save(path: Path, color: object, size=(640, 480), mode="RGB", **options) -> Path:
    Image.new(mode, size, color).save(path, **options)
    return path


def _take(camera: Camera) -> Image.Image:
    jpeg = camera.take(0.0, 0.0, 0.0)
    assert can_show(jpeg)
    picture = Image.open(io.BytesIO(jpeg))
    assert picture.size == (320, 240)
    return picture


def _is(picture: Image.Image, color: tuple, x: int = 160, y: int = 120) -> bool:
    return all(abs(a - b) < 30 for a, b in zip(picture.getpixel((x, y)), color))


def test_without_a_file_there_is_the_test_picture() -> None:
    assert Camera().take(1.0, 2.0, 3.0, 80) == draw_picture(1.0, 2.0, 3.0, 80)


def test_the_middle_is_shown_upright(tmp_path) -> None:
    tall = Image.new("RGB", (400, 300), "red")  # lies on its side in the file
    tall.paste("blue", (0, 0, 200, 300))
    exif = Image.Exif()
    exif[0x0112] = 6  # to be turned clockwise
    tall.save(tmp_path / "phone.jpg", exif=exif)
    picture = _take(Camera(tmp_path / "phone.jpg"))
    assert _is(picture, (0, 0, 255), y=20) and _is(picture, (255, 0, 0), y=220)
    clear = _save(tmp_path / "clear.png", (0, 0, 0, 0), mode="RGBA")
    assert _is(_take(Camera(clear)), (255, 255, 255))


def test_the_file_can_change_and_a_broken_one_is_passed_over(tmp_path) -> None:
    file = _save(tmp_path / "a.png", "red")
    camera = Camera(file)
    assert _is(_take(camera), (255, 0, 0))
    _save(file, "blue", (800, 600))
    assert _is(_take(camera), (0, 0, 255))
    whole = _save(tmp_path / "b.png", "lime").read_bytes()
    file.write_bytes(whole[: len(whole) // 2])
    assert _is(_take(camera), (0, 0, 255))
    file.unlink()
    assert _is(_take(camera), (0, 0, 255))
    file.write_bytes(whole)
    assert _is(_take(camera), (0, 255, 0))


@pytest.mark.parametrize("script", ["run_web_dashboard.py", "run_device_emulator.py"])
def test_a_wrong_file_is_reported_at_the_start(tmp_path, script) -> None:
    (tmp_path / "x.jpg").write_text("no picture")
    for name in ("x.jpg", "missing.jpg"):
        result = subprocess.run(
            [sys.executable, Path(__file__).parents[1] / "scripts" / script, "--no-browser",
             "--camera", tmp_path / name],
            capture_output=True, encoding="utf-8", timeout=60,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        assert result.returncode == 2
        assert "--camera の画像を読めません" in result.stderr


def test_the_photo_and_the_video_are_the_file(tmp_path) -> None:
    file = _save(tmp_path / "a.png", "red")
    call = {"name": "self.camera.take_photo", "arguments": {"question": "?"}}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
    with Emulator(profile="m5stack", camera_file=str(file)) as stackchan:
        httpx.post(stackchan.mcp_url, json=request, headers={"Accept": "application/json"})
        photo = stackchan._read(lambda: stackchan._sim.preview_message)["image"]
    assert _is(Image.open(io.BytesIO(base64.b64decode(photo.partition(",")[2]))), (255, 0, 0))

    async def scenario() -> bytes:
        sent = asyncio.Queue()

        async def server(ws) -> None:
            await ws.send(encode(DataType.START_CAMERA))
            async for message in ws:
                if message[0] == DataType.JPEG:
                    sent.put_nowait(message)

        async def ignore(_message: dict) -> None:
            pass

        sim = SimLoop(ignore, profile="m5stack")
        sim.camera = Camera(file)
        async with serve(server, "127.0.0.1", 0) as listening:
            port = listening.sockets[0].getsockname()[1]
            task = asyncio.create_task(RemoteClient(sim, f"http://127.0.0.1:{port}").run())
            try:
                return await asyncio.wait_for(sent.get(), 5)
            finally:
                task.cancel()

    assert _is(Image.open(io.BytesIO(run_precisely(scenario())[5:])), (255, 0, 0))


def test_what_cannot_be_read_is_refused(tmp_path, monkeypatch) -> None:
    grey = tmp_path / "grey.png"
    Image.new("I;16", (32, 24), 32768).save(grey)
    for path in (grey, tmp_path):
        with pytest.raises((OSError, ValueError)):
            Camera(path)
    file = _save(tmp_path / "a.png", "red")
    camera = Camera(file)
    _save(file, "blue", (320, 200))

    def fail(*_args, **_options):
        raise RuntimeError("Failed to decode image")  # as for a broken AVIF

    monkeypatch.setattr(Image, "open", fail)
    jpeg = camera.take(0.0, 0.0, 0.0)
    monkeypatch.undo()
    assert _is(Image.open(io.BytesIO(jpeg)), (255, 0, 0))
