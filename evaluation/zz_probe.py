import asyncio, time, sys, statistics as st
sys.path.insert(0, "src")
from stackchan_sim.emulator import Emulator
from websockets.asyncio.client import connect
print(time.get_clock_info("monotonic"), time.get_clock_info("perf_counter"))
async def naps():
    for want in (0.001, 0.005, 1/60, 0.02, 0.05):
        t = time.perf_counter(); n = 0
        while time.perf_counter() - t < 2: await asyncio.sleep(want); n += 1
        print(f"sleep {want*1000:.1f} ms -> {2000/n:.1f} ms")
asyncio.run(naps())
async def frames(url, n):
    ts = []
    async with connect(url, max_size=None) as ws:
        for _ in range(n): await ws.recv(); ts.append(time.perf_counter())
    d = [(b-a)*1000 for a, b in zip(ts, ts[1:])]
    print(url[-22:], f"mean {st.mean(d):.1f} ms sd {st.stdev(d):.1f} max {max(d):.1f}")
with Emulator(profile="m5stack", product_app="espnow", espnow_role="sender") as e:
    u = e.dashboard_url.replace("http", "ws")
    asyncio.run(frames(u + "/radio/espnow?channel=1", 100)); asyncio.run(frames(u + "/ws", 400))
    a, t = e.status().t, time.perf_counter(); time.sleep(20); print("speed", (e.status().t - a) / (time.perf_counter() - t))
