# VRC Rewind

VRC Rewind is a Windows tray app made with Codex. It builds a live dashboard from your local VRChat logs and shows yearly summaries from an optional VRCX database.

1. Download and run `VRCRewind-Setup.exe` from [GitHub Releases](https://github.com/lolitskoda/vrc-rewind/releases). Setup installs for your Windows user. For a portable copy, download `VRCRewind.exe` and put it in a permanent folder.
2. Open it and confirm the VRChat log folder. The default is `%USERPROFILE%\AppData\LocalLow\VRChat\VRChat`. Browse to the folder that contains `output_log*.txt` if yours is elsewhere.
3. For historical rewinds, select `VRCX.sqlite3`. The usual location is `%APPDATA%\VRCX`. Leave the field blank to use live activity alone.
4. Save. By default, Rewind starts in the tray when you sign in to Windows. Close the window to keep collecting. Use the tray menu to return to Settings or quit.

Live collection starts with the logs still on disk and remembers its position as VRChat adds new lines. The Rewinds tab creates weekly, monthly, and yearly reports from the available activity. Select a period and choose **Open HTML report**, or use **Generate rewind** to scan again and build a report for an empty period. The HTML files work offline and are saved under `%LOCALAPPDATA%\VRCRewind\rewinds`.

Live activity and VRCX summaries are displayed separately so overlapping data stays distinguishable. The reports show activity totals, top worlds by visits, and game-log counts where the VRCX database has them.

All VRChat and VRCX data stays on your computer. Activity and settings are stored under `%LOCALAPPDATA%\VRCRewind`, and the app opens the VRCX database read-only. The app only goes online to check this repository’s GitHub Releases and download updates. With automatic updates enabled, it reads the release manifest at launch and every six hours, verifies the download against the published SHA-256 checksum, and restarts into the new version. You can turn this off in Settings.

If you upgraded from a portable build, Rewind offers Windows Setup when no per-user installation is registered. Setup opens with your existing activity, reports, and settings. Choose **Keep portable** to dismiss future prompts, or use **Windows Setup** in Settings to install later.

## Build

On Windows with Python 3.11, run `python -m pip install -r requirements.txt` and then `./build.ps1`. The portable executable is built at `dist/VRCRewind.exe`. Compile `setup.iss` with Inno Setup to produce `dist/VRCRewind-Setup.exe`.

To publish a release, update `VERSION` in `app.py` and push to `main`. The workflow builds and publishes the installer and portable executable to GitHub Releases when that version is new.
