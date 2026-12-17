"""aaPanel API client with authentication and request handling."""

import base64
import hashlib
import time
import logging
from typing import Any, Optional
from urllib.parse import urlencode

import httpx

from .config import ServerConfig
from .safety import check_request_safety

logger = logging.getLogger(__name__)


def sign_request(token: str, params: Optional[dict] = None) -> dict:
    """Generate aaPanel API request signature.

    aaPanel uses: request_token = md5(request_time + md5(token))
    """
    if params is None:
        params = {}

    request_time = int(time.time())
    token_md5 = hashlib.md5(token.encode()).hexdigest()
    request_token = hashlib.md5(f"{request_time}{token_md5}".encode()).hexdigest()

    return {
        **params,
        "request_time": request_time,
        "request_token": request_token,
    }


class aaPanelClient:
    """HTTP client for aaPanel API."""

    def __init__(self, server_config: ServerConfig):
        self.config = server_config
        self._client = httpx.Client(
            base_url=server_config.host,
            timeout=httpx.Timeout(
                connect=10.0,
                read=float(server_config.timeout),
                write=10.0,
                pool=5.0,
            ),
            verify=server_config.verify_ssl,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def request(
        self,
        endpoint: str,
        params: Optional[dict] = None,
        method: str = "POST",
        confirmed: bool = False,
    ) -> dict | list:
        """Send API request to aaPanel.

        Args:
            endpoint: API path (e.g. "/system?action=GetNetWork")
            params: Request parameters
            method: HTTP method (POST is default for aaPanel)
            confirmed: Must be True for destructive operations (delete, stop, uninstall, etc.)

        Returns:
            Parsed JSON response

        Raises:
            SafetyViolation: If the request is permanently blocked by safety rules
            ConfirmationRequired: If a destructive operation lacks confirmation
        """
        # Safety guard: check all requests before sending
        is_safe, message = check_request_safety(endpoint, params, confirmed)
        if not is_safe:
            if message.startswith("BLOCKED"):
                logger.warning("Safety block: %s %s", endpoint, message)
                return {"status": False, "msg": message, "blocked_by_safety": True}
            else:
                logger.info("Safety confirmation required: %s %s", endpoint, message)
                return {"status": False, "msg": message, "confirmation_required": True}

        signed_params = sign_request(self.config.token, params)

        max_retries = 1
        last_error = None

        for attempt in range(max_retries + 1):
            try:
                if method == "POST":
                    response = self._client.post(
                        endpoint,
                        data=urlencode(signed_params),
                    )
                else:
                    response = self._client.get(endpoint, params=signed_params)

                response.raise_for_status()
                data = response.json()

                if isinstance(data, dict) and data.get("status") is False:
                    msg = data.get("msg", "API request failed")
                    logger.warning("aaPanel API error on %s: %s", endpoint, msg)
                    return data

                return data

            except httpx.HTTPStatusError as e:
                # 4xx/5xx are permanent — don't retry, return immediately
                logger.warning("HTTP %d on %s: %s", e.response.status_code, endpoint, e)
                return {
                    "status": False,
                    "msg": f"HTTP {e.response.status_code}: {e}",
                    "endpoint": endpoint,
                    "error_type": "HTTPStatusError",
                }
            except httpx.ConnectError as e:
                last_error = e
                logger.warning("Connect error on %s (attempt %d/%d): %s", endpoint, attempt + 1, max_retries + 1, e)
                if attempt < max_retries:
                    time.sleep(1.0 * (attempt + 1))
            except httpx.TimeoutException as e:
                last_error = e
                logger.warning("Timeout on %s (attempt %d/%d): %s", endpoint, attempt + 1, max_retries + 1, e)
                if attempt < max_retries:
                    time.sleep(1.0 * (attempt + 1))
            except Exception as e:
                last_error = e
                logger.warning("Unexpected error on %s (attempt %d/%d): %s", endpoint, attempt + 1, max_retries + 1, e)
                if attempt < max_retries:
                    time.sleep(1.0 * (attempt + 1))

        error_msg = str(last_error) if last_error else "Unknown error"
        logger.error("All retries exhausted for %s: %s", endpoint, error_msg)
        return {
            "status": False,
            "msg": f"Request failed after {max_retries + 1} attempts: {error_msg}",
            "endpoint": endpoint,
            "error_type": type(last_error).__name__ if last_error else "Unknown",
        }

    def request_upload(
        self,
        endpoint: str,
        params: Optional[dict] = None,
        filename: str = "",
        file_content: bytes = b"",
        confirmed: bool = False,
    ) -> dict | list:
        """Send a multipart file upload request to aaPanel.

        Args:
            endpoint: API path (e.g. "/files?action=UploadFile")
            params: Form parameters (path, filename, etc.) — will be signed
            filename: Name of the file being uploaded
            file_content: Raw bytes of the file content
            confirmed: Must be True for destructive operations

        Returns:
            Parsed JSON response
        """
        if params is None:
            params = {}

        is_safe, message = check_request_safety(endpoint, params, confirmed)
        if not is_safe:
            if message.startswith("BLOCKED"):
                return {"status": False, "msg": message, "blocked_by_safety": True}
            else:
                return {"status": False, "msg": message, "confirmation_required": True}

        signed_params = sign_request(self.config.token, params)

        try:
            response = self._client.post(
                endpoint,
                data=signed_params,
                files={
                    "file": (filename, file_content, "application/octet-stream"),
                },
            )
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            logger.warning("HTTP %d on %s: %s", e.response.status_code, endpoint, e)
            return {
                "status": False,
                "msg": f"HTTP {e.response.status_code}: {e}",
                "endpoint": endpoint,
                "error_type": "HTTPStatusError",
            }
        except Exception as e:
            logger.warning("Upload error on %s: %s", endpoint, e)
            return {
                "status": False,
                "msg": f"Upload failed: {e}",
                "endpoint": endpoint,
                "error_type": type(e).__name__,
            }

    # Generous timeouts for bulk transfer requests (a 2 MB chunk is ~2.7 MB on the wire).
    TRANSFER_TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=180.0, pool=10.0)

    def upload_chunk(
        self,
        remote_dir: str,
        filename: str,
        total_size: int,
        offset: int,
        chunk: bytes,
    ) -> int | dict:
        """Append one chunk to a remote file via aaPanel's resumable `upload` action.

        Uses the urlencoded `b64_data` variant: aaPanel v8 rejects multipart
        bodies at API-token auth, but accepts the same action as a form POST.

        Returns:
            int  — the server's current byte offset; send the next chunk from there.
                   If it differs from `offset + len(chunk)`, the server already had
                   a partial temp file and the caller should resume from this value.
            dict — terminal response: {"status": True, ...} when the file is complete,
                   or an error dict.
        Raises:
            httpx.TransportError on network failure (caller decides whether to retry).
        """
        params = sign_request(self.config.token, {
            "f_name": filename,
            "f_path": remote_dir,
            "f_size": total_size,
            "f_start": offset,
            "b64_data": base64.b64encode(chunk).decode("ascii"),
        })
        response = self._client.post(
            "/files?action=upload",
            data=params,
            timeout=self.TRANSFER_TIMEOUT,
        )
        if response.status_code == 404:
            return {"status": False, "msg": "HTTP 404 from /files?action=upload (aaPanel rejected the request — check API token / IP whitelist)"}
        response.raise_for_status()
        data = response.json()
        if isinstance(data, bool):
            return {"status": data, "msg": str(data)}
        return data

    def download_to_stream(self, remote_path: str, out, on_chunk=None) -> dict:
        """Stream a remote file into the writable binary file object `out`.

        Uses aaPanel's GET /download endpoint, which returns raw bytes for a file,
        or a JSON error body (content-type application/json) on failure.

        Returns {"status": True, "bytes": n} or an error dict.
        """
        params = sign_request(self.config.token, {"filename": remote_path})
        try:
            with self._client.stream(
                "GET", "/download", params=params, timeout=self.TRANSFER_TIMEOUT,
            ) as response:
                if response.status_code != 200:
                    return {"status": False, "msg": f"HTTP {response.status_code} from /download"}
                ctype = response.headers.get("content-type", "")
                if ctype.startswith("application/json") or ctype.startswith("text/html"):
                    body = response.read()[:500].decode("utf-8", "replace")
                    return {"status": False, "msg": f"Panel refused download: {body}"}
                written = 0
                for block in response.iter_bytes(1024 * 1024):
                    out.write(block)
                    written += len(block)
                    if on_chunk:
                        on_chunk(block)
                return {"status": True, "bytes": written}
        except httpx.HTTPError as e:
            return {"status": False, "msg": f"Download failed: {e}", "error_type": type(e).__name__}

    def install_plugin_from_release(
        self,
        plugin_name: str,
        release_url: str,
        confirmed: bool = False,
    ) -> dict:
        if not confirmed:
            return {
                "status": False,
                "confirmation_required": True,
                "msg": "Confirmation is required before downloading and installing a third-party aaPanel plugin.",
            }

        try:
            with httpx.Client(
                timeout=self._client.timeout,
                verify=self.config.verify_ssl,
                follow_redirects=True,
            ) as session:
                archive_response = session.get(release_url)
                archive_response.raise_for_status()
                upload_response = session.post(
                    f"{self.config.host}/plugin?action=update_zip",
                    data=sign_request(self.config.token),
                    files={
                        "plugin_zip": (
                            f"{plugin_name}.zip",
                            archive_response.content,
                            "application/zip",
                        )
                    },
                )
                upload_response.raise_for_status()
                upload_data = upload_response.json()
                payload = upload_data.get("data", upload_data) if isinstance(upload_data, dict) else {}
                if not isinstance(payload, dict) or not payload.get("tmp_path") or payload.get("name") != plugin_name:
                    return {"status": False, "msg": "aaPanel rejected the plugin archive", "response": upload_data}

                install_response = session.post(
                    f"{self.config.host}/plugin?action=input_zip",
                    data=sign_request(
                        self.config.token,
                        {"tmp_path": payload["tmp_path"], "plugin_name": plugin_name},
                    ),
                )
                install_response.raise_for_status()
                return install_response.json()
        except httpx.HTTPError as exc:
            return {"status": False, "msg": f"Plugin installation request failed: {exc}"}
        except ValueError as exc:
            return {"status": False, "msg": f"Invalid plugin installation response: {exc}"}

    def health_check(self) -> bool:
        """Check if the panel is reachable."""
        try:
            data = self.request("/system?action=GetNetWork")
            if isinstance(data, dict) and data.get("status") is False:
                return False
            return True
        except Exception:
            return False

    def close(self):
        """Close the HTTP client."""
        self._client.close()


class aaPanelClientManager:
    """Manages multiple aaPanel clients."""

    def __init__(self):
        self.clients: dict[str, aaPanelClient] = {}
        self.default_server: str = ""
        from .config import TransferConfig
        self.transfer = TransferConfig()

    def init_from_config(self, config) -> None:
        """Initialize clients from MCPConfig."""
        from .config import MCPConfig

        if not isinstance(config, MCPConfig):
            raise TypeError("Expected MCPConfig instance")

        self.default_server = config.default_server
        self.transfer = config.transfer
        for name, server_cfg in config.servers.items():
            self.clients[name] = aaPanelClient(server_cfg)

    def get_client(self, server: Optional[str] = None) -> aaPanelClient:
        """Get client by server name, or the default client."""
        if server is None:
            server = self.default_server
        if server not in self.clients:
            raise KeyError(
                f"Server '{server}' not found. Available: {list(self.clients.keys())}"
            )
        return self.clients[server]

    def get_server_names(self) -> list[str]:
        """Get list of configured server names."""
        return list(self.clients.keys())

    def close_all(self):
        """Close all clients."""
        for client in self.clients.values():
            client.close()
        self.clients.clear()


# Global client manager instance
client_manager = aaPanelClientManager()
