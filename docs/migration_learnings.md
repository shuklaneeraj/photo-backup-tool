# Project Documentation: Photo Backup Manager & Android Migration learnings

This document serves as the comprehensive final reference for the **Photo Backup Manager** project. It details the project's purpose, the architecture of the custom tool we built, how it works under the hood, key challenges solved, and lessons learned from using an Android emulator for massive media migrations.

---

## 1. Project Purpose & Objective

The goal was to migrate **~191 GB of personal photos and videos** from an external SSD (`/Volumes/THEDisk`) directly to Google Photos. 

### Key Constraints:
1.  **Original Quality & No Costly API Limits:** Standard cloud-based upload scripts using official Google Photos APIs compress images or apply strict daily upload quotas.
2.  **Using a Target Android Device/Emulator:** Modern Android devices (specifically configured with Google Photos or custom ReVanced Photos) allow original-quality backup without counting against Google Drive quota limits.
3.  **Virtual Device Platform:** A **MuMu Player Pro** emulator on macOS was chosen as the target environment.
4.  **Host Space Optimization:** The host Mac could not tolerate virtual disk bloating (e.g., doubling the space by copying 191 GB of media files inside the emulator's virtual partition).

---

## 2. Tool Architecture & How It Works

We built a lightweight, zero-dependency **Photo Backup Manager** consisting of a local Python backend (`server.py`) and a premium web dashboard interface (`index.html`).

```
                  ┌──────────────────────────────────────────────┐
                  │                 macOS HOST                   │
                  │  ┌───────────────┐        ┌───────────────┐  │
                  │  │   Dashboard   │◄──────►│ Python Server │  │
                  │  │ (index.html)  │  SSE   │  (server.py)  │  │
                  │  └───────────────┘        └───────┬───────┘  │
                  │                                   │          │
                  │                                   │ Copy     │
                  │                                   ▼          │
                  │  ┌────────────────────────────────────────┐  │
                  │  │       macOS Native Shared Folder       │  │
                  │  │             (Camera/...)               │  │
                  └─┬┴────────────────────────────────────────┴─┬┘
                    │                                           │
                    │ Hypervisor VirtioFS Share                 │
                    ▼                                           ▼
         ┌─────────────────────────────────────────────────────────┐
         │                  MUMU PLAYER PRO (Android)              │
         │  ┌───────────────────────────────────────────────────┐  │
         │  │                 /sdcard/DCIM/Camera               │  │
         │  │              (Mapped Shared Folder)               │  │
         │  └────────────────────────▲──────────────────────────┘  │
         │                           │ SQL Injection               │
         │  ┌────────────────────────┴──────────────────────────┐  │
         │  │            Android MediaProvider Database         │  │
         │  └───────────────────────────────────────────────────┘  │
         └─────────────────────────────────────────────────────────┘
```

### Component 1: The Python Server (`server.py`)
The backend is a single-file Python script handling:
*   **Media Scanner:** Walks the external SSD directory to locate files matching photo/video extensions (including RAW formats like `.CR2`, `.NEF`).
*   **Progress Restorer:** Saves the overall state to `progress.json` dynamically so that interrupts can be safely resumed.
*   **Batching Engine:** Groups files into ~3 GB batches (default configuration) to prevent flooding the emulator storage indexer.
*   **macOS-to-Android Mapped Copying:** Copies files directly to MuMu Player's host-shared path:
    `~/Library/Application Support/com.netease.mumu.nemux-global/MuMuPlayerProShared.localized/Camera`
    This maps natively to `/sdcard/DCIM/Camera` in Android.
*   **Batch SQL Injector:** Forces the Android media database to index the files immediately.
*   **Logcat & Notification Listener:** Polls Google Photos upload logs to verify when uploads are complete before moving to the next batch.

### Component 2: The Web Dashboard (`index.html`)
A premium UI built using CSS variables, micro-animations, and glassmorphism.
*   **Server-Sent Events (SSE):** Provides real-time, bi-directional streaming updates showing exactly which file is copying, which batch is running, and live console logs.
*   **Interactive Configurations:** Allows modifying the SSD directory, ADB path, target emulator serial, and batch sizes directly from the UI.
*   **Control Hub:** Buttons to Scan, Start Backup, Pause, Skip, or Manually Confirm batch progress.

---

## 3. How the Media Injection Logic Works (Under the Hood)

By default, copying a file into a shared folder does not notify Android's OS. The Photos app remains unaware of the new media. The tool solves this via direct database manipulation:

1.  **Compile Script:** Instead of running slow individual command lines, the server generates a temporary shell script `inject_media.sh`.
2.  **Determine MediaType:** For each file, the tool selects the target table (`images` or `video` based on extensions).
3.  **Execute Single Transaction:** It copies the script to the shared folder and executes it via:
    `adb shell sh /storage/emulated/0/DCIM/Camera/inject_media.sh`
4.  **SQL Direct Insert:** The script triggers:
    `content insert --uri content://media/external/images/media --bind _data:s:"/storage/emulated/0/DCIM/Camera/filename.jpg"`
    This registers the file directly into the system database. The Photos app sees it instantly.

---

## 4. Key Learnings & Emulator Constraints

1.  **QCOW2 Disk Bloat Avoidance:**
    Standard `adb push` commands write to the emulator's internal storage partition. This causes the virtual machine's disk file (`.qcow2` on macOS) to expand dynamically. Because virtual partitions rarely release space back to the host automatically, migrating 191 GB this way would cause host disk exhaustion. The native mapped path was mandatory.
2.  **ADB Daemon Socket Overload (Emulator Crashes):**
    Running thousands of individual `content insert` shell queries in a loop floods the emulator's ADB daemon socket queue. The Android OS triggers ANR (Application Not Responding) UI crashes, freezing the VM. Grouping queries into a single shell script file (`inject_media.sh`) resolved this bottleneck.
3.  **VirtioFS Sync Delay:**
    Files written on the Mac side do not instantly appear on the Android side. A synchronization latency of 1 to 2 seconds exists. Running database inserts immediately after copying leads to "File not found" errors inside the emulator. A 2-second sleep was required.

---

## 5. Alternative Manual Migration Workarounds

If you want to bypass the emulator and automation entirely, here are the most effective manual alternatives:

### Option A: Direct Web Upload (Highly Recommended)
1. Open a web browser on your Mac (Chrome/Safari) and go to [photos.google.com](https://photos.google.com).
2. Click **Upload** -> **Computer**.
3. Select files from `/Volumes/THEDisk` in manageable batches (e.g., 10–20 GB at a time).
*   *Pros:* Extremely stable, uses zero Mac disk space, bypasses emulator crash risks.
*   *Cons:* Browser tab must remain open, manual selection required.

### Option B: The Official Google Drive/Photos Desktop Backup Tool
1. Download and install **Google Drive for Desktop** on your Mac.
2. In the preferences, add your external SSD folder (`/Volumes/THEDisk/AllPhotoz` or specific folders).
3. Select **Back up to Google Photos** (instead of syncing to Google Drive).
*   *Pros:* Fully automatic, runs in the background, handles network drops seamlessly, will not bloat host disk.
*   *Cons:* Standard Google Drive client can sometimes be slow to index massive numbers of files.

### Option C: Manual Shared Folder Import (Within Emulator)
If you still want to use the emulator but manually:
1. Copy a batch of files (e.g., 2 GB) to:
   `~/Library/Application Support/com.netease.mumu.nemux-global/MuMuPlayerProShared.localized/Camera`
2. Open the **Files** app or a third-party Gallery/File manager (like *Solid Explorer* or *Fx File Explorer*) inside the emulator.
3. Browse to the Shared Folder (`/sdcard/DCIM/Camera`).
4. Select all and copy them to another temporary folder, or use the file manager's built-in "Scan Media" function.
5. Once Google Photos uploads them, delete the files from the Shared Folder on your Mac.
