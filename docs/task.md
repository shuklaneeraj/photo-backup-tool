# Photo Backup Manager v2 — Build Tasks

## Phase 1: Core Architecture
- [x] Design state machine, threading model, component breakdown
- [x] Write AppState class (thread-safe, SSE broadcast, log management)
- [x] Write ADB helpers (run_adb, push_file with retry, check_connected, free_space)
- [x] Write UIAutomator helpers (dump_ui, parse_backup_status with regex)
- [x] Write network monitor (parse /proc/net/dev TX bytes for wlan0)

## Phase 2: Scanner & Batching
- [x] Implement scan_ssd() — walk THEDisk, find all 44,404 media files
- [x] Implement create_batches() — 10 GB batches, handle files > 10 GB
- [x] Load/save progress.json (atomic write, crash-safe)
- [x] Duplicate filename resolver (track conflicts during push)

## Phase 3: Backup Worker
- [x] push_batch() — adb push per file, track speed/progress, handle retries
- [x] inject_batch() — build inject_media.sh, push to phone, execute, cleanup
- [x] get_baseline_items() — UIAutomator dump before push, parse items_left
- [x] monitor_upload() — delta-based: wait for rise then return-to-baseline
- [x] stall_detection() — alert if items_left unchanged for 10+ min
- [x] wifi_detection() — alert if "Waiting for Wi-Fi" or "Backup is off"
- [x] cleanup_batch() — adb shell rm files from phone after confirmation
- [x] auto_launch_photos() — detect if Photos is in foreground, launch if not

## Phase 4: HTTP Server & SSE
- [x] All GET endpoints (status, progress, logs, batches, events)
- [x] All POST endpoints (scan, start, pause, resume, stop, confirm, dismiss-alert)
- [x] SSE handler (real-time push of status/log/progress/alert events)

## Phase 5: Dashboard (index.html)
- [x] CSS design system (dark theme, glassmorphism, variables)
- [x] Hero progress section (overall X/44404 files, GB progress bar, ETA)
- [x] Current batch panel (copy phase / inject phase / upload phase / cleanup phase)
- [x] Live upload counter (animated items_left countdown)
- [x] Network activity indicator
- [x] Batch timeline (all batches with status chips)
- [x] Live log console (scrollable, color-coded levels)
- [x] Alert banner (Wi-Fi warning, stall detection, ADB disconnected)
- [x] Final SSD format safety gate (confirmation modal, cannot be skipped)

## Phase 6: Verification
- [x] Test scan on /Volumes/THEDisk
- [x] Test adb push single file to 51c83fc
- [x] Test UIAutomator dump + parse backup status
- [x] Test inject_media.sh on real phone (confirm Photos sees files)
- [x] Test full mini-batch end-to-end (5 small files)
- [x] Confirm dashboard live updates work

## Phase 7: Advanced Monitoring & Safety
- [x] Extend AppState & update_phone_metrics to capture free space, staging stats, disconnect counts
- [x] Add check_thermal_cooldown hooks to push_batch and wait_for_upload
- [x] Update index.html structure to include RowBattery, RowWifi, RowUsb, and Phone Storage Card
- [x] Update index.html javascript state mapping and UI rendering logic
- [x] Verify functionality (logs, dashboard live updates, adb reconnection, thermal protection simulation)
