# VRC Rewind

VRC Rewind is a Windows tray app made with Codex. It turns local VRChat logs and companion history into a live dashboard and offline rewinds. You can export PNGs and optionally share recorded activity between your own PCs.

**Current version: 2.0.2.0** · [Download Windows Setup](https://github.com/lolitskoda/vrc-rewind/releases/download/v2.0.2.0/VRCRewind-Setup.exe)

## Install and configure

1. Open the newest four-part release, download `VRCRewind-Setup.exe`, and choose **Install for me only** or **Install for all users**. The all-users option needs administrator approval. [Releases](https://github.com/lolitskoda/vrc-rewind/releases)
2. Open it and confirm the VRChat log folder. The default is `%USERPROFILE%\AppData\LocalLow\VRChat\VRChat`. Browse to the folder that contains `output_log*.txt` if yours is elsewhere.
3. To bring in companion history, open **Settings → Companion databases**. Rewind fills in known default paths. Browse to an alternate file or clear a field to disable that source.
4. Save. By default, Rewind starts in the tray when you sign in to Windows. Close the window to keep collecting. Use the tray menu to return to Settings or quit.

If you have v0.3.0 through v1.0.1, leave automatic updates on or choose **Check for updates**. GitHub provides the compatibility files these versions expect. If you have v0.2.0 or earlier, use Setup once. Those versions can show an update notice and have no built-in installer. Your settings, activity, and reports carry over. For an all-users installation, each Windows account keeps its own startup preference, settings, and activity database.

## Live activity and rewinds

The dashboard shows world visits, players seen, and recent activity. Rewind reads the logs already on disk and remembers its position as VRChat adds new lines. Choose **Purple**, **Black and Red**, **Frosty**, **Blinding**, **Ocean**, **Forest**, or **Sunset** under **Settings → Appearance**. The theme applies to the app, the in-app rewind, and both full and individual PNG exports.

Automatic reports use each PC’s local clock.

| Rewind | Generates at local midnight | Covers |
| --- | --- | --- |
| Weekly | Start of Sunday | The previous Sunday through Saturday |
| Monthly | First day of the month | The previous calendar month |
| Yearly | December 2 | January 1 through December 1 |

December 2 onward still appears in live activity and weekly and monthly rewinds. Rewind catches up when it next runs if it was closed or the PC was asleep. Selecting a period opens the combined report inside **Rewinds**. **Export** saves the full report, a single section, or separate PNGs for all sections. It also saves daily counts as CSV. **Hide names and titles in PNG exports** replaces world, player, avatar, and video names with numbered labels while retaining dates and counts. Offline report copies are stored under `%LOCALAPPDATA%\VRCRewind\rewinds`.

Windows shows a desktop notification when a scheduled rewind with activity is ready. Click it to open Rewinds. Weekly, monthly, and yearly notifications are on by default and can be turned off individually under **Settings → Rewind notifications**.

In the full rewind or the **Activity calendar** view, hover over a square to see its date and event count, or click it to open that day's activity. **Sessions** groups gameplay events by day and splits sessions after gaps longer than 45 minutes. Session spans measure recorded activity. Select a date to examine its sessions. When you have history for both periods, **Compared to last week/month/year** shows what changed. An open period uses the same number of elapsed days in the previous period.

Use **Export → PNG appearance** to preview and save custom colors or a local background image. **All PNGs** sets the defaults for every export. Choose **Full rewind only** or a section such as **Top worlds** to override those defaults. **Save all sections** applies each section's style independently. These settings affect PNGs, while the in-app rewind follows the app theme.

Weekly, Monthly, and Yearly use the same responsive card layout. Use the section picker to explore highlights, activity, top worlds, people, avatars, and downloads. **Activity** can focus on an individual day, and **Surprise me** picks a recorded day. **Sync history now** imports configured companion databases and asks the saved LAN connection or shared file for updates. Shared history appears even on a PC without companion apps.

## Supported companion databases

Rewind imports companion history on first use and rescans each source weekly. It opens sources read-only and saves event records in its local activity database. Matching events from different sources within five seconds are treated as one observation when the IDs or names match and any known instance IDs agree. Other sessions and source-only events remain available. A match can fill in a missing world or player name. Older summaries remain available where the original event history cannot be reimported.

Rewinds show cards with recorded data. The panels include the busiest local hour, activity streaks, weekend activity, worlds revisited, longest and average timed visits, repeat encounters, and unique named videos where the data supports them. Video titles come from the recorded media title. Untitled plays still count toward totals. People are ranked by recorded encounters, excluding your own account and display names tied to its VRChat user ID. If your available logs do not identify you, enter your VRChat display name in Settings. The Avatars card shows recorded switches, VRCX lifetime wear totals, and period-specific wear when the companion database includes dated wear sessions. Download bytes reflect reported completed transfers.

VRCX and VRCX-0 have been verified with real databases. Other companion sources are marked **Not tested** in Settings until they can be checked against real databases.

The Downloads card uses completed VRChat transfer records. Bundle logs that report rounded MB values appear as estimates for avatars, worlds, and accessories.

The **Invites** card uses saved VRCX and VRCX-0 notifications to count invites, invite requests, and recorded replies. Direction is shown when the record identifies it. VRCX normally keeps incoming notifications, so these counts cannot establish how many outgoing requests went unanswered.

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
| [Nexus by LunoviaVR](https://github.com/LunoviaVR/Nexus) | In Nexus, use **Settings → Privacy → Export decrypted copy**, then select the exported SQLite file. Export a fresh copy to pick up newer activity. |

Rewind saves your selections in the `history_sources` section of `%LOCALAPPDATA%\VRCRewind\settings.json`. Existing VRCX paths carry over from older versions.

## Share activity between your PCs

1. Put the PCs on the same private IPv4 network and update each one to v0.4.0 or later.
2. On one PC, open **LAN sync**, choose **Share from this PC**, select the recommended LAN address, and save. If Windows Firewall asks, allow the app on private networks. The host listens on TCP port 47842.
3. Choose **Copy code**. On each other PC, choose **Join another PC**, paste that code, and save.

If the host address changes, copy its current pairing code to the other PCs again. A paired connection exchanges activity directly. If you use a shared file instead, every PC has to select the same writable file.

Sync is off by default. Each PC keeps its own database. The host and paired devices exchange encrypted activity records in both directions, skip duplicates, and rebuild their local reports from the combined activity. Keep the host running to exchange new records. PCs can collect activity while disconnected and catch up when they reconnect.

LAN sync shares recorded world visits and player activity. To include imported Rewind records, enable **Share imported rewind history** under **LAN sync** on both PCs and save. Update both PCs to v1.2.1.1 or later for this option. The shared records include activity, avatar history, and supported media and invite records. Raw logs, original companion databases, and settings stay on the original PC. Anyone with the pairing code can join. Use **Reset code** if you need to revoke the old code, then pair trusted PCs again. Turning sync off stops future exchanges, and copies already received stay available.

### Use a shared file instead

On each PC, open **LAN sync → Use a shared file**, choose the same writable `.rewind-sync` file, and save. Rewind creates it if it does not exist. Use a Windows network share, for example `\\server\shared\activity.rewind-sync`, or a common local folder for accounts on the same PC. A shared file needs no running Rewind host or pairing code. Use a share that supports Windows file locking, since cloud folders with separate copies on each PC do not coordinate concurrent writes.

Rewind uses the file to exchange activity while keeping a separate local database for each account. With imported history sharing enabled, it uses a companion `.history.rewind-sync` file alongside the selected file. Older clients can keep using their original activity file. Both files rely on Windows share and file permissions, so give access only to people who should see the recorded activity.

## Local data and updates

Rewind stores activity, settings, and reports in `%LOCALAPPDATA%\VRCRewind`. Activity stays on your computer unless you enable sync. GitHub receives requests to check for and download updates. Your logs, databases, and reports stay out of those requests.

### Optional cloud backups

On the first visible launch after Setup, Rewind looks for existing backups in detected OneDrive, Dropbox, Google Drive, and iCloud Drive folders, then offers the best match. Choose the same synced folder on your PCs. Each PC keeps its local working database and writes its own SQLite snapshot roughly every 24 hours while running. Rewind checks the folder about once a minute, merges records from the other PC snapshots, and skips duplicates. **Sync and back up now** under **Settings → Cloud database backup** reads other PCs' snapshots and writes a fresh copy immediately. Turning backups off stops this exchange and leaves existing copies in place.

A synthetic database measurement projected about **2.3 GiB** for ten years at 1,000 VRChat log events and 1,000 companion records per day. A shared folder keeps a file for each PC, so total storage can grow with the number of PCs. Allow about **5 GiB per backup** for growth and a backup in progress. Cloud version history may use additional space. Backup copies contain the Rewind database and exclude original logs, companion databases, and exported images.

Rewind checks at launch and every 10 minutes while running. **Outdated** appears below the version when an update is available. Click the version to jump to the update controls. With automatic installs enabled, Rewind can attempt a per-user install once per local calendar day. Manual installs are available anytime. Setup is verified against the published SHA-256 checksum. If a background install fails, Rewind opens normal Windows Setup. All-users updates require administrator approval.

Under **Settings → Update releases**, choose **All updates** for feature, fix, and optimization releases, or **Optimization releases only** to receive builds such as `1.2.0.0`. Optimization builds can bundle features and fixes from the releases you skipped. Switching channels keeps your installed version until a newer eligible build is available. Save settings to apply the selection.

For a manual install, right-click the Rewind tray icon and choose **Quit** before running Setup. Closing the dashboard leaves Rewind running and can prevent Windows from replacing the executable. The latest automatic installer log is at `%LOCALAPPDATA%\VRCRewind\setup\last-install.log`.

If Rewind is running from an older portable copy with no registered installation, it offers to migrate you to Windows Setup. **Keep portable** dismisses the prompt. **Windows Setup** in Settings lets you install later.

## Build

On Windows with Python 3.11, run `python -m pip install -r requirements.txt` and then `./build.ps1`. The build puts the application binary at `dist/VRCRewind.exe`. Compile `setup.iss` with Inno Setup to produce `dist/VRCRewind-Setup.exe`.

Visible versions use **big revision · optimization revision · feature revision · bug-fix count**. A big revision starts fresh counters. An optimization revision resets the feature and fix counters. Feature changes increment the third number and keep the current fix count. Bug fixes increment the fourth number. A release that includes features and fixes can increment both.

The initial four-part version is **1.1.5.14**. The fix count is seeded from 14 distinct corrections shipped since 1.0.0, including six update, installer, and sync corrections; three rewind discovery and saved-report fixes; and five event deduplication, layout, people ranking, avatar import, and download parsing fixes.

For a release, update `VERSION` in `app.py` and push to `main`. GitHub release tags, titles, and Setup use the same four-part version. The workflow publishes the checksum manifest on the `version-updates` branch.

Only releases ending in `.0.0` advance the `optimization-updates` feed.

GitHub's **Latest** badge marks the current four-part release. Its compatibility manifest and the legacy `release-updates` feed both point to the **v1.6.1** bridge, which installs the same app as **v1.1.5.15** and can discover four-part releases. Versions v0.1.0 through v0.3.1 need a one-time run of the current Windows Setup.

## Test and benchmark

Version **1.2.0.0** matches observations in a short streaming window and skips full rewind rebuilds when log activity changes only the reader's file position. Background refreshes group recent events into one rebuild. Opening Rewinds or generating a report requests a fresh view. In a synthetic 120,000-observation comparison, peak Python allocation during aggregation fell from about 69 MiB to 4 MiB with identical report output.

Run `python -m unittest discover -s tests -v` to test log parsing and migration, companion schemas, report deadlines and HTML output, the dashboard and themes, both sync modes, and download verification. Tests use temporary fixtures and loopback connections. Before publishing, the Windows release workflow verifies the app binary, both installation scopes, and the silent per-user update.

Run `python -m tests.benchmark` on Windows for a synthetic comparison with 400 log files and 100,000 events. It reports the median unchanged scan, the time to aggregate activity, peak Python allocations during aggregation, and the activity count.
