"""Offline tests for local <-> panel transfer tools.

A fake panel (httpx.MockTransport) reproduces aaPanel's resumable
`/files?action=upload` semantics from class/files.py: append to
<name>.<size>.upload.tmp, reply with the current offset, rename on completion.

Run:  python -m unittest discover -s tests -v
"""

import base64
import hashlib
import json
import os
import tempfile
import unittest
from urllib.parse import parse_qs

import httpx

from aapanel_mcp.client import aaPanelClient
from aapanel_mcp.config import ServerConfig, TransferConfig
from aapanel_mcp.tools import transfer
from aapanel_mcp.tools.transfer import TransferError, download_to_local, upload_local_file


class FakePanel:
    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.fail_next_upload = 0  # raise a transport error this many times
        self.upload_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        action = request.url.params.get("action")
        if request.url.path == "/download":
            name = request.url.params.get("filename")
            if name not in self.files:
                return httpx.Response(200, json={"status": False, "msg": "File not exists"})
            return httpx.Response(200, content=self.files[name],
                                  headers={"content-type": "application/octet-stream"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
        assert "request_token" in form and "request_time" in form
        if action == "upload_file_exists":
            data = self.files.get(form["filename"])
            if data is None:
                return httpx.Response(200, json={"status": False, "msg": "File does not exist!"})
            return httpx.Response(200, json={"status": True, "msg": {"size": len(data), "mtime": 0, "isfile": True}})
        if action == "get_file_hash":
            data = self.files[form["filename"]]
            return httpx.Response(200, json={"md5": hashlib.md5(data).hexdigest(), "sha1": ""})
        if action == "upload":
            self.upload_calls += 1
            if self.fail_next_upload:
                self.fail_next_upload -= 1
                raise httpx.ReadTimeout("simulated", request=request)
            f_path, f_name = form["f_path"], form["f_name"]
            f_size, f_start = int(form["f_size"]), int(form["f_start"])
            tmp = f"{f_path}/{f_name}.{f_size}.upload.tmp"
            cur = self.files.get(tmp, b"")
            if len(cur) != f_start:
                return httpx.Response(200, json=len(cur))
            cur += base64.b64decode(form["b64_data"])
            self.files[tmp] = cur
            if len(cur) != f_size:
                return httpx.Response(200, json=len(cur))
            self.files[f"{f_path}/{f_name}"] = self.files.pop(tmp)
            return httpx.Response(200, json={"status": True, "msg": "Successfully uploaded!"})
        return httpx.Response(404)


def make_client(panel: FakePanel) -> aaPanelClient:
    client = aaPanelClient(ServerConfig(name="t", host="http://panel.test", token="tok"))
    client._client = httpx.Client(base_url="http://panel.test", transport=httpx.MockTransport(panel.handler))
    return client


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.panel = FakePanel()
        self.client = make_client(self.panel)
        self.cfg = TransferConfig(max_size_mb=5, chunk_mb=0.0625)  # 64 KB chunks
        transfer.time.sleep = lambda s: None  # no backoff delays in tests

    def tearDown(self):
        self.tmp.cleanup()

    def local(self, name, data):
        p = os.path.join(self.tmp.name, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_multi_chunk_upload_and_verify(self):
        data = os.urandom(300_000)
        r = upload_local_file(self.client, self.cfg, self.local("a.bin", data), "/www/wwwroot/x")
        self.assertTrue(r["status"])
        self.assertEqual(self.panel.files["/www/wwwroot/x/a.bin"], data)
        self.assertEqual(r["chunks"], 5)
        self.assertTrue(r["md5_verified"])

    def test_empty_file(self):
        r = upload_local_file(self.client, self.cfg, self.local("e.txt", b""), "/www/wwwroot/x")
        self.assertTrue(r["status"])
        self.assertEqual(self.panel.files["/www/wwwroot/x/e.txt"], b"")

    def test_custom_filename(self):
        upload_local_file(self.client, self.cfg, self.local("a.bin", b"hi"), "/www/x/", filename="b.txt")
        self.assertIn("/www/x/b.txt", self.panel.files)

    def test_retry_after_transport_error(self):
        self.panel.fail_next_upload = 2
        data = os.urandom(150_000)
        r = upload_local_file(self.client, self.cfg, self.local("a.bin", data), "/www/x")
        self.assertEqual(r["retries"], 2)
        self.assertEqual(self.panel.files["/www/x/a.bin"], data)

    def test_gives_up_after_retries(self):
        self.panel.fail_next_upload = 99
        with self.assertRaises(TransferError):
            upload_local_file(self.client, self.cfg, self.local("a.bin", b"x" * 10), "/www/x")

    def test_resume_from_server_offset(self):
        data = os.urandom(200_000)
        self.panel.files[f"/www/x/a.bin.{len(data)}.upload.tmp"] = data[:100_000]
        r = upload_local_file(self.client, self.cfg, self.local("a.bin", data), "/www/x")
        self.assertEqual(r["resumed_from"], 100_000)
        self.assertEqual(self.panel.files["/www/x/a.bin"], data)

    def test_stale_tmp_detected_by_md5(self):
        data = os.urandom(200_000)
        self.panel.files[f"/www/x/a.bin.{len(data)}.upload.tmp"] = b"\0" * 100_000
        with self.assertRaisesRegex(TransferError, "md5 mismatch"):
            upload_local_file(self.client, self.cfg, self.local("a.bin", data), "/www/x")

    def test_overwrite_requires_confirmation(self):
        self.panel.files["/www/x/a.bin"] = b"old"
        p = self.local("a.bin", b"new content")
        r = upload_local_file(self.client, self.cfg, p, "/www/x")
        self.assertTrue(r["confirmation_required"])
        self.assertEqual(self.panel.files["/www/x/a.bin"], b"old")
        self.assertEqual(self.panel.upload_calls, 0)
        r = upload_local_file(self.client, self.cfg, p, "/www/x", confirmed=True)
        self.assertTrue(r["overwrote"])
        self.assertEqual(self.panel.files["/www/x/a.bin"], b"new content")

    def test_size_cap(self):
        self.cfg.max_size_mb = 0
        with self.assertRaisesRegex(TransferError, "max_size_mb"):
            upload_local_file(self.client, self.cfg, self.local("a.bin", b"x"), "/www/x")

    def test_allowed_roots(self):
        p = self.local("a.bin", b"x")
        self.cfg.allowed_local_roots = [os.path.join(self.tmp.name, "other")]
        with self.assertRaisesRegex(TransferError, "outside"):
            upload_local_file(self.client, self.cfg, p, "/www/x")
        self.cfg.allowed_local_roots = [self.tmp.name]
        self.assertTrue(upload_local_file(self.client, self.cfg, p, "/www/x")["status"])

    def test_rejects_bad_targets(self):
        p = self.local("a.bin", b"x")
        for remote_dir, name in [("/", ""), ("relative", ""), ("/www/../etc", ""), ("/www/x", "a;b")]:
            with self.assertRaises(TransferError):
                upload_local_file(self.client, self.cfg, p, remote_dir, name)
        with self.assertRaises(TransferError):
            upload_local_file(self.client, self.cfg, "relative/a.bin", "/www/x")

    def test_download_roundtrip(self):
        data = os.urandom(123_456)
        self.panel.files["/www/x/d.tar.gz"] = data
        r = download_to_local(self.client, self.cfg, "/www/x/d.tar.gz", self.tmp.name)
        self.assertTrue(r["status"])
        with open(os.path.join(self.tmp.name, "d.tar.gz"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "d.tar.gz.part")))

    def test_download_overwrite_requires_confirmation(self):
        self.panel.files["/www/x/d.txt"] = b"remote"
        target = self.local("d.txt", b"local")
        r = download_to_local(self.client, self.cfg, "/www/x/d.txt", target)
        self.assertTrue(r["confirmation_required"])
        r = download_to_local(self.client, self.cfg, "/www/x/d.txt", target, confirmed=True)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"remote")

    def test_download_missing(self):
        with self.assertRaisesRegex(TransferError, "not found"):
            download_to_local(self.client, self.cfg, "/www/x/nope", self.tmp.name)


if __name__ == "__main__":
    unittest.main()
