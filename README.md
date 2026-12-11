# VRC Rewind

VRC Rewind is a Windows tray app made with Codex. It builds a live dashboard from your local VRChat logs and summarizes optional companion databases in weekly, monthly, and yearly rewinds.

1. Download and run `VRCRewind-Setup.exe` from [GitHub Releases](https://github.com/lolitskoda/vrc-rewind/releases). Choose **Install for me only** or **Install for all users**. The all-users option needs administrator approval. If you have v1.0.1 or earlier, run Setup once to switch to Setup-based updates.
2. Open it and confirm the VRChat log folder. The default is `%USERPROFILE%\AppData\LocalLow\VRChat\VRChat`. Browse to the folder that contains `output_log*.txt` if yours is elsewhere.
3. For historical rewinds, check **Settings → Companion databases**. The default paths are filled in where known. Browse to an alternate file or clear a field to disable that source.
4. Save. By default, Rewind starts in the tray when you sign in to Windows. Close the window to keep collecting. Use the tray menu to return to Settings or quit.

Choose **Purple**, **Black and Red**, **Frosty**, or **Blinding** under **Settings → Appearance**. Themes change the desktop dashboard. Exported HTML reports keep their own styling.

Live collection starts with the logs still on disk and remembers its position as VRChat adds new lines. Automatic rewinds use the PC's local clock:

- Weekly rewinds generate at midnight at the start of Sunday and cover the previous Sunday through Saturday.
- Monthly rewinds generate at midnight on the first and cover the previous month.
- Yearly rewinds generate at midnight on December 2 and cover January 1 through December 1. December 2 onward still appears in live activity and weekly and monthly rewinds.

If Rewind was closed or the PC was asleep, it generates overdue reports when it next runs. You can still open or generate a report on demand in the Rewinds tab. The HTML files work offline and are saved under `%LOCALAPPDATA%\VRCRewind\rewinds`.

Live activity and each companion's summaries appear separately so overlapping history is never added together.

| Companion | Default file or import |
| --- | --- |
| [VRCX](https://github.com/vrcx-team/VRCX/wiki) | `%APPDATA%\VRCX\VRCX.sqlite3` |
| [VRCX-0](https://github.com/Map1en/VRCX-0) | `%APPDATA%\VRCX-0\VRCX-0.sqlite3`, or its configured data folder |
| [VRCS](https://nyxall.com/docs/vrcs/troubleshooting) | `%APPDATA%\VRCS\VRCS.sqlite3` with VRCX-compatible game-log tables. Older versions use the VRCX path. |
| [VRCNext](https://github.com/shinyflvre/VRCNext) | `%APPDATA%\VRCNext\VRCNData.db`. Browse to a secondary account file if desired. |
| [VRCTimeline](https://github.com/tsugu233/VRCTimeline) | `%APPDATA%\VRCTimeline\vrchat_activity.db` or `vrctimeline.db`. |
| [vrclog-companion](https://github.com/vrclog/vrclog-companion) | `%LOCALAPPDATA%\vrclog\vrclog.sqlite`. Rewind counts recorded join and player observations. |
| [VRChat Activity Tools](https://github.com/nukora/VRChatActivityTools) | Browse to the logger's `VRChatActivityLog.db`. |
| [VRCX-NG](https://github.com/kurashizu/vrcx-ng) | Browse to `vrcx-ng.db` in that app's data folder. Rewind shows feed and notification counts. |
| [Nexus](https://github.com/LunoviaVR/Nexus) | In Nexus, use **Settings → Privacy → Export decrypted copy**, then select the exported SQLite file. |

Activity stays on your computer by default. Rewind stores activity and settings under `%LOCALAPPDATA%\VRCRewind` and opens companion databases read-only. The app uses the internet to check this repository and download updates. With automatic updates enabled, it checks at launch and every six hours, verifies Setup against the published SHA-256 checksum, and restarts after a per-user update. You can turn this off in Settings.

If you upgraded from a portable build, Rewind offers Windows Setup when no installation is registered. Setup opens with your existing activity, reports, and settings. Choose **Keep portable** to dismiss future prompts, or use **Windows Setup** in Settings to install later.

An all-users installation shares the program and Start menu shortcut. Each Windows account keeps its own settings, startup preference, and activity database. When an all-users update is available, choose to run Windows Setup from Settings and approve it as an administrator.

## Share activity between your PCs

1. Put the PCs on the same private IPv4 network and update each one to v0.4.0 or later.
2. On one PC, open **LAN sync**, choose **Share from this PC**, select its LAN address, and save. If Windows Firewall asks, allow the app on private networks. The host listens on TCP port 47842.
3. Choose **Copy code**. On each other PC, choose **Join another PC**, paste that code, and save.

Each PC keeps its own database. The host and paired devices exchange encrypted activity records in both directions, skip duplicates, and rebuild their local reports from the combined activity. Keep the host running to exchange new records. PCs can collect activity while disconnected and catch up when they reconnect.

LAN sync shares recorded world visits and player activity. Raw logs, companion databases, companion-only history, account data, and settings stay on the original PC. Anyone with the pairing code can join. Use **Reset code** if you need to revoke the old code, then pair trusted PCs again. Turning sync off stops future exchanges, and copies already received stay available.

### Use a shared file instead

On each PC, open **LAN sync → Use a shared file**, choose the same writable `.rewind-sync` file, and save. Rewind creates it if it does not exist. Use a Windows network share, for example `\\server\shared\activity.rewind-sync`, or a common local folder for accounts on the same PC. A shared file needs no running Rewind host or pairing code. Use a share that supports Windows file locking, since cloud folders with separate copies on each PC do not coordinate concurrent writes.

Rewind uses the file to exchange activity while keeping a separate local database for each account. The file relies on your Windows share and file permissions, so give access only to people who should see the recorded activity.

## Build

On Windows with Python 3.11, run `python -m pip install -r requirements.txt` and then `./build.ps1`. The portable executable is built at `dist/VRCRewind.exe`. Compile `setup.iss` with Inno Setup to produce `dist/VRCRewind-Setup.exe`.

To publish a release, update `VERSION` in `app.py` and push to `main`. The workflow publishes Windows Setup as the release download and updates the checksum manifest on the `release-updates` branch.

## Test and benchmark

Run `python -m unittest discover -s tests -v` to exercise log parsing and migration, VRCX aggregation, HTML reports, the dashboard, both sync modes, and update verification. Tests use temporary data and loopback only. The release workflow also starts the portable executable and verifies both current-user and all-users installations on a Windows runner before publishing.

Run `python -m tests.benchmark` on Windows for a synthetic comparison with 400 log files and 100,000 events. It reports the median unchanged scan, the time to aggregate activity, peak Python allocations during aggregation, and the activity count.
