#!/usr/bin/env python3
"""
Photo Backup Manager v2 — Server
Batch-uploads photos from an external SSD to Google Photos via physical Android device.
Zero external dependencies — uses only Python standard library.
"""

import http.server
import json
import os
import pathlib
import queue
import re
import socketserver
import subprocess
import sys
import threading
import time
import shutil
from datetime import datetime

# ─── Constants ────────────────────────────────────────────────────────────────

VERSION = "2.0.0"
PORT = 8777
PROGRESS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "progress.json")
INDEX_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")

PHOTO_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp",
    ".tiff", ".tif", ".raw", ".cr2", ".nef", ".arw", ".dng", ".rw2",
    ".orf", ".sr2", ".pef", ".raf",
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".avi", ".mkv", ".3gp", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg",
}
MEDIA_EXTENSIONS = PHOTO_EXTENSIONS | VIDEO_EXTENSIONS

DEFAULT_CONFIG = {
    "ssd_path": "/Volumes/THEDisk",
    "batch_size_gb": 10.0,
    "adb_path": "adb",
    "android_shared_dir": "/sdcard/DCIM/Camera",
    "emulator_serial": "51c83fc",
    "app_package": "app.revanced.android.photos",
    "upload_wait_timeout_sec": 28800,
    "auto_confirm_upload": False,
}

# ─── Global State ─────────────────────────────────────────────────────────────

class AppState:
    """Thread-safe application state."""

    def __init__(self):
        self.lock = threading.RLock()
        self.config = dict(DEFAULT_CONFIG)
        self.state = "setup"
        self.files = {}
        self.batches = []
        self.current_batch_index = -1
        self.total_files = 0
        self.total_size = 0
        self.completed_files = 0
        self.completed_size = 0
        self.failed_files = 0
        self.skipped_files = 0
        self.logs = []
        self.upload_signals = []
        self.sse_clients = []
        self.stop_requested = False
        self.pause_requested = False
        self.batch_confirmed = False
        self.batch_skipped = False
        self.worker_thread = None
        self.scan_thread = None
        
        # New fields for Physical Phone v2
        self.current_push_file = ""
        self.current_push_file_index = 0
        self.current_push_file_total = 0
        self.scan_progress = {"file": "", "index": 0, "total": 0}
        self.upload_status_text = "Idle"
        self.alert_text = None
        self.wlan0_tx_speed = 0.0
        
        # Phone Metrics Cache
        self.last_phone_metrics_time = 0.0
        self.phone_battery_level = None
        self.phone_battery_temp = None
        self.phone_battery_charging = False
        self.phone_wifi_ssid = None
        self.phone_wifi_rssi = None
        self.phone_wifi_link_speed = None
        self.phone_free_space_gb = None
        self.phone_staging_size_gb = 0.0
        self.phone_staging_file_count = 0
        self.phone_adb_disconnect_count = 0
        self.last_adb_ok = True
        self.thermal_cooldown_active = False

    def update_phone_metrics(self):
        now = time.time()
        # Rate limit ADB queries to once every 10 seconds to avoid CPU overhead
        if now - self.last_phone_metrics_time < 10:
            return
            
        self.last_phone_metrics_time = now
        try:
            # Query ADB status and track disconnects
            adb_ok, adb_msg = check_adb_connection()
            if not adb_ok:
                if getattr(self, 'last_adb_ok', True):
                    self.phone_adb_disconnect_count += 1
                self.last_adb_ok = False
            else:
                self.last_adb_ok = True

            # Query Battery Status
            level, temp, charging = get_phone_battery_status()
            self.phone_battery_level = level
            self.phone_battery_temp = temp
            self.phone_battery_charging = charging
            
            # Query Wi-Fi Status
            ssid, rssi, speed = get_phone_wifi_status()
            self.phone_wifi_ssid = ssid
            self.phone_wifi_rssi = rssi
            self.phone_wifi_link_speed = speed

            # Query Phone Free Storage
            self.phone_free_space_gb = get_phone_free_space_gb()

            # Query Phone Staging Stats
            target_dir = self.config.get("android_shared_dir", "/sdcard/DCIM/Camera")
            staging_size_gb = 0.0
            staging_count = 0
            ok, out, err = run_adb("shell", "du", "-sk", target_dir)
            if ok and out:
                parts = out.split()
                if parts:
                    try:
                        staging_size_gb = int(parts[0]) / (1024 * 1024)
                    except ValueError:
                        pass
            ok, out, err = run_adb("shell", f"ls {target_dir} | wc -l")
            if ok and out:
                try:
                    staging_count = int(out.strip())
                except ValueError:
                    pass
            self.phone_staging_size_gb = staging_size_gb
            self.phone_staging_file_count = staging_count
        except Exception:
            pass

    def add_log(self, level, message):
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        }
        with self.lock:
            self.logs.append(entry)
            if len(self.logs) > 500:
                self.logs = self.logs[-500:]
        self.broadcast_sse("log", entry)
        print(f"[{entry['level']}] {entry['message']}")

    def add_upload_signal(self, signal_type, message):
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "type": signal_type,
            "message": message,
        }
        with self.lock:
            self.upload_signals.append(entry)
            if len(self.upload_signals) > 100:
                self.upload_signals = self.upload_signals[-100:]
        self.broadcast_sse("upload_signal", entry)

    def broadcast_sse(self, event_type, data):
        msg = f"event: {event_type}\ndata: {json.dumps(data)}\n\n"
        dead = []
        with self.lock:
            for q in self.sse_clients:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self.sse_clients.remove(q)

    def broadcast_status(self):
        self.broadcast_sse("status", self.get_status())

    def broadcast_progress(self):
        self.broadcast_sse("progress", self.get_progress())

    def get_status(self):
        with self.lock:
            # Query battery and Wi-Fi parameters (throttled internally via cache)
            self.update_phone_metrics()
            
            batch_info = None
            if 0 <= self.current_batch_index < len(self.batches):
                batch = self.batches[self.current_batch_index]
                batch_files = []
                for fp in batch.get("files", []):
                    file_info = self.files.get(fp, {})
                    batch_files.append({
                        "path": fp,
                        "name": os.path.basename(fp),
                        "size": file_info.get("size", 0),
                        "status": file_info.get("status", "pending"),
                    })
                batch_info = {
                    "index": self.current_batch_index,
                    "total_batches": len(self.batches),
                    "files": batch_files[:50],
                    "total_files_in_batch": len(batch.get("files", [])),
                    "total_size": batch.get("total_size", 0),
                    "status": batch.get("status", "pending"),
                }
            host_free_gb = 0.0
            try:
                total, used, free = shutil.disk_usage("/")
                host_free_gb = free / (1024 * 1024 * 1024)
            except Exception:
                pass

            return {
                "state": self.state,
                "current_batch": batch_info,
                "push_progress": {
                    "file": self.current_push_file,
                    "file_index": self.current_push_file_index,
                    "file_total": self.current_push_file_total,
                },
                "scan_progress": self.scan_progress,
                "upload_status_text": self.upload_status_text,
                "alert_text": self.alert_text,
                "wlan0_tx_speed": self.wlan0_tx_speed,
                "phone_battery_level": self.phone_battery_level,
                "phone_battery_temp": self.phone_battery_temp,
                "phone_battery_charging": self.phone_battery_charging,
                "phone_wifi_ssid": self.phone_wifi_ssid,
                "phone_wifi_rssi": self.phone_wifi_rssi,
                "phone_wifi_link_speed": self.phone_wifi_link_speed,
                "phone_free_space_gb": self.phone_free_space_gb,
                "phone_staging_size_gb": self.phone_staging_size_gb,
                "phone_staging_file_count": self.phone_staging_file_count,
                "phone_adb_disconnect_count": self.phone_adb_disconnect_count,
                "thermal_cooldown_active": self.thermal_cooldown_active,
                "host_free_gb": host_free_gb,
            }

    def get_progress(self):
        with self.lock:
            return {
                "total_files": self.total_files,
                "total_size": self.total_size,
                "completed_files": self.completed_files,
                "completed_size": self.completed_size,
                "failed_files": self.failed_files,
                "skipped_files": self.skipped_files,
                "total_batches": len(self.batches),
                "current_batch_index": self.current_batch_index,
                "percent": round((self.completed_size / self.total_size * 100) if self.total_size > 0 else 0, 1),
            }

    def get_batches(self):
        with self.lock:
            result = []
            for i, b in enumerate(self.batches):
                result.append({
                    "id": i,
                    "number": i + 1,
                    "file_count": len(b.get("files", [])),
                    "files": len(b.get("files", [])),
                    "size": b.get("total_size", 0),
                    "total_size": b.get("total_size", 0),
                    "status": b.get("status", "pending"),
                    "started_at": b.get("started_at", ""),
                    "completed_at": b.get("completed_at", ""),
                    "duration": b.get("duration", "—"),
                })
            return result

    def save_progress(self):
        with self.lock:
            data = {
                "config": self.config,
                "stats": {
                    "total_files": self.total_files,
                    "total_size": self.total_size,
                    "completed_files": self.completed_files,
                    "completed_size": self.completed_size,
                    "failed_files": self.failed_files,
                    "skipped_files": self.skipped_files,
                    "current_batch_index": self.current_batch_index,
                },
                "files": self.files,
                "batches": [{
                    "total_size": b["total_size"],
                    "status": b["status"],
                    "files": b["files"],
                    "started_at": b.get("started_at", ""),
                    "completed_at": b.get("completed_at", ""),
                    "duration": b.get("duration", "—"),
                } for b in self.batches],
            }
        try:
            tmp = PROGRESS_FILE + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, PROGRESS_FILE)
        except Exception as e:
            self.add_log("ERROR", f"Failed to save progress: {e}")

    def load_progress(self):
        if not os.path.exists(PROGRESS_FILE):
            return False
        try:
            with open(PROGRESS_FILE, "r") as f:
                data = json.load(f)
            with self.lock:
                self.config.update(data.get("config", {}))
                
                # Auto-migrate from old MuMu settings if physical device 51c83fc is connected
                if self.config.get("emulator_serial") == "emulator-5554" or not self.config.get("emulator_serial"):
                    try:
                        res = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=5)
                        if "51c83fc" in res.stdout:
                            self.config["emulator_serial"] = "51c83fc"
                            self.config["adb_path"] = "adb"
                            self.config["batch_size_gb"] = 10.0
                            self.config["app_package"] = "app.revanced.android.photos"
                            self.config["android_shared_dir"] = "/sdcard/DCIM/Camera"
                    except Exception:
                        pass
                
                stats = data.get("stats", {})
                self.total_files = stats.get("total_files", 0)
                self.total_size = stats.get("total_size", 0)
                self.completed_files = stats.get("completed_files", 0)
                self.completed_size = stats.get("completed_size", 0)
                self.failed_files = stats.get("failed_files", 0)
                self.skipped_files = stats.get("skipped_files", 0)
                self.current_batch_index = stats.get("current_batch_index", -1)
                self.files = data.get("files", {})
                self.batches = data.get("batches", [])
                if self.total_files > 0:
                    self.state = "ready"
            self.add_log("INFO", f"Loaded progress: {self.completed_files}/{self.total_files} files completed")
            return True
        except Exception as e:
            self.add_log("ERROR", f"Failed to load progress: {e}")
            return False


app_state = AppState()

# ─── ADB Helpers ──────────────────────────────────────────────────────────────

def run_adb(*args, timeout=30):
    adb_bin = app_state.config.get("adb_path") or "adb"
    serial = app_state.config.get("emulator_serial")
    
    cmd = [adb_bin]
    if serial:
        cmd += ["-s", serial]
    cmd += list(args)
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if result.returncode == 0:
            return True, result.stdout.strip(), result.stderr.strip()
        else:
            # Fallback to system-wide adb command if customized path failed
            if adb_bin != "adb":
                fallback_cmd = ["adb"]
                if serial:
                    fallback_cmd += ["-s", serial]
                fallback_cmd += list(args)
                try:
                    res = subprocess.run(fallback_cmd, capture_output=True, text=True, timeout=timeout)
                    if res.returncode == 0:
                        return True, res.stdout.strip(), res.stderr.strip()
                except Exception:
                    pass
            return False, result.stdout.strip(), result.stderr.strip()
    except subprocess.TimeoutExpired:
        return False, "", "Command timed out"
    except FileNotFoundError:
        if adb_bin != "adb":
            try:
                fallback_cmd = ["adb"]
                if serial:
                    fallback_cmd += ["-s", serial]
                fallback_cmd += list(args)
                res = subprocess.run(fallback_cmd, capture_output=True, text=True, timeout=timeout)
                return res.returncode == 0, res.stdout.strip(), res.stderr.strip()
            except Exception as e:
                return False, "", str(e)
        return False, "", f"ADB not found"
    except Exception as e:
        return False, "", str(e)


def check_adb_connection():
    ok, out, err = run_adb("get-state")
    if ok and out == "device":
        return True, "Connected"
    
    ok, out, err = run_adb("devices")
    if ok:
        serial = app_state.config.get("emulator_serial", "51c83fc")
        if serial in out:
            if "device" in out:
                return True, "Connected"
            elif "offline" in out:
                return False, "Phone is offline"
            elif "unauthorized" in out:
                return False, "Phone is unauthorized (accept RSA fingerprint on screen)"
    return False, f"Not connected: {err or out or 'Device not found'}"


def check_photos_package():
    package = app_state.config.get("app_package", "app.revanced.android.photos")
    ok, out, err = run_adb("shell", "pm", "path", package)
    if ok and out:
        return True, package
    # Check fallback package
    ok, out, err = run_adb("shell", "pm", "path", "com.google.android.apps.photos")
    if ok and out:
        return True, "com.google.android.apps.photos"
    return False, f"Could not find ReVanced Photos ({package}) or standard Google Photos on phone"


def get_phone_free_space_gb():
    target_dir = app_state.config.get("android_shared_dir", "/sdcard/DCIM/Camera")
    ok, out, err = run_adb("shell", "df", "-k", target_dir)
    if not ok:
        ok, out, err = run_adb("shell", "df", "-k", "/sdcard")
    if not ok:
        return None
    lines = out.splitlines()
    if len(lines) < 2:
        return None
    parts = lines[1].split()
    if len(parts) >= 4:
        try:
            available_kb = int(parts[3])
            return available_kb / (1024 * 1024)
        except ValueError:
            pass
    return None


def get_wlan0_tx_bytes():
    ok, out, err = run_adb("shell", "cat", "/proc/net/dev")
    if not ok:
        return None
    for line in out.splitlines():
        if "wlan0:" in line:
            parts = line.split()
            if len(parts) > 9:
                try:
                    return int(parts[9])
                except ValueError:
                    pass
    return None


def get_phone_battery_status():
    ok, out, err = run_adb("shell", "dumpsys", "battery")
    if not ok:
        return None, None, False
    level = None
    temp = None
    charging = False
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("level:"):
            try:
                level = int(line.split(":")[1].strip())
            except ValueError:
                pass
        elif line.startswith("temperature:"):
            try:
                temp = int(line.split(":")[1].strip()) / 10.0
            except ValueError:
                pass
        elif line.startswith("status:"):
            try:
                status_val = int(line.split(":")[1].strip())
                charging = status_val in (2, 5)
            except ValueError:
                pass
    return level, temp, charging


def get_phone_wifi_status():
    ok, out, err = run_adb("shell", "dumpsys", "wifi")
    if not ok:
        return None, None, None
    ssid = None
    rssi = None
    link_speed = None
    for line in out.splitlines():
        if "mWifiInfo" in line:
            ssid_match = re.search(r'SSID: "([^"]+)"', line)
            if ssid_match:
                ssid = ssid_match.group(1)
            rssi_match = re.search(r'RSSI: (-?\d+)', line)
            if rssi_match:
                try:
                    rssi = int(rssi_match.group(1))
                except ValueError:
                    pass
            speed_match = re.search(r'Link speed: (\d+Mbps)', line)
            if speed_match:
                link_speed = speed_match.group(1)
            break
    return ssid, rssi, link_speed


def parse_backup_status(xml_content):
    if not xml_content:
        return None, "No UI XML content"
        
    xml_content = xml_content.replace("&#10;", "\n").replace("&amp;", "&")
    
    # Try match 3-line format:
    # content-desc="Signed in as ...\nBacking up...\nAccount and settings."
    match = re.search(r'content-desc="Signed in as ([^\n\"]+)\n([^\n\"]+)\nAccount and settings\."', xml_content)
    if match:
        email = match.group(1).strip()
        status_line = match.group(2).strip()
        return email, status_line
        
    # Check desc lists
    descs = re.findall(r'content-desc="([^"]+)"', xml_content)
    for desc in descs:
        if "Account and settings" in desc or "Signed in as" in desc:
            lines = [l.strip() for l in desc.split("\n") if l.strip()]
            if len(lines) >= 3:
                return lines[0].replace("Signed in as ", ""), lines[1]
            elif len(lines) == 2:
                return "Unknown", lines[0]
            return "Unknown", desc
            
    # Sub-strings checks anywhere in XML
    if "Backup complete" in xml_content:
        return "Unknown", "Backup complete"
    if "Waiting for Wi-Fi" in xml_content:
        return "Unknown", "Waiting for Wi-Fi"
    if "Backup is off" in xml_content:
        return "Unknown", "Backup is off"
    if "Backing up" in xml_content:
        match_left = re.search(r'Backing up…?\s*(\d+)\s*items?\s*left', xml_content)
        if match_left:
            return "Unknown", f"Backing up… {match_left.group(1)} items left"
        return "Unknown", "Backing up…"
        
    return None, "Google Photos UI not active"


def check_thermal_cooldown():
    """Checks battery temperature and blocks if it exceeds 43.0 C until it cools below 39.0 C."""
    app_state.update_phone_metrics()
    
    if app_state.phone_battery_temp is not None and app_state.phone_battery_temp > 43.0:
        app_state.thermal_cooldown_active = True
        prev_state = app_state.state
        app_state.state = "paused"
        app_state.add_log("WARNING", f"🔥 Thermal Safety: Phone battery is too hot ({app_state.phone_battery_temp}°C). Pausing for cooldown...")
        app_state.alert_text = f"Thermal Protection: Phone is too hot ({app_state.phone_battery_temp}°C). Waiting for cooldown..."
        app_state.broadcast_status()
        
        while app_state.phone_battery_temp is not None and app_state.phone_battery_temp > 39.0:
            if app_state.stop_requested:
                break
            time.sleep(10)
            # Force update metrics ignoring cache interval by overriding time
            app_state.last_phone_metrics_time = 0.0
            app_state.update_phone_metrics()
            app_state.broadcast_status()
            
        app_state.thermal_cooldown_active = False
        app_state.alert_text = None
        app_state.state = prev_state
        app_state.add_log("SUCCESS", f"❄️ Phone cooled down to {app_state.phone_battery_temp}°C. Resuming backup.")
        app_state.broadcast_status()


def adb_trigger_media_scan(remote_dir, batch_files=None):
    if not batch_files:
        return
    # Filter out verified files
    batch_files = [fp for fp in batch_files if app_state.files.get(fp, {}).get("status") != "verified"]
    if not batch_files:
        return

    total_files = len(batch_files)
    app_state.add_log("INFO", f"Triggering system media scan for {total_files} files...")
    app_state.add_upload_signal("media_scan", f"Triggering system media scan for {total_files} files in DCIM/Camera...")

    # Canonicalize the directory path for the MediaProvider
    canonical_dir = remote_dir.replace("/sdcard/", "/storage/emulated/0/")
    
    # Run the official, modern content call method to recursively scan the folder
    ok, out, err = run_adb("shell", "content", "call", "--uri", "content://media", "--method", "scan_file", "--arg", canonical_dir)
    if not ok:
        app_state.add_log("WARNING", f"Directory media scan method call failed: {err or out}. Trying legacy broadcast fallback...")
        # Fallback to legacy broadcast
        run_adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_VOLUME", "-d", f"file://{canonical_dir}")
    
    with app_state.lock:
        app_state.scan_progress = {"file": "Complete", "index": total_files, "total": total_files}
    app_state.broadcast_status()
    app_state.add_log("SUCCESS", f"Finished MediaProvider directory scan for {total_files} files.")


# ─── Scanner ──────────────────────────────────────────────────────────────────

def scan_ssd():
    app_state.state = "scanning"
    app_state.broadcast_status()
    app_state.add_log("INFO", f"Scanning {app_state.config['ssd_path']} for media files...")

    ssd_path = app_state.config["ssd_path"]
    if not os.path.isdir(ssd_path):
        app_state.add_log("ERROR", f"SSD path not found: {ssd_path}")
        app_state.state = "error"
        app_state.broadcast_status()
        return

    files_found = {}
    total_size = 0
    scan_count = 0

    for root, dirs, files in os.walk(ssd_path):
        dirs[:] = [d for d in dirs if d not in {"$RECYCLE.BIN", "System Volume Information", ".Spotlight-V100", ".Trashes"}]
        for fname in files:
            ext = os.path.splitext(fname)[1].lower()
            if ext in MEDIA_EXTENSIONS:
                full_path = os.path.join(root, fname)
                try:
                    size = os.path.getsize(full_path)
                except OSError:
                    continue

                # Preserve verified status from previous run
                existing = app_state.files.get(full_path)
                if existing and existing.get("status") == "verified":
                    files_found[full_path] = existing
                else:
                    files_found[full_path] = {
                        "size": size,
                        "status": "pending",
                        "batch": -1,
                    }
                total_size += size
                scan_count += 1
                
                if scan_count % 2000 == 0:
                    with app_state.lock:
                        app_state.scan_progress = {"file": fname, "index": scan_count, "total": 0}
                    app_state.broadcast_status()

    with app_state.lock:
        app_state.files = files_found
        app_state.total_files = len(files_found)
        app_state.total_size = total_size
        app_state.completed_files = sum(1 for f in files_found.values() if f["status"] == "verified")
        app_state.completed_size = sum(f["size"] for f in files_found.values() if f["status"] == "verified")

    app_state.add_log("SUCCESS", f"Scan complete: {scan_count} media files found")
    create_batches()

    app_state.state = "ready"
    app_state.broadcast_status()
    app_state.broadcast_progress()
    app_state.save_progress()


def create_batches():
    batch_size_bytes = app_state.config["batch_size_gb"] * 1024 * 1024 * 1024
    pending_files = [
        (path, info) for path, info in app_state.files.items()
        if info["status"] == "pending"
    ]
    pending_files.sort(key=lambda x: x[0])

    batches = []
    current_batch_files = []
    current_batch_size = 0

    for path, info in pending_files:
        file_size = info["size"]
        if current_batch_size + file_size > batch_size_bytes and current_batch_files:
            batches.append({
                "files": current_batch_files,
                "total_size": current_batch_size,
                "status": "pending",
            })
            current_batch_files = []
            current_batch_size = 0

        current_batch_files.append(path)
        current_batch_size += file_size
        info["batch"] = len(batches)

    if current_batch_files:
        batches.append({
            "files": current_batch_files,
            "total_size": current_batch_size,
            "status": "pending",
        })

    with app_state.lock:
        app_state.batches = batches
        app_state.current_batch_index = -1
        for i, b in enumerate(batches):
            if b["status"] == "pending":
                app_state.current_batch_index = i
                break

    app_state.add_log("INFO", f"Created {len(batches)} batches of ~{app_state.config['batch_size_gb']:.1f} GB each")


# ─── Backup Worker ────────────────────────────────────────────────────────────

def push_batch(batch_index):
    batch = app_state.batches[batch_index]
    # Filter files that are not verified
    files = [fp for fp in batch["files"] if app_state.files.get(fp, {}).get("status") != "verified"]
    if not files:
        app_state.add_log("INFO", f"All files in Batch {batch_index + 1} are already verified. Skipping push.")
        return True
    remote_dir = app_state.config.get("android_shared_dir", "/sdcard/DCIM/Camera")
    
    app_state.add_log("INFO", "Checking phone storage before pushing...")
    free_space_gb = get_phone_free_space_gb()
    batch_size_gb = batch["total_size"] / (1024 * 1024 * 1024)
    app_state.add_upload_signal("media_scan", f"Batch {batch_index + 1}: Staging {len(files)} files ({batch_size_gb:.1f} GB) to phone...")
    
    if free_space_gb is not None:
        app_state.add_log("INFO", f"Phone space available: {free_space_gb:.1f} GB. Batch size: {batch_size_gb:.1f} GB")
        if free_space_gb < batch_size_gb + 2.0:
            app_state.add_log("ERROR", f"Insufficient phone space. Available: {free_space_gb:.1f} GB, Needed: {batch_size_gb + 2.0:.1f} GB")
            app_state.state = "error"
            app_state.alert_text = "Insufficient storage space on phone!"
            app_state.broadcast_status()
            return False
    else:
        app_state.add_log("WARNING", "Unable to retrieve phone storage level. Proceeding...")

    app_state.state = "pushing"
    app_state.add_log("INFO", f"Pushing {len(files)} files directly to phone...")
    
    with app_state.lock:
        app_state.current_push_file_total = len(files)
        app_state.current_push_file_index = 0
        
    run_adb("shell", "mkdir", "-p", remote_dir)
    
    pushed_names = set()
    for i, file_path in enumerate(files):
        check_thermal_cooldown()
        if app_state.stop_requested or app_state.pause_requested:
            return False
            
        fname = os.path.basename(file_path)
        basename, ext = os.path.splitext(fname)
        
        # Resolve collisions
        if fname in pushed_names:
            fname = f"{basename}_{i}{ext}"
        pushed_names.add(fname)
        
        with app_state.lock:
            app_state.current_push_file = fname
            app_state.current_push_file_index = i
            if file_path in app_state.files:
                app_state.files[file_path]["remote_name"] = fname
        app_state.broadcast_status()
        
        remote_path = f"{remote_dir}/{fname}"
        
        # Copy file to phone with 3 retries
        copied = False
        for attempt in range(3):
            ok, out, err = run_adb("push", file_path, remote_path, timeout=90)
            if ok:
                copied = True
                break
            app_state.add_log("WARNING", f"Retry {attempt + 1} for {fname} push: {err or out}")
            time.sleep(1)
            
        if not copied:
            app_state.add_log("ERROR", f"Failed to push {fname} after 3 attempts.")
            app_state.state = "error"
            app_state.broadcast_status()
            return False
            
        with app_state.lock:
            if file_path in app_state.files:
                app_state.files[file_path]["status"] = "pushed"
                
        if (i + 1) % 50 == 0 or (i + 1) == len(files):
            app_state.add_log("INFO", f"Staged {i + 1}/{len(files)}: {fname}")
            
    with app_state.lock:
        app_state.current_push_file = ""
        
    app_state.add_log("SUCCESS", f"Staged all {len(files)} files on phone.")
    return True


def wait_for_upload(batch_index):
    batch = app_state.batches[batch_index]
    batch_size_gb = batch["total_size"] / (1024 * 1024 * 1024)
    timeout = app_state.config.get("upload_wait_timeout_sec", 3600)
    
    start_time = time.time()
    tx_baseline = get_wlan0_tx_bytes()
    last_tx_bytes = tx_baseline
    last_tx_time = time.time()
    
    max_items_left_observed = 0
    last_items_left_change_time = time.time()
    last_items_left = None
    
    soak_time = max(120.0, 30.0 * batch_size_gb) # min 2 min, 30s/GB
    
    package = app_state.config.get("app_package", "app.revanced.android.photos")
    app_state.add_log("INFO", f"Opening app: {package}...")
    run_adb("shell", "monkey", "-p", package, "1")
    
    app_state.add_log("INFO", f"Monitoring backup progress. Required soak: {soak_time:.0f}s")
    
    poll_interval = 30
    last_pushed_status = None
    has_seen_active_backup = False
    
    while True:
        check_thermal_cooldown()
        if app_state.stop_requested or app_state.batch_confirmed or app_state.batch_skipped:
            break
            
        while app_state.pause_requested:
            if app_state.stop_requested:
                break
            app_state.state = "paused"
            app_state.broadcast_status()
            time.sleep(1)
            
        if app_state.state == "paused":
            app_state.state = "waiting_upload"
            app_state.broadcast_status()
            
        # Ensure Photos app is in the foreground
        ok, out, err = run_adb("shell", "dumpsys", "activity", "activities")
        if ok and package not in out:
            app_state.add_log("INFO", f"Bringing {package} back to foreground...")
            run_adb("shell", "monkey", "-p", package, "1")
            time.sleep(3)
            
        # Measure wlan0 network speed
        current_tx = get_wlan0_tx_bytes()
        now = time.time()
        if current_tx is not None and last_tx_bytes is not None:
            time_diff = now - last_tx_time
            tx_diff = current_tx - last_tx_bytes
            if time_diff > 0:
                speed_bps = tx_diff / time_diff
                with app_state.lock:
                    app_state.wlan0_tx_speed = speed_bps
                if tx_diff > 1024 * 1024:
                    app_state.add_log("DEBUG", f"Upload rate: {format_bytes(speed_bps)}/s")
            last_tx_bytes = current_tx
            last_tx_time = now
            
        # Dump UIAutomator XML and parse status
        xml_path = "/sdcard/ui_status.xml"
        ok_dump, out_dump, err_dump = run_adb("shell", "uiautomator", "dump", xml_path, timeout=20)
        
        status_line = "Unknown"
        if ok_dump:
            ok_cat, out_xml, err_cat = run_adb("shell", "cat", xml_path)
            if ok_cat:
                email, status_line = parse_backup_status(out_xml)
                
        with app_state.lock:
            app_state.upload_status_text = status_line
            
        if status_line != last_pushed_status:
            last_pushed_status = status_line
            sig_type = "upload_progress"
            if "complete" in status_line or "0 items" in status_line:
                sig_type = "upload_complete"
            elif "Wi-Fi" in status_line or "off" in status_line:
                sig_type = "backup_notification"
            
            app_state.add_upload_signal(sig_type, f"Google Photos: {status_line}")
            app_state.add_log("INFO", f"Google Photos: {status_line}")
        else:
            print(f"[DEBUG] Google Photos App Status: {status_line}")
            
        app_state.broadcast_status()
        
        # Analyze status info
        if "Backing up" in status_line:
            has_seen_active_backup = True
            match = re.search(r'Backing up…?\s*(\d+)\s*items?\s*left', status_line)
            if match:
                items_left = int(match.group(1))
                max_items_left_observed = max(max_items_left_observed, items_left)
                
                if last_items_left is not None:
                    if items_left != last_items_left:
                        last_items_left_change_time = now
                        last_items_left = items_left
                else:
                    last_items_left = items_left
                    last_items_left_change_time = now
                    
                # Stall detection (10 mins)
                if now - last_items_left_change_time > 600:
                    app_state.add_log("WARNING", f"Backup stalled at {items_left} items left.")
                    app_state.alert_text = f"Backup stalled at {items_left} items."
                    app_state.broadcast_status()
                else:
                    if app_state.alert_text:
                        app_state.alert_text = None
                        app_state.broadcast_status()
                        
        elif "Backup complete" in status_line or "0 items left" in status_line or "Signed in as" in status_line:
            elapsed = now - start_time
            tx_total_diff = (current_tx - tx_baseline) if (current_tx is not None and tx_baseline is not None) else 0
            tx_total_gb = tx_total_diff / (1024 * 1024 * 1024)
            
            can_proceed = has_seen_active_backup or elapsed >= 300
            
            app_state.add_log("INFO", f"Verification checklist check: soak {elapsed:.0f}/{soak_time:.0f}s, active_seen: {has_seen_active_backup}, TX: {tx_total_gb:.3f} GB")
            
            soak_ok = elapsed >= soak_time and can_proceed
            network_ok = tx_total_diff > 10 * 1024 * 1024 or max_items_left_observed == 0
            
            if soak_ok and network_ok:
                app_state.add_log("SUCCESS", "Upload confirmed! Proceeding automatically.")
                with app_state.lock:
                    app_state.batch_confirmed = True
                break
            else:
                if not soak_ok:
                    app_state.add_log("INFO", f"Waiting for soak time: {(soak_time - elapsed):.0f}s remaining.")
                if not network_ok:
                    app_state.add_log("WARNING", "Zero/low network traffic detected since start. Waiting...")
                    
        elif "Waiting for Wi-Fi" in status_line:
            app_state.add_log("WARNING", "ReVanced Photos is waiting for Wi-Fi connection!")
            app_state.alert_text = "Waiting for Wi-Fi. Check phone connection."
            app_state.broadcast_status()
            
        elif "Backup is off" in status_line:
            app_state.add_log("ERROR", "Backup is turned off in ReVanced Photos!")
            app_state.alert_text = "Backup is off. Turn it on in the app."
            app_state.broadcast_status()
            
        if now - start_time > timeout:
            app_state.add_log("ERROR", "Wait for upload timed out. Aborting batch...")
            app_state.alert_text = "Backup session timed out."
            app_state.broadcast_status()
            raise TimeoutError("Wait for upload timed out.")
            
        # Poll Sleep
        for _ in range(poll_interval):
            if app_state.stop_requested or app_state.batch_confirmed or app_state.batch_skipped or app_state.pause_requested:
                break
            time.sleep(1)


def cleanup_phone_batch(batch_files):
    # Filter out verified files
    batch_files = [fp for fp in batch_files if app_state.files.get(fp, {}).get("status") != "verified"]
    if not batch_files:
        return
    remote_dir = app_state.config.get("android_shared_dir", "/sdcard/DCIM/Camera")
    app_state.add_log("INFO", f"Cleaning {len(batch_files)} batch files from phone...")
    app_state.add_upload_signal("media_scan", f"Cleaning up {len(batch_files)} staging files from phone...")
    
    for i, fp in enumerate(batch_files):
        file_info = app_state.files.get(fp, {})
        fname = file_info.get("remote_name") or os.path.basename(fp)
        remote_path = f"{remote_dir}/{fname}"
        
        ok, out, err = run_adb("shell", "rm", f'"{remote_path}"')
        if not ok:
            app_state.add_log("WARNING", f"Failed to delete {fname} on phone: {err or out}")
            
    # Force MediaProvider removal in batch (extremely fast)
    app_state.add_log("INFO", "Cleaning MediaProvider database entries in batch...")
    try:
        run_adb("shell", "content", "delete", "--uri", "content://media/external/images/media", "--where", f"\"_data LIKE '{remote_dir}/%'\"")
        run_adb("shell", "content", "delete", "--uri", "content://media/external/video/media", "--where", f"\"_data LIKE '{remote_dir}/%'\"")
        app_state.add_log("SUCCESS", "Batch MediaProvider database entries cleaned.")
    except Exception as e:
        app_state.add_log("WARNING", f"Media DB cleanup error: {e}")
            
    app_state.add_log("SUCCESS", f"Phone cleanup finished.")


def backup_worker():
    app_state.add_log("INFO", "🚀 Starting Backup Manager Worker Loop...")
    app_state.state = "running"
    
    try:
        while True:
            if app_state.stop_requested:
                break
                
            batch_index = -1
            with app_state.lock:
                for i in range(len(app_state.batches)):
                    if app_state.batches[i]["status"] == "pending":
                        batch_index = i
                        break
                        
            if batch_index == -1:
                app_state.state = "completed"
                app_state.add_log("SUCCESS", "🎉 ALL BATCHES BACKED UP SUCCESSFULLY!")
                break
                
            batch = app_state.batches[batch_index]
            
            # Check if all files in this batch are already verified
            pending_files = [fp for fp in batch["files"] if app_state.files.get(fp, {}).get("status") != "verified"]
            if not pending_files:
                app_state.add_log("INFO", f"Batch {batch_index + 1} is already fully completed/verified. Skipping.")
                batch["status"] = "completed"
                app_state.save_progress()
                app_state.broadcast_progress()
                continue
                
            with app_state.lock:
                app_state.current_batch_index = batch_index
                app_state.batch_confirmed = False
                app_state.batch_skipped = False
                app_state.alert_text = None
                app_state.upload_status_text = "Staging"
                
            # Log starting time
            batch["started_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            start_time = time.time()
            
            # Phase 1: Push
            success = push_batch(batch_index)
            if not success:
                if app_state.state == "error":
                    break
                continue
                
            # Phase 2: MediaProvider inject
            adb_trigger_media_scan(app_state.config["android_shared_dir"], batch["files"])
            
            # Phase 3: Wait Upload
            app_state.state = "waiting_upload"
            app_state.broadcast_status()
            
            wait_for_upload(batch_index)
            
            if app_state.stop_requested:
                break
                
            if app_state.batch_skipped:
                batch["status"] = "skipped"
                app_state.save_progress()
                app_state.broadcast_progress()
                continue
                
            # Phase 4: Clean
            app_state.state = "cleaning"
            app_state.broadcast_status()
            
            cleanup_phone_batch(batch["files"])
            
            # Finalize status
            batch["status"] = "completed"
            batch["completed_at"] = datetime.now().strftime("%H:%M:%S")
            duration_sec = int(time.time() - start_time)
            batch["duration"] = f"{duration_sec // 60}m {duration_sec % 60}s"
            
            with app_state.lock:
                for fp in batch["files"]:
                    if fp in app_state.files:
                        app_state.files[fp]["status"] = "verified"
                app_state.completed_files = sum(1 for f in app_state.files.values() if f["status"] == "verified")
                app_state.completed_size = sum(f["size"] for f in app_state.files.values() if f["status"] == "verified")
                
            app_state.save_progress()
            app_state.broadcast_progress()
            app_state.add_log("SUCCESS", f"Batch {batch_index + 1} completed and confirmed!")
            
    except Exception as e:
        app_state.add_log("ERROR", f"Backup process crashed: {e}")
        app_state.state = "error"
    finally:
        app_state.broadcast_status()


# ─── Utilities ────────────────────────────────────────────────────────────────

def format_bytes(size):
    if size == 0: return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    i = 0
    while size >= 1024 and i < len(units) - 1:
        size /= 1024
        i += 1
    return f"{size:.1f} {units[i]}"


# ─── HTTP Handler ─────────────────────────────────────────────────────────────

class BackupHandler(http.server.BaseHTTPRequestHandler):
    def send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def send_ok(self, message="OK"):
        self.send_json({"ok": True, "message": message})

    def send_error_json(self, message, status=400):
        self.send_json({"ok": False, "error": message}, status)

    def read_body_json(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        body = self.rfile.read(length)
        return json.loads(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            self.serve_html()
        elif path == "/progress.json":
            self.serve_progress_json()
        elif path == "/api/status":
            self.send_json(app_state.get_status())
        elif path == "/api/progress":
            self.send_json(app_state.get_progress())
        elif path == "/api/config":
            self.send_json(app_state.config)
        elif path == "/api/logs":
            with app_state.lock:
                self.send_json(app_state.logs[-100:])
        elif path == "/api/batches":
            self.send_json(app_state.get_batches())
        elif path == "/api/upload-signals":
            with app_state.lock:
                self.send_json(app_state.upload_signals[-50:])
        elif path == "/api/events":
            self.handle_sse()
        else:
            self.send_error_json("Not found", 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/config":
            data = self.read_body_json()
            with app_state.lock:
                for key in ["ssd_path", "batch_size_gb", "adb_path", "android_shared_dir",
                             "emulator_serial", "app_package", "upload_wait_timeout_sec", "auto_confirm_upload"]:
                    if key in data:
                        if key == "adb_path" and not data[key]:
                            continue
                        app_state.config[key] = data[key]
            app_state.add_log("INFO", "Configuration updated")
            app_state.save_progress()
            self.send_ok("Configuration saved")

        elif path == "/api/test-connection":
            results = {}
            ssd_ok = os.path.isdir(app_state.config["ssd_path"])
            results["ssd"] = {
                "ok": ssd_ok,
                "message": "SSD accessible" if ssd_ok else f"SSD not found at {app_state.config['ssd_path']}",
            }
            adb_ok, adb_msg = check_adb_connection()
            results["adb"] = {"ok": adb_ok, "message": adb_msg}
            
            if adb_ok:
                free_gb = get_phone_free_space_gb()
                if free_gb is not None:
                    results["storage"] = {
                        "ok": True,
                        "available": f"{free_gb:.1f} GB"
                    }
                else:
                    results["storage"] = {
                        "ok": False,
                        "message": "Could not check phone storage"
                    }
                    
                pkg_ok, pkg_name = check_photos_package()
                results["photos_package"] = {
                    "ok": pkg_ok,
                    "message": f"Photos app found: {pkg_name}" if pkg_ok else pkg_name
                }
            else:
                results["storage"] = {"ok": False, "message": "ADB disconnected"}
                results["photos_package"] = {"ok": False, "message": "ADB disconnected"}
                
            self.send_json(results)

        elif path == "/api/scan":
            if app_state.state in ("scanning",):
                self.send_error_json("Already scanning")
                return
            t = threading.Thread(target=scan_ssd, daemon=True, name="scanner")
            t.start()
            app_state.scan_thread = t
            self.send_ok("Scan started")

        elif path == "/api/start":
            with app_state.lock:
                if app_state.state in ("running", "pushing", "waiting_upload", "verifying", "cleaning"):
                    self.send_error_json("Already running", 400)
                    return
                if app_state.state == "paused":
                    app_state.pause_requested = False
                    app_state.state = "running"
                    self.send_ok("Resumed")
                    return
                app_state.stop_requested = False
                app_state.pause_requested = False
            if not app_state.batches:
                self.send_error_json("No batches — scan first")
                return
            t = threading.Thread(target=backup_worker, daemon=True, name="backup-worker")
            t.start()
            app_state.worker_thread = t
            self.send_ok("Backup started")

        elif path == "/api/pause":
            app_state.pause_requested = True
            app_state.add_log("INFO", "Pause requested...")
            self.send_ok("Pause requested")

        elif path == "/api/resume":
            app_state.pause_requested = False
            app_state.add_log("INFO", "Resume requested...")
            self.send_ok("Resume requested")

        elif path == "/api/stop":
            app_state.stop_requested = True
            app_state.add_log("WARNING", "Stop requested...")
            self.send_ok("Stop requested")

        elif path == "/api/confirm-batch":
            app_state.batch_confirmed = True
            self.send_ok("Batch upload confirmed")

        elif path == "/api/skip-batch":
            app_state.batch_skipped = True
            self.send_ok("Batch skipped")

        else:
            self.send_error_json("Not found", 404)

    def serve_html(self):
        try:
            with open(INDEX_FILE, "r") as f:
                content = f.read()
            body = content.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)
        except FileNotFoundError:
            self.send_response(500)
            body = b"<h1>index.html not found</h1>"
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)

    def serve_progress_json(self):
        try:
            with open(PROGRESS_FILE, "r") as f:
                content = f.read()
            body = content.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)
        except FileNotFoundError:
            self.send_error_json("Progress file not found", 404)

    def handle_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        client_queue = queue.Queue(maxsize=200)
        with app_state.lock:
            app_state.sse_clients.append(client_queue)

        # Send initial state
        init_data = f"event: status\ndata: {json.dumps(app_state.get_status())}\n\n"
        init_data += f"event: progress\ndata: {json.dumps(app_state.get_progress())}\n\n"
        try:
            self.wfile.write(init_data.encode("utf-8"))
            self.wfile.flush()
        except Exception:
            with app_state.lock:
                if client_queue in app_state.sse_clients:
                    app_state.sse_clients.remove(client_queue)
            return

        try:
            while True:
                try:
                    msg = client_queue.get(timeout=15)
                    self.wfile.write(msg.encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    # Keep-alive ping
                    self.wfile.write(": keepalive\n\n".encode("utf-8"))
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with app_state.lock:
                if client_queue in app_state.sse_clients:
                    app_state.sse_clients.remove(client_queue)


# ─── URL Parser Helper ────────────────────────────────────────────────────────

from urllib.parse import urlparse

# ─── Server ───────────────────────────────────────────────────────────────────

class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    loaded = app_state.load_progress()
    if loaded:
        print(f"📂 Loaded previous progress from {PROGRESS_FILE}")

    server = ThreadedHTTPServer(("0.0.0.0", PORT), BackupHandler)
    print(f"""
╔══════════════════════════════════════════════════════╗
║          📸 Photo Backup Manager v{VERSION}            ║
╠══════════════════════════════════════════════════════╣
║                                                      ║
║  Dashboard:  http://localhost:{PORT}                   ║
║                                                      ║
║  SSD Path:   {app_state.config['ssd_path']:<39s} ║
║  Batch Size: {app_state.config['batch_size_gb']} GB{' ' * 34}║
║                                                      ║
║  ⚠️  Your SSD files will NEVER be modified or deleted ║
║                                                      ║
╚══════════════════════════════════════════════════════╝
""")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n🛑 Shutting down...")
        app_state.save_progress()
        server.shutdown()


if __name__ == "__main__":
    main()
