# VRC Rewind

VRC Rewind is a Windows tray app made with Codex. It builds a live dashboard from your local VRChat logs and shows yearly summaries from an optional VRCX database.

1. Download `VRCRewind.exe` from [GitHub Releases](https://github.com/lolitskoda/vrc-rewind/releases) and put it in a permanent folder.
2. Open it and confirm the VRChat log folder. The default is `%USERPROFILE%\AppData\LocalLow\VRChat\VRChat`. Browse to the folder that contains `output_log*.txt` if yours is elsewhere.
3. For historical rewinds, select `VRCX.sqlite3`. The usual location is `%APPDATA%\VRCX`. Leave the field blank to use live activity alone.
4. Save. Close the window to keep collecting through the tray. Use the tray menu to return to Settings or quit.

Live collection starts with the logs still on disk and remembers its position as VRChat adds new lines. Live activity and VRCX summaries are displayed separately. The VRCX yearly view currently includes game-log counts and top worlds by visit count. It does not reproduce every section of the original HTML report.

All VRChat and VRCX data stays on your computer. Activity and settings are stored under `%LOCALAPPDATA%\VRCRewind`, and the app opens the VRCX database read-only. The app only goes online to check this repository’s GitHub Releases and download updates. With automatic updates enabled, it checks at launch and every six hours, verifies the download against GitHub’s SHA-256 checksum, and restarts into the new version. You can turn this off in Settings.

## Build

On Windows with Python 3.11, run `python -m pip install -r requirements.txt` and then `./build.ps1`. The executable is built at `dist/VRCRewind.exe`.

To publish a release, update `VERSION` in `app.py` and push to `main`. The workflow builds and publishes the executable to GitHub Releases when that version is new.
