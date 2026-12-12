import os

# Real desktop windows are at the mercy of the window manager (Windows can maximize new
# windows, tiling tools snap them), which breaks geometry assertions. Render off screen
# unless a run asks for a platform explicitly, e.g. QT_QPA_PLATFORM=windows to watch.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
