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
from virtual_time import run

from stackchan_sim.emulator import Emulator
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

    assert _is(Image.open(io.BytesIO(run(scenario())[5:])), (255, 0, 0))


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


def _jpeg(size=(320, 240), **options) -> bytes:
    data = io.BytesIO()
    Image.new("RGB", size, "red").save(data, options.pop("format", "JPEG"), **options)
    return data.getvalue()


def test_the_device_shows_only_whole_baseline_jpegs_of_some_size() -> None:
    assert can_show(_jpeg()) and can_show(_jpeg((2000, 2000)))
    noise = io.BytesIO()
    Image.effect_noise((320, 240), 90).convert("RGB").save(noise, "JPEG")
    assert can_show(noise.getvalue())
    for bad in (
        b"", b"x" * 99, _jpeg(format="PNG"), _jpeg(progressive=True), _jpeg((2000, 2001)),
        noise.getvalue()[:2000],
    ):
        assert not can_show(bad)


def test_the_test_picture_shows_bars_the_angles_and_a_mark_that_moves() -> None:
    def pixels(t: float, yaw: float = 0, pitch: float = 0) -> Image.Image:
        return Image.open(io.BytesIO(draw_picture(t, yaw, pitch, 95))).convert("RGB")

    first = pixels(1.0)
    assert first.size == (320, 240)
    for i, color in enumerate(((192,) * 3, (192, 192, 0), (0, 192, 192), (0, 192, 0),
                               (192, 0, 192), (192, 0, 0), (0, 0, 192))):
        x = int(320 * (i + 0.5) / 7)
        assert _is(first, color, x, 10) and _is(first, color, x, 150)
        assert _is(first, (32, 32, 32), x, 166)
    for t, x in ((1.0, 40), (7.5, 300), (9.0, 40), (100.0, 160)):
        assert _is(pixels(t), (255,) * 3, x, 230)
        assert _is(pixels(t), (32,) * 3, (x + 20) % 320, 230)
    other, third = pixels(1.0, yaw=40), pixels(1.0, pitch=40)
    assert len({picture.crop((0, 170, 320, 222)).tobytes() for picture in (first, other, third)}) == 3


def test_a_picture_is_read_again_only_after_a_change(tmp_path, monkeypatch) -> None:
    file = _save(tmp_path / "a.png", "red")
    camera = Camera(file)
    read = []
    original = Image.open

    def note(path, *args, **options):
        read.append(path)
        return original(path, *args, **options)

    monkeypatch.setattr(Image, "open", note)
    assert camera.take(0, 0, 0) == camera.take(0, 0, 0, 20) != camera.take(0, 0, 0, 90)
    assert read == []
    before = file.stat()
    file.write_bytes(_save(tmp_path / "b.png", "blue", (999, 999)).read_bytes())
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))  # only its size tells it
    camera.take(0, 0, 0)
    assert _is(Image.open(io.BytesIO(camera.take(0, 0, 0))), (0, 0, 255))
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns + 10**9))  # only its time
    del read[:]
    camera.take(0, 0, 0)
    camera.take(0, 0, 0)
    assert read == [file]


def test_a_picture_that_is_gone_is_told_once_until_it_is_back(tmp_path, server_log) -> None:
    file = _save(tmp_path / "a.png", "red")
    data = file.read_bytes()
    camera = Camera(file)
    for told in (1, 2):
        file.unlink()
        for _ in range(2):
            camera.take(0, 0, 0)
            assert server_log.text.count("カメラの画像を読めない") == told
        file.write_bytes(data)
        camera.take(0, 0, 0)


def test_the_reason_for_a_refused_picture_is_told(tmp_path, monkeypatch) -> None:
    from stackchan_sim.web import m5stack_camera

    with pytest.raises(ValueError, match="ファイルではありません"):
        Camera(tmp_path)
    grey = tmp_path / "grey.png"
    Image.new("I;16", (32, 24), 32768).save(grey)
    with pytest.raises(ValueError, match="1色が8ビット"):
        Camera(grey)
    monkeypatch.setattr(m5stack_camera, "_MAX_SCENE_PIXELS", 99)
    with pytest.raises(ValueError, match="大きすぎます"):
        Camera(_save(tmp_path / "a.png", "red", (10, 10)))


def test_a_large_photo_stays_sharp(tmp_path) -> None:
    tiles = Image.new("RGB", (3200, 2400), "white")
    for x in range(0, 3200, 200):
        tiles.paste("black", (x, 0, x + 100, 2400))
    tiles.save(tmp_path / "large.jpg", quality=95)
    picture = _take(Camera(tmp_path / "large.jpg"))
    assert _is(picture, (0, 0, 0), x=5) and _is(picture, (255, 255, 255), x=15)
