import json, os, time, threading
import shutil

QMP_PIPE_IN = "/private/var/folders/tv/qydmpfkx4bbbhcg1fz2zxvn00000gn/T/com.netease.mumu.nemux-global/pipe/1/qmp.pipe.in"
QMP_PIPE_OUT = "/private/var/folders/tv/qydmpfkx4bbbhcg1fz2zxvn00000gn/T/com.netease.mumu.nemux-global/pipe/1/qmp.pipe.out"
QCOW2_PATH = "/Users/zebra/Library/Application Support/com.netease.mumu.nemux-global/bundles/1/data.qcow2"

def qmp_send_recv(commands, timeout=10):
    if not os.path.exists(QMP_PIPE_IN) or not os.path.exists(QMP_PIPE_OUT):
        return [], "QMP pipe not found"

    responses = []
    errors = []

    def _reader():
        try:
            with open(QMP_PIPE_OUT, "r") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            responses.append(json.loads(line))
                        except json.JSONDecodeError:
                            responses.append({"raw": line})
                    if len(responses) >= len(commands) + 2:
                        break
        except Exception as e:
            errors.append(str(e))

    reader_t = threading.Thread(target=_reader, daemon=True)
    reader_t.start()
    time.sleep(0.3)

    try:
        with open(QMP_PIPE_IN, "w") as f:
            f.write(json.dumps({"execute": "qmp_capabilities"}) + "\n")
            f.flush()
            time.sleep(0.3)
            for cmd in commands:
                f.write(json.dumps(cmd) + "\n")
                f.flush()
                time.sleep(0.2)
    except Exception as e:
        errors.append(f"Write error: {e}")

    reader_t.join(timeout=timeout)
    return responses, (errors[0] if errors else None)

def qmp_query_block():
    resps, err = qmp_send_recv([{"execute": "query-block"}], timeout=8)
    if err or not resps:
        return None, err or "No QMP response"
    for r in resps:
        if "return" in r and isinstance(r["return"], list):
            return r["return"], None
    return None, "No block info"

def do_compact():
    print("Starting QMP live compaction...")
    try:
        before = os.path.getsize(QCOW2_PATH) / (1024**3)
    except:
        before = 0
    print(f"Current size: {before:.2f} GB")
    
    devs, err = qmp_query_block()
    if err:
        print("Query block error:", err)
        return
        
    data_device = None
    for dev in devs:
        fname = dev.get("inserted", {}).get("image", {}).get("filename", "")
        if "data.qcow2" in fname:
            data_device = dev.get("device") or dev.get("node-name")
            break
            
    if not data_device:
        print("Could not find data.qcow2 in devices")
        print(json.dumps(devs, indent=2))
        return
        
    print(f"Found data device: {data_device}")
    
    compact_path = QCOW2_PATH + ".compact.tmp"
    if os.path.exists(compact_path):
        os.remove(compact_path)
        
    mirror_cmd = {
        "execute": "drive-mirror",
        "arguments": {
            "device": data_device,
            "target": compact_path,
            "format": "qcow2",
            "sync": "full",
            "mode": "absolute-paths"
        }
    }
    
    resps, err = qmp_send_recv([mirror_cmd], timeout=10)
    if err:
        print("Mirror start error:", err)
        return
        
    print("Mirror started, waiting for ready...")
    start = time.time()
    last_pct = -1
    
    while time.time() - start < 3600:
        resps, _ = qmp_send_recv([{"execute": "query-block-jobs"}], timeout=5)
        if resps:
            for r in resps:
                jobs = r.get("return", [])
                for job in jobs:
                    if job.get("device") == data_device:
                        pct = round(job.get("offset", 0) / max(job.get("len", 1), 1) * 100, 1)
                        if pct != last_pct:
                            last_pct = pct
                            print(f"Progress: {pct}%")
                        if job.get("status") == "ready":
                            print("Mirror ready! Completing pivot...")
                            qmp_send_recv([{"execute": "block-job-complete", "arguments": {"device": data_device}}])
                            time.sleep(3)
                            
                            try:
                                print(f"Renaming {compact_path} to {QCOW2_PATH}")
                                os.rename(compact_path, QCOW2_PATH)
                                after = os.path.getsize(QCOW2_PATH) / (1024**3)
                                print(f"Done! {before:.1f}GB -> {after:.1f}GB (freed {before-after:.1f}GB)")
                            except Exception as e:
                                print("Rename failed:", e)
                            return
        time.sleep(5)
    print("Timeout")

if __name__ == "__main__":
    do_compact()
