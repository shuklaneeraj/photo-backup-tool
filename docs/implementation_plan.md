# Implementation Plan: Advanced Device & Staging Monitoring Dashboard

This plan expands the Photo Backup Manager v2 dashboard to provide comprehensive monitoring for physical hardware safety, USB connection stability, Wi-Fi status, and staging directory consumption.

## User Review Required

> [!IMPORTANT]
> **Automatic Thermal Cooldown Safety Gate**: Physical devices running heavy backups (44,404 files, 191 GB) over Wi-Fi while charging get very hot. We propose adding an **automatic cooldown pause** when the phone's battery temperature exceeds **43.0°C**. The backup will pause, display a cooling alert, and automatically resume once the temperature drops below **39.0°C**.

> [!TIP]
> **Phone Storage & Staging Monitor**: We will display a live "Phone Storage" card alongside the "Mac Free" card. This tracks both the overall free space on the phone and the size/count of files currently waiting in the `/sdcard/DCIM/Camera` staging directory, giving you confirmation that temporary files are cleared after each batch.

---

## Proposed Changes

### Component 1: Server Backend (`server.py`)

We will update the backend state and background queries to fetch:
- **Phone Free Storage**: Live GB of free space on the phone.
- **Staging Directory Status**: File count and cumulative size (GB) currently in `/sdcard/DCIM/Camera`.
- **ADB Disconnection Counter**: Track how many times ADB connectivity was dropped or retried to monitor USB cable stability.
- **Thermal Safety Check**: Insert check-and-sleep hooks in `push_batch` and `wait_for_upload` loops.

#### [MODIFY] [server.py](file:///Users/zebra/.gemini/antigravity/scratch/photo-backup-tool/server.py)
- Expand `AppState` to include:
  - `phone_free_space_gb` (float or None)
  - `phone_staging_size_gb` (float)
  - `phone_staging_file_count` (int)
  - `phone_adb_disconnect_count` (int)
  - `thermal_cooldown_active` (bool)
- Update `AppState.update_phone_metrics()` to run `get_phone_free_space_gb()`, fetch staging folder size/count using `du` and `ls | wc -l`, and check connection status.
- Implement `check_thermal_cooldown()` utility to check if temperature is > 43.0°C and block execution (with SSE log updates) until temperature drops below 39.0°C.
- Hook `check_thermal_cooldown()` into `push_batch` and `wait_for_upload`.

---

### Component 2: Frontend Dashboard (`index.html`)

We will wire up the HTML rows, style them with modern visual components, and parse SSE messages to render all stats.

#### [MODIFY] [index.html](file:///Users/zebra/.gemini/antigravity/scratch/photo-backup-tool/index.html)
- **CSS Styles**:
  - Add `.monitoring-badge` and theme classes for temperature (`cool` / `warm` / `hot` 🥵).
  - Design a stylish **Wi-Fi Signal Strength indicator** (using custom icon colors or signal bars depending on RSSI).
  - Style the new **Phone Storage** card on the stats bar with a storage fill percentage indicator.
- **HTML Layout**:
  - Add a **Phone Storage Card** to the stats bar (displays: `Phone Free: 85.2 GB`, `Staging: 1.2 GB (120 files)`).
  - Add a **Device Status Details Row** in `.progress-details` including:
    - **Battery**: level, temp with alert badge, charging icon.
    - **Wi-Fi**: SSID, RSSI dBm, Link Speed.
    - **USB Connection Quality**: Reconnect count / status.
- **JavaScript Wiring**:
  - Map `phone_battery_level`, `phone_battery_temp`, `phone_battery_charging`, `phone_wifi_ssid`, `phone_wifi_rssi`, `phone_wifi_link_speed`, `phone_free_space_gb`, `phone_staging_size_gb`, `phone_staging_file_count`, `phone_adb_disconnect_count`, and `thermal_cooldown_active` to JavaScript's global `state`.
  - Update `updateUI()` to render these values dynamically with animations and alerts.

---

## Verification Plan

### Automated/Manual Tests
- **UI Validation**: Verify that the new rows and cards render with glassmorphism styling, correct icons, and responsive colors.
- **Metrics Polling Check**: Open `http://localhost:8777/api/status` manually or watch console to confirm the background thread caches and serves metrics every 10 seconds.
- **ADB Unplug Test**: Disconnect USB cable momentarily to verify that the USB quality indicator shows offline, increments the disconnect counter, and shows the banner alert.
- **Thermal Safety Simulation**: Trigger a temporary test threshold of 35.0°C to verify the transfer pauses, logs the cooldown notice, and resumes once cooled.
