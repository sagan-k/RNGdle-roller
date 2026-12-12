# RNGdle Roller

RNGdle Roller runs the web game in a hidden browser and saves screenshots for the tiers you select. Linux and Windows use the same desktop interface.

- The dashboard keeps the roll controls, recent rolls, best scores, and capture viewer visible together. Use the arrow buttons to page through scores and captures. Open **Settings** from the header.
- **Lifetime Mythics** counts every Mythic the app records, even with screenshots disabled. It imports older Mythic captures and saved score history when available, and the count stays on this device across restarts.
- **Live roll** shows the latest rarity percentile, 50 recent results, and your roll rate. The header reports average seconds per roll once the browser is ready. Use **Ctrl+R** to start or stop.
- **Parallel browsers** in Settings controls how many hidden browsers roll at once. Windows supports 1–6 (default 4) and Linux supports 1–2 (default 2). Each browser prepares up to three upcoming game pages. All browsers feed the same dashboard and capture folder, and up to two selected screenshots can render at a time.
- **Best scores** ranks up to 100 screenshots in the capture folder by RNGdle EP, including earlier RNGdle Roller captures it can read. Open a ranked row to see its screenshot. New captures store their exact EP and rarity in the PNG itself.
- **Captures** shows the rolled number, EP, and rarity in a thumbnail filmstrip. **Result** frames the score card and **Fit** shows the whole screenshot. Scroll or pinch to zoom, drag to pan, or select **Expand** for more space.
- An on-device JSON index reuses screenshot metadata across launches. The roller keeps Chromium's asset cache warm between rolls and clears RNGdle site storage and cookies before reusing a context. If a browser accumulates too many renderer processes, the roller warms a replacement in the background and switches between rolls. It prepares one replacement browser at a time.
- **Settings** controls capture tiers and desktop notifications. Anomaly and Mythic are selected by default. On Windows, **Prefer GPU acceleration** requests hardware rendering and is enabled by default. Linux uses software rendering.
- Closing the window while rolling sends it to the system tray when one is available. Use the tray to reopen the app, stop rolling, or quit.
- Screenshot notifications show the roll, tier, and EP. Click one to open its screenshot in Captures. On Linux, the notification's **Open RNGdle Roller** action uses `notify-send` from libnotify when available.

## Windows

Extract the full distribution and open **RNGdle Roller.exe** in the `RNGdle-Roller-Windows-x64` folder. The app prefers Chromium Headless Shell. Install it from that folder with `.\python\python.exe -m playwright install --only-shell chromium`. Microsoft Edge is the fallback, including when the shell cannot provide hardware rendering and GPU acceleration is preferred. Python, Qt and Playwright come in the folder. Screenshots and preferences live under `%LOCALAPPDATA%\RNGdle Roller`.

With four or more parallel browsers, Windows runs the roller's browser processes at below-normal CPU priority and limits simultaneous page preparation to the selected browser count. This helps keep foreground apps responsive during a run.

## Linux

From the project folder, set up Python and Playwright's Chromium once.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install PySide6 playwright
.venv/bin/python -m playwright install --only-shell chromium
./rngdle-roller
```

The launcher uses the project's `.venv` if present. You can also set `RNGDLE_PYTHON` to a Python interpreter with both packages installed. New Linux installs save data to `${XDG_DATA_HOME:-~/.local/share}/rngdle-roller`. Set `RNGDLE_DATA_DIR` to an existing data folder to keep using its screenshots and preferences.

The app uses Chromium Headless Shell when available and can also run with Playwright's full Chromium build.

The Linux launcher uses the systemd user session and cgroup v2 to limit the whole app to 50% of online CPU capacity and 5 GB of memory. It starts reclaiming memory at 4.5 GB and disables swap for the app. Throughput depends on how much work fits inside those limits. To run without those resource limits on a system without a systemd user session, set `RNGDLE_RESOURCE_LIMITS=off`.
