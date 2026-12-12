RNGdle Roller for Windows

1. Extract the entire ZIP into a folder.
2. Double-click RNGdle Roller.exe inside that folder.
3. Open Settings to choose your capture tiers, then select Start rolling
   on the Dashboard or press Ctrl+R.

The dashboard keeps live rolls, recent rolls, best scores, and the capture
viewer visible together. Page through scores and captures with the arrow
buttons. Open Settings from the header. The header shows
average seconds per roll, and Captures shows each roll's EP and rarity.
Choose 1 to 6 parallel browsers in Settings before starting a run. The
default is 4. The browsers share a dashboard and capture folder. Each loads
up to three upcoming pages ahead of time. Selected screenshots render in the
background with the revealed score.
With four or more parallel browsers, the browser processes run at below-normal
CPU priority. The app limits simultaneous page preparation to the selected
browser count and warms one replacement browser at a time.
Prefer GPU acceleration in Settings requests hardware rendering for the next run
and is enabled by default.
Lifetime Mythics includes older saved Mythics and tracks new Mythic rolls
even when screenshots are disabled.
Best scores ranks up to 100 screenshots by RNGdle EP, including
earlier RNGdle Roller captures it can read. Open a ranked row to see its
screenshot. The filmstrip shows EP and rarity beside each thumbnail. Use
Result to frame the score card, Fit for the full screenshot, or Expand
for a larger in-app viewer.

Requirements

64-bit Windows 10 or 11 and an internet connection. The app prefers Chromium
Headless Shell. Install it from the app folder with:
  .\python\python.exe -m playwright install --only-shell chromium
Microsoft Edge is the fallback if the shell is unavailable or cannot provide
hardware rendering when GPU acceleration is preferred.
Python, Qt, and Playwright are bundled. Keep the EXE with the other files.

The browsers stay hidden. Screenshots are saved as PNGs, with Anomaly and
Mythic selected by default. The default folder is
%LOCALAPPDATA%\RNGdle Roller\rngdle-screenshots.

Closing the window while rolling hides the app in the system tray when
available. Use the tray menu or dashboard to stop rolling.
Screenshot notifications show the roll, tier, and EP. Click the tray popup
to open its screenshot in Captures.

The EXE is unsigned. License information is included alongside the bundled
font and in the python folder.
