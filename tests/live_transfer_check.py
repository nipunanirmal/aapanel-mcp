"""Live end-to-end check of the transfer tools against a real aaPanel.

Not collected by unittest (no test_ prefix). Uses the configured default server
and writes only inside REMOTE_DIR, which it removes at the end.

    AAPANEL_CONFIG_PATH=config/servers.yaml python tests/live_transfer_check.py [remote_dir]
"""

import asyncio
import base64
import hashlib
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aapanel_mcp.client import client_manager  # noqa: E402
from aapanel_mcp.server import create_server  # noqa: E402
from aapanel_mcp.tools.transfer import remote_file_info, remote_md5  # noqa: E402

REMOTE_DIR = sys.argv[1] if len(sys.argv) > 1 else "/tmp/mcp-upload-test"


async def call(mcp, name, **kw):
    result = await mcp.call_tool(name, kw)
    blocks = result[0] if isinstance(result, tuple) else result
    return "\n".join(getattr(b, "text", str(b)) for b in blocks)


async def main():
    mcp = create_server()
    client = client_manager.get_client()
    failures = 0

    def check(label, ok, detail=""):
        nonlocal failures
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {label} {detail}")

    with tempfile.TemporaryDirectory() as tmp:
        for name, size in [("live_1k.bin", 1024), ("live_5m.bin", 5 * 2**20), ("live_12m.bin", 12 * 2**20 + 7)]:
            data = os.urandom(size)
            path = os.path.join(tmp, name)
            open(path, "wb").write(data)
            out = await call(mcp, "file_upload_local", local_path=path, remote_dir=REMOTE_DIR, confirmed=True)
            rpath = f"{REMOTE_DIR}/{name}"
            info = remote_file_info(client, rpath) or {}
            ok = info.get("size") == size and remote_md5(client, rpath) == hashlib.md5(data).hexdigest()
            dur = next((l.strip() for l in out.splitlines() if "duration_s" in l), out[:200])
            check(f"upload {name} ({size} B)", ok, dur)

            # round-trip back down
            back = os.path.join(tmp, "back_" + name)
            out = await call(mcp, "file_download_to_local", remote_path=rpath, local_path=back)
            ok = os.path.exists(back) and open(back, "rb").read() == data
            check(f"download {name}", ok, "" if ok else out[:300])

        # overwrite gate
        out = await call(mcp, "file_upload_local", local_path=path, remote_dir=REMOTE_DIR)
        check("overwrite without confirmed is refused", "CONFIRMATION REQUIRED" in out)

        # inline base64 upload (regression)
        payload = b"inline upload regression\n"
        out = await call(mcp, "file_upload", path=REMOTE_DIR, filename="inline.txt",
                         content=base64.b64encode(payload).decode(), confirmed=True)
        ok = remote_md5(client, f"{REMOTE_DIR}/inline.txt") == hashlib.md5(payload).hexdigest()
        check("inline file_upload", ok, "" if ok else out[:300])

        # download of a missing file
        out = await call(mcp, "file_download_to_local", remote_path=f"{REMOTE_DIR}/nope.bin", local_path=tmp)
        check("download missing file errors cleanly", out.startswith("Error"))

    out = await call(mcp, "file_delete", path=REMOTE_DIR, confirmed=True)
    print("cleanup:", out[:200])
    print("FAILURES:", failures)
    return failures


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
