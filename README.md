# Photo Backup Manager v2

An automated, high-performance photo backup workflow that stages and backs up massive photo/video libraries from an **External SSD** to **Google Photos** using a physical **Android device** (via ADB and UIAutomator automation).

This tool is designed to solve the pain of uploading hundreds of gigabytes (or terabytes) of hard-drive backups to Google Photos without clogging up your local computer, relying on buggy browser uploads, or running out of local staging space. By leveraging an Android phone, it achieves maximum upload efficiency and integrates with device-level backup configurations (including unlimited storage options like Google Pixel backups or patched ReVanced Photos apps).

---

## Key Features

- **🚀 Direct ADB Staging Pipeline**: Batches and pushes local SSD files directly to `/sdcard/DCIM/Camera` on your Android device over USB/Wi-Fi using high-speed ADB streams.
- **🛡️ Collision Resolution**: Resolves duplicate filenames across batches automatically by renaming conflicts dynamically during staging to prevent files from overwriting each other.
- **🔄 MediaProvider Injection**: Force-registers staged files into Android's system media database (`MediaProvider`) so the Google Photos app indexes them instantly.
- **🔋 Hardware & Thermal Safety**: Monitors device battery level and temperature. Pauses transfers automatically if the device gets too hot (>43.0°C) and resumes once cooled (<39.0°C) to prevent thermal damage.
- **👁️ Automated UIAutomator Monitoring**: Periodically dumps the Android layout XML to parse current upload statuses like `"Backing up... X items left"`, `"Backup complete"`, `"Waiting for Wi-Fi"`, or `"Backup is off"`.
- **💻 Foreground Protection**: Automatically detects if the Photos app gets closed or backgrounded and opens it back up to ensure background sync keeps running.
- **⚡ High-Performance Batch Database Cleanup**: Wipes temporary staging files on the phone and cleans Android's media scanner database in under 1 second using batch SQL operations (avoiding file-by-file Java content queries).
- **📊 Modern Glassmorphism Dashboard**: A real-time web UI showing overall progress, transfer speeds, current batch stages, device vitals, log output, and custom control endpoints.

---

## Architecture & Workflow

The backup manager operates as a continuous state machine run by a background python worker:

```mermaid
graph TD
    A[Scan SSD & Generate Batches] --> B[Push Batch to Android Phone]
    B --> C[Media Scan & App Force-Open]
    C --> D[Monitor Google Photos Backup Status]
    D -->|Wait for count to reach 0 or Signed in status| E[Run High-Speed Database Cleanup]
    E --> F[Staged Folder Deletion]
    F -->|Next Batch| B
```

1. **Scan Phase**: Scans the configured SSD path to construct a crash-safe layout (`progress.json`) of all eligible media files grouped into targeted batch chunks (default: 10 GB per batch).
2. **Staging Phase**: Pushes the current batch files to `/sdcard/DCIM/Camera/` on the phone.
3. **Scan Injection**: Triggers Android's `MediaScanner` to index files so they become visible to Google Photos.
4. **Upload Monitoring Phase**: Monitors the items left countdown in Google Photos using ADB UI Automator dumps.
5. **Cleanup Phase**: Once backup is confirmed (items left reaches zero or the app goes back to the idle account header), it removes the database references from the MediaProvider database and wipes the phone's DCIM Camera folder.
6. **Repeat**: Proceeds automatically to the next batch.

---

## Getting Started

### Prerequisites

1. **Python 3.x** installed on your host computer.
2. **Android SDK Platform Tools (ADB)** installed on your host computer:
   - macOS: `brew install android-platform-tools`
   - Linux: `sudo apt install adb`
3. **Android Device** connected via USB/Wi-Fi:
   - USB Debugging must be enabled in Developer Options.
   - Authorized connection status (run `adb devices` to check).
4. **Google Photos or ReVanced Photos** installed and logged in on the device.

### Setup & Run

1. Clone this repository to your computer:
   ```bash
   git clone https://github.com/shuklaneeraj/photo-backup-tool.git
   cd photo-backup-tool
   ```

2. Run the application backend:
   ```bash
   python3 server.py
   ```

3. Open your web browser and navigate to:
   ```
   http://localhost:8777/
   ```

4. Configure the tool settings in the settings panel (⚙️ icon):
   - **SSD Path**: Path to your local photo library (e.g., `/Volumes/THEDisk`).
   - **Batch Size (GB)**: Staging size limit (e.g. `10`).
   - **Phone Serial**: ADB serial of the target phone (e.g., `51c83fc`).
   - **App Package**: Package name of your Google Photos app (e.g., `app.revanced.android.photos` or `com.google.android.apps.photos`).
   - **Upload Wait Timeout**: Max seconds to wait for a batch upload (default: `28800` = 8 hours).

5. Click **Start Scan** to index the SSD. Once scanning finishes, click **Start Backup** to begin the automated run!

---

## File Structure

- [server.py](file:///Users/zebra/.gemini/antigravity/scratch/photo-backup-tool/server.py): Thread-safe Python server running the backup state machine, polling threads, and serving dashboard API endpoints.
- [index.html](file:///Users/zebra/.gemini/antigravity/scratch/photo-backup-tool/index.html): Responsive single-page web dashboard using CSS variables, real-time SSE (Server-Sent Events) subscription, and interactive charts/logs.

---

## Technical Details for Developers

### Threading Model

The backend runs a multi-threaded server architecture:
- **Server Thread**: Standard HTTP listener handling REST API calls.
- **Worker Thread**: State machine executing loop phases (Staging -> Media Scan -> Monitoring -> Cleanup).
- **Metrics Poller Thread**: Polls device metrics (temperature, charging status, USB connection drops, Wi-Fi link speed, and free storage stats) every 10 seconds to feed the dashboard.

### Real-Time Updates via Server-Sent Events (SSE)

The server exposes `GET /api/events` which streams structured JSON logs and state packets directly to the browser. This provides real-time UI updates without expensive polling.

---

## Troubleshooting

- **"Device Unauthorized" / "Host Key Verification Failed"**:
  Make sure you authorize the debugging dialog on your Android device when connecting the USB cable. Run `adb devices` to verify the phone status is `device` (not `unauthorized` or `offline`).
- **USB Drops / ADB Disconnected**:
  The dashboard contains a USB Quality counter tracking ADB reconnect drops. If it increases frequently, try using a higher-quality USB cable or cleaning the USB ports.
- **Temperature Throttling**:
  If the dashboard shows `Paused (Cooling down)`, your device is running hot (>43.0°C). This is normal when charging and uploading at high speeds. Let it rest; the script will resume automatically once it drops below 39.0°C.
