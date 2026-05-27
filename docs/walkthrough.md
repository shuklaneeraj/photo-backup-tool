# Walkthrough: Photo Backup Manager v2 (Physical Phone Rebuild)

We have successfully rebuilt the **Photo Backup Manager** to target your physical **Xiaomi Mi 11 Ultra** (`51c83fc`) running **ReVanced Photos** (`app.revanced.android.photos`).

All old dependencies on MuMu Player Pro, including shared host folders, VM disk compaction endpoints, and virtual disk crash workarounds, have been completely removed.

## What Was Built

### 1. Direct ADB Pipeline (Phase 1 & Phase 3)
- Files are copied directly from `/Volumes/THEDisk` to `/sdcard/DCIM/Camera/` on the phone using `adb push`.
- Stage copy speed, progress, and file list are displayed in real-time.
- Duplicate filename collision resolution: appends a unique index to target file names if files in the same batch share a name (e.g. `IMG_0001_5.JPG`), preventing files from overwriting each other.

### 2. MediaProvider database Injection (Phase 2 & Phase 3)
- Media files are force-injected into Android's media scanner using a dynamically generated `inject_media.sh` pushed and executed on the phone. This triggers ReVanced Photos to index the files instantly without ADB daemon crashes.

### 3. Automated UIAutomator Upload Monitor (Phase 3)
- Every 30 seconds, the tool dumps the phone's UI and parses the account/settings button's `content-desc` to read backup status.
- Detects `"Backing up… X items left"`, `"Backup complete"`, `"Waiting for Wi-Fi"`, and `"Backup is off"` to automatically update the dashboard.
- If ReVanced Photos is backgrounded or closed, the tool automatically re-opens it in the foreground to keep the backup active.
- Includes stall detection: alerts you if items left remain stuck for more than 10 minutes.

### 4. Secondary Sanity check (Phase 3)
- Measures transmit speed of the phone's Wi-Fi interface (`wlan0`) via `/proc/net/dev`.
- Ensures files are actually uploading (network activity > 10MB) before accepting a "0 items left" or "Backup complete" status, preventing false completion reports.
- Enforces a soak time per batch: `max(2 min, 30s/GB of batch)` to ensure full indexing.

### 5. Automatic Cleanup (Phase 3)
- Once upload confirmation passes, the batch is automatically deleted from `/sdcard/DCIM/Camera/` to free up space.
- A database cleanup script runs `content delete` to remove MediaProvider index entries so ReVanced Photos doesn't show blank/broken thumbnails.

### 6. Completion Celebration (Phase 5)
- When all batches complete, the dashboard displays a clean success notification overlay.
- It displays the total files successfully backed up, overall storage size uploaded, and your signed-in account email.

### 7. Advanced Monitoring & Safety (Phase 7)
- **Automatic Thermal Cooldown Gate**: Monitors device battery temperature. If the temperature exceeds 43.0°C (common during heavy Wi-Fi upload operations), the backup pauses automatically to let the device cool, resuming once it drops below 39.0°C.
- **Phone Storage Card**: Shows real-time phone storage free space and staging folder size/count (e.g. `Staging: 1.2 GB (120 files)`).
- **USB Cable Quality Log**: Tracks ADB connectivity health and counts physical cable reconnect drops.
- **Detailed Wi-Fi Info**: Displays the SSID, signal category (Excellent/Good/Fair/Poor) derived from live RSSI (dBm), and the link speed.

---

## Connection Test Results

The connection test is fully green and working:
- **SSD**: Accessible (`/Volumes/THEDisk`)
- **ADB Connection**: Authorized and connected (`51c83fc`)
- **Phone Free Storage**: Detected (`61.4 GB`)
- **Photos App**: Package found (`app.revanced.android.photos`)

---

## How to Run It

1. Open your browser and go to:
   [http://localhost:8777/](http://localhost:8777/)
2. Open Settings (⚙️ icon) to verify your target configurations:
   - **SSD Path**: `/Volumes/THEDisk`
   - **Batch Size**: `10 GB`
   - **Phone Serial**: `51c83fc`
   - **App Package**: `app.revanced.android.photos`
3. Click **Start Scan** (or load from previous progress).
4. Click **Start Backup**!

