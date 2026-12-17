"""Bulk file transfer tools: local disk on the MCP host <-> aaPanel server.

The inline `file_upload` tool forces the model to carry base64 content inside the
tool call, which is token-bound. These tools read/write the file on the machine
running the MCP server instead, so transfers cost zero LLM tokens and are bounded
only by `upload.max_size_mb`.

Upload mechanism: aaPanel's resumable `/files?action=upload` (the same one the web
UI uses), sent as urlencoded `b64_data` chunks. The panel appends to
`<name>.<size>.upload.tmp`, replies with its current byte offset after each
chunk, and renames the temp file into place once the full size has arrived.
A failed chunk is retried from whatever offset the server reports.
"""

from __future__ import annotations

import hashlib
import io
import os
import posixpath
import time
from typing import Callable, Optional

import httpx
from mcp.server.fastmcp import FastMCP

from ..client import aaPanelClient, client_manager
from ..config import TransferConfig

CHUNK_RETRIES = 3
_BAD_NAME_CHARS = (";", "&", "<", ">", "/", "\\")


class TransferError(Exception):
    pass


# --------------------------------------------------------------------------- helpers

def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024
    return f"{n} B"


def check_local_path_allowed(path: str, cfg: TransferConfig) -> str:
    """Return the resolved absolute path, or raise if outside allowed_local_roots."""
    if not path or not os.path.isabs(path):
        raise TransferError(f"local path must be absolute on the MCP host, got: {path!r}")
    resolved = os.path.realpath(path)
    if not cfg.allowed_local_roots:
        return resolved
    norm = os.path.normcase(resolved)
    for root in cfg.allowed_local_roots:
        root_n = os.path.normcase(os.path.realpath(root))
        try:
            if os.path.commonpath([norm, root_n]) == root_n:
                return resolved
        except ValueError:  # different drives on Windows
            continue
    raise TransferError(
        f"local path {resolved!r} is outside upload.allowed_local_roots {cfg.allowed_local_roots}"
    )


def remote_file_info(client: aaPanelClient, remote_path: str) -> Optional[dict]:
    """Return {'size', 'mtime', 'isfile'} for a remote path, or None if it does not exist."""
    data = client.request("/files?action=upload_file_exists", {"filename": remote_path})
    if isinstance(data, dict) and data.get("status") is True and isinstance(data.get("msg"), dict):
        return data["msg"]
    return None


def remote_md5(client: aaPanelClient, remote_path: str) -> Optional[str]:
    data = client.request("/files?action=get_file_hash", {"filename": remote_path})
    if isinstance(data, dict) and data.get("md5"):
        return data["md5"]
    return None


def _validate_remote_target(remote_dir: str, filename: str) -> None:
    if not remote_dir or not remote_dir.startswith("/"):
        raise TransferError(f"remote_dir must be an absolute path, got: {remote_dir!r}")
    if remote_dir.rstrip("/") == "":
        raise TransferError("aaPanel refuses uploads into '/' — choose a subdirectory")
    if "./" in remote_dir:
        raise TransferError("remote_dir must not contain './' or '../'")
    if not filename or filename in (".", ".."):
        raise TransferError("filename is empty")
    if any(c in filename for c in _BAD_NAME_CHARS) or "./" in filename:
        raise TransferError(f"filename contains characters aaPanel rejects (; & < > / \\): {filename!r}")


def upload_stream(
    client: aaPanelClient,
    stream: io.BufferedIOBase,
    size: int,
    remote_dir: str,
    filename: str,
    chunk_size: int,
    sleep: Optional[Callable[[float], None]] = None,
) -> dict:
    """Push `size` bytes from a seekable binary stream to remote_dir/filename.

    Returns {"chunks": n, "retries": n, "resumed_from": offset_or_0}.
    Raises TransferError on failure.
    """
    sleep = sleep or time.sleep
    offset = 0
    chunks = retries = 0
    resumed_from = 0
    stalls = 0
    while True:
        stream.seek(offset)
        chunk = stream.read(min(chunk_size, size - offset))
        attempt = 0
        while True:
            try:
                result = client.upload_chunk(remote_dir, filename, size, offset, chunk)
                break
            except (httpx.TransportError, httpx.HTTPStatusError, ValueError) as e:
                attempt += 1
                retries += 1
                if attempt > CHUNK_RETRIES:
                    raise TransferError(f"chunk at offset {offset} failed after {CHUNK_RETRIES} retries: {e}")
                sleep(min(2.0 * attempt, 8.0))
        chunks += 1

        if isinstance(result, int):
            expected = offset + len(chunk)
            if result != expected:
                # Server's temp file length differs from what we sent: either a
                # retried chunk was partially written, or a stale .upload.tmp from
                # an earlier attempt exists. Resume from the server's offset;
                # md5 verification at the end catches stale-content mismatches.
                if offset == 0 and chunks == 1 and result > 0:
                    resumed_from = result
                stalls = stalls + 1 if result == offset else 0
                if stalls > CHUNK_RETRIES:
                    raise TransferError(f"server is not accepting data at offset {offset}")
            if result < 0 or result > size:
                raise TransferError(f"server reported invalid offset {result} (file size {size})")
            offset = result
            continue

        if isinstance(result, dict) and result.get("status") is True:
            return {"chunks": chunks, "retries": retries, "resumed_from": resumed_from}

        msg = result.get("msg") if isinstance(result, dict) else result
        if isinstance(result, dict) and result.get("status") == -1:
            msg = result.get("message")
        raise TransferError(f"panel rejected upload at offset {offset}: {msg}")


def do_upload(
    client: aaPanelClient,
    cfg: TransferConfig,
    stream: io.BufferedIOBase,
    size: int,
    local_md5: str,
    remote_dir: str,
    filename: str,
    confirmed: bool,
) -> dict:
    """Shared upload flow: limits, overwrite gate, chunked push, verification."""
    _validate_remote_target(remote_dir, filename)
    if size > cfg.max_size_bytes:
        raise TransferError(
            f"file is {_fmt_size(size)}, above upload.max_size_mb={cfg.max_size_mb}"
        )
    remote_dir = remote_dir.rstrip("/")
    remote_path = posixpath.join(remote_dir, filename)

    existing = remote_file_info(client, remote_path)
    if existing is not None:
        if not existing.get("isfile", True):
            raise TransferError(f"{remote_path} exists and is a directory")
        if existing.get("size", 0) > 0 and not confirmed:
            return {
                "confirmation_required": True,
                "msg": (
                    f"CONFIRMATION REQUIRED: {remote_path} already exists "
                    f"({_fmt_size(existing['size'])}) and would be overwritten. "
                    "Ask the user, then re-run with confirmed=true."
                ),
            }

    started = time.time()
    stats = upload_stream(client, stream, size, remote_dir, filename, cfg.chunk_bytes)
    duration = time.time() - started

    info = remote_file_info(client, remote_path)
    if info is None:
        raise TransferError(f"upload reported success but {remote_path} is missing")
    if info.get("size") != size:
        raise TransferError(
            f"size mismatch after upload: local {size} B, remote {info.get('size')} B"
        )
    r_md5 = remote_md5(client, remote_path)
    if r_md5 is not None and r_md5 != local_md5:
        raise TransferError(
            f"md5 mismatch after upload (local {local_md5}, remote {r_md5}). "
            f"A stale {filename}.{size}.upload.tmp may have been resumed — delete it and retry."
        )
    return {
        "status": True,
        "remote_path": remote_path,
        "size": size,
        "size_human": _fmt_size(size),
        "md5": local_md5,
        "md5_verified": r_md5 is not None,
        "overwrote": existing is not None,
        "duration_s": round(duration, 2),
        "throughput": f"{_fmt_size(int(size / duration)) if duration > 0 else '-'}/s",
        **stats,
    }


def _md5_of_file(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def upload_local_file(
    client: aaPanelClient,
    cfg: TransferConfig,
    local_path: str,
    remote_dir: str,
    filename: str = "",
    confirmed: bool = False,
) -> dict:
    resolved = check_local_path_allowed(local_path, cfg)
    if not os.path.isfile(resolved):
        raise TransferError(f"local file not found: {resolved}")
    size = os.path.getsize(resolved)
    if size > cfg.max_size_bytes:
        raise TransferError(f"file is {_fmt_size(size)}, above upload.max_size_mb={cfg.max_size_mb}")
    filename = filename or os.path.basename(resolved)
    local_md5 = _md5_of_file(resolved)
    with open(resolved, "rb") as f:
        result = do_upload(client, cfg, f, size, local_md5, remote_dir, filename, confirmed)
    if result.get("status"):
        result["local_path"] = resolved
    return result


def download_to_local(
    client: aaPanelClient,
    cfg: TransferConfig,
    remote_path: str,
    local_path: str,
    confirmed: bool = False,
) -> dict:
    if not remote_path or not remote_path.startswith("/"):
        raise TransferError(f"remote_path must be absolute, got: {remote_path!r}")
    target = check_local_path_allowed(local_path, cfg)
    if os.path.isdir(target):
        target = os.path.join(target, posixpath.basename(remote_path))
        check_local_path_allowed(target, cfg)

    info = remote_file_info(client, remote_path)
    if info is None:
        raise TransferError(f"remote file not found: {remote_path}")
    if not info.get("isfile", True):
        raise TransferError(f"{remote_path} is a directory — compress it first (file_compress)")
    size = int(info.get("size", 0))
    if size > cfg.max_size_bytes:
        raise TransferError(f"remote file is {_fmt_size(size)}, above upload.max_size_mb={cfg.max_size_mb}")

    if os.path.exists(target) and os.path.getsize(target) > 0 and not confirmed:
        return {
            "confirmation_required": True,
            "msg": (
                f"CONFIRMATION REQUIRED: local file {target} already exists "
                f"({_fmt_size(os.path.getsize(target))}) and would be overwritten. "
                "Ask the user, then re-run with confirmed=true."
            ),
        }
    parent = os.path.dirname(target)
    if not os.path.isdir(parent):
        raise TransferError(f"local directory does not exist: {parent}")

    part = target + ".part"
    h = hashlib.md5()
    started = time.time()
    try:
        with open(part, "wb") as out:
            res = client.download_to_stream(remote_path, out, on_chunk=h.update)
        if not res.get("status"):
            raise TransferError(res.get("msg", "download failed"))
        if res["bytes"] != size:
            raise TransferError(f"size mismatch: expected {size} B, received {res['bytes']} B")
        local_md5 = h.hexdigest()
        r_md5 = remote_md5(client, remote_path)
        if r_md5 is not None and r_md5 != local_md5:
            raise TransferError(f"md5 mismatch (remote {r_md5}, received {local_md5})")
        existed = os.path.exists(target)
        os.replace(part, target)
    finally:
        if os.path.exists(part):
            os.remove(part)
    duration = time.time() - started
    return {
        "status": True,
        "remote_path": remote_path,
        "local_path": target,
        "size": size,
        "size_human": _fmt_size(size),
        "md5": local_md5,
        "md5_verified": r_md5 is not None,
        "overwrote": existed,
        "duration_s": round(duration, 2),
    }


def _render(result: dict) -> str:
    if result.get("confirmation_required"):
        return result["msg"]
    lines = ["Transfer complete"]
    for k, v in result.items():
        if k != "status":
            lines.append(f"  {k}: {v}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- tools

def register_transfer_tools(mcp: FastMCP) -> None:
    """Register local-disk transfer tools."""

    @mcp.tool()
    def file_upload_local(
        local_path: str,
        remote_dir: str,
        filename: str = "",
        server: str = "",
        confirmed: bool = False,
    ) -> str:
        """Upload a file from the MCP host's local disk to the server (no size-in-tokens cost).

        Prefer this over file_upload for anything but tiny snippets: the MCP server
        reads the file itself and streams it in resumable chunks, then verifies size
        and md5 on the panel. Typical use: upload a .tar.gz/.zip, then file_unzip.

        Args:
            local_path: Absolute path on the machine running this MCP server
                (e.g. C:\\Users\\me\\AppData\\Local\\Temp\\site.tar.gz)
            remote_dir: Destination directory on the server (created if missing; not '/')
            filename: Remote filename (default: basename of local_path)
            server: Server name (optional)
            confirmed: Must be True to overwrite an existing non-empty remote file
        """
        client = client_manager.get_client(server or None)
        try:
            return _render(upload_local_file(
                client, client_manager.transfer, local_path, remote_dir, filename, confirmed,
            ))
        except TransferError as e:
            return f"Error: {e}"

    @mcp.tool()
    def file_download_to_local(
        remote_path: str,
        local_path: str,
        server: str = "",
        confirmed: bool = False,
    ) -> str:
        """Download a file from the server straight to the MCP host's local disk.

        Streams any file type (binary archives included) without passing content
        through the model, then verifies size and md5. Directories must be
        compressed first with file_compress.

        Args:
            remote_path: Absolute path of the file on the server
            local_path: Absolute local destination — a file path, or an existing
                directory (the remote basename is kept)
            server: Server name (optional)
            confirmed: Must be True to overwrite an existing non-empty local file
        """
        client = client_manager.get_client(server or None)
        try:
            return _render(download_to_local(
                client, client_manager.transfer, remote_path, local_path, confirmed,
            ))
        except TransferError as e:
            return f"Error: {e}"
