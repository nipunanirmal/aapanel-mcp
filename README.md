# aaPanel MCP Server

Full-featured MCP (Model Context Protocol) server for aaPanel management. Provides **284 tools** across 21 modules covering all major aaPanel functionality: system, sites, databases, FTP, files, **large file transfer from your local disk**, firewall, crontab, SSL, config, plugins, Docker, projects, logs, SSH, backups, monitoring, deployment, **system optimization** (RAM cleanup, CPU tuning, storage management, WAF, PHP/Nginx/Apache optimization), and **security** (network scan, website statistics, tamper proof, system hardening, virus scan, CVE scanning, anti-theft).

## aaPanel Version Compatibility

**Tested against aaPanel v8.0.7** (Ubuntu 24.04, Nginx 1.30, MySQL 8.0, PHP 8.3)

> **Important:** aaPanel API endpoints may change between panel versions. If you encounter 404 errors or unexpected responses after updating aaPanel, the endpoint mappings in `aapanel_mcp/tools/*.py` may need to be updated. See [Contributing](#contributing) for details on how to fix endpoints.

| aaPanel Version | Status | Notes |
|----------------|--------|-------|
| 8.0.7 | ✅ Tested | All endpoints verified October 2026; file transfer verified December 2026 |
| 8.0.4 | ✅ Tested | All endpoints verified July 2026 |
| 8.x | ⚠️ Likely works | Version-drift endpoints auto-fall back to legacy routes |
| 7.x | ❓ Untested | May require endpoint updates |

**Backward compatibility:** tools that use v8.0.7-only routes (e.g. `/v2/btdocker/*`, `/v2/ssl_domain`, `/v2/safe/*`, `/v2/site_monitor`, `/warning`) automatically fall back to the equivalent legacy v1 endpoint when the panel reports the route as missing. Both new and old panels are supported by the same tool surface.

### Optional module dependencies

Some tools depend on optional aaPanel plugins or modules that may not be installed on your panel. They return a clear error (not a crash) when the module is absent:

| Tools | Requires |
|-------|----------|
| `waf_*` | btwaf (Web Application Firewall) plugin |
| `docker_*` | Docker runtime on the panel host |
| `service_get_memcached_status` | Memcached installed |
| `service_get_redis_status` | Redis installed |
| `virus_scan_web`, `virus_scan_get_web_result` | webbasicscanning module |
| `terminal_execute_command` | aaPanel Terminal Bridge plugin (see below) |

## Features

- **284 MCP tools** across 21 modules
- **Large file transfer**: `file_upload_local` / `file_download_to_local` move files between the machine running the MCP server and the panel. Transfers are chunked, resumable and md5-verified, and the content never passes through the model, so deploying a 100 MB archive costs no tokens
- **Multi-server support** — manage multiple aaPanel instances from one MCP server
- **Full API coverage** — websites, databases, FTP, files, firewall, cron, SSL, Docker, projects, and more
- **System optimization** — RAM cleanup, CPU tuning, storage management, WAF, security baseline scanning, PHP/Nginx/Apache config optimization
- **Security** — network scanning, website statistics, tamper proof (file integrity), system hardening (SSH, 2FA, IP whitelist), virus/malware scan, CVE vulnerability scanning, anti-theft/hotlink protection, traffic limiting, alert configuration
- **Safety guard** — built-in protection against accidental deletion of critical resources
- **Token-based authentication** — uses aaPanel's native API token mechanism
- **Retry with backoff** — 2 retries with 1s/2s delays for transient errors
- **stdio transport** — integrates with Windsurf, Cursor, Claude Desktop, and other MCP clients

## Showcase — Real-World Workflows

What an AI agent can drive end-to-end with these tools. Every step below is a tool call — no manual SSH, no panel clicking. (Examples from a live session on a production aaPanel 8.0.7 VPS.)

### Emergency CVE response — "we immediately need to fix this"

A hosting provider emails about actively-exploited PHP RCE vulnerabilities (CVSS 9.2). The agent:

1. Inventories **every PHP runtime** on the box — panel PHP, distro packages, LiteSpeed, and each Docker container (`system_get_system_version`, `terminal_execute_command`)
2. Maps them against the advisory: which are vulnerable, which are EOL with no fix available
3. Backs up `php.ini` / FPM configs / vhosts, then runs the panel's PHP update with the version pin patched to the fixed release (source fetched from php.net with a mirror fallback)
4. Restarts FPM and **verifies the version actually being served** — a live request through nginx → FPM, not just `php -v`
5. Patches the Docker fleet too: rebuilds images on updated bases, pulls patched app images, verifies each container's runtime version
6. Sweeps for indicators of compromise: webshell patterns in webroots, unexpected cron entries, SSH keys, odd listeners

**Outcome:** every PHP runtime patched and verified in one session — CLI, FPM, and containers — with a snapshot taken first and full rollback artifacts staged.

### Routine system health checks — "find remaining issues"

- Disk, memory, swap, load snapshot (`system_get_all_info`) plus failed systemd units, exited containers, pending updates, old kernels
- **Swap diagnosis with per-process accounting**: identify exactly which processes hold swapped pages, restart the safe ones, then run a swap cycle only when the math says it can't OOM
- **Site routing checks**: list sites (`site_list`), verify each domain's proxy chain answers (nginx → FPM / container) with HTTP 200
- Backup inventory: what exists, what's stale, whether rollback artifacts are in place before risky operations
- Delivers a prioritized report — then applies only the items you approve

### Space reclamation — "what can be deleted?"

- Journals (vacuum + permanent cap), bloated site logs (truncate **and** root-cause the regrowth), Docker build cache and unused images, apt cache, rc-state kernel leftovers
- Typical result: ~10 GB reclaimed on a 145 GB VPS without touching live data — and the cause of regrowth fixed, not just the symptom

### Security hardening with judgment — "fix these panel findings"

- Reviews each finding before acting: skips stale/no-op items (already-secure settings), flags vendor upsells, refuses blunt one-click fixes that would break things (e.g. stripping SUID from `sudo`)
- Applies targeted fixes — sudo policy, SSH idle timeout, telnet removal, unused FTP service, core dumps, password aging — with a backup of every file touched and config validation (`sshd -t`, `visudo -c`) before reload
- Confirms zero impact on panel and MCP access afterwards

### Docker fleet operations

- Inventory containers/images/volumes and spot problems humans miss — e.g. an EOL PHP 8.1 runtime hidden inside an app image
- Rebuild with patched bases, upgrade app images, and fully decommission removed apps: container + image + data + proxy site record, with the port closed and nginx config validated

### Multi-server by default

Every workflow above accepts a `server` parameter — run the same health check or CVE sweep across **all** panels in `servers.yaml` in one conversation.

## Quick Start

### Option A — pip / uvx (recommended for Python users)

```bash
pip install aapanel-mcp
```

Or run instantly without installing:

```bash
uvx aapanel-mcp
```

### Option B — Standalone binary (no Python required)

Download the archive for your platform from the [latest release](https://github.com/nipunanirmal/aapanel-mcp/releases/latest):

| Platform | File |
|----------|------|
| Linux x64 | `aapanel-mcp-linux-x64.tar.gz` |
| macOS | `aapanel-mcp-macos.tar.gz` |
| Windows | `aapanel-mcp-windows.zip` |

Extract and run:

```bash
# Linux / macOS
tar -xzf aapanel-mcp-linux-x64.tar.gz
./aapanel-mcp/aapanel-mcp

# Windows
Expand-Archive aapanel-mcp-windows.zip
.\aapanel-mcp\aapanel-mcp.exe
```

### Option C — From source

```bash
git clone https://github.com/nipunanirmal/aapanel-mcp.git
cd aapanel-mcp
pip install -r requirements.txt
python main.py
```

### Configure servers

Create `~/.aapanel-mcp/servers.yaml` (or set `AAPANEL_CONFIG_PATH`):

```bash
mkdir -p ~/.aapanel-mcp
cat > ~/.aapanel-mcp/servers.yaml << 'EOF'
servers:
  - name: "prod-01"
    host: "http://192.168.1.100:8888"
    token: "YOUR_API_TOKEN"
    verify_ssl: false
    timeout: 30

global:
  default_server: "prod-01"
EOF
```

**To get your API token:**
1. Log in to aaPanel
2. Go to **Settings** → **API Interface**
3. Enable API interface
4. Copy the API token

### Configure in MCP clients

**Windsurf** — add to MCP settings:

```json
{
  "mcpServers": {
    "aapanel": {
      "command": "aapanel-mcp",
      "env": {
        "AAPANEL_CONFIG_PATH": "/path/to/servers.yaml"
      }
    }
  }
}
```

**Cursor** — add to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "aapanel": {
      "command": "aapanel-mcp",
      "env": {
        "AAPANEL_CONFIG_PATH": "/path/to/servers.yaml"
      }
    }
  }
}
```

**Claude Desktop** — add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "aapanel": {
      "command": "aapanel-mcp",
      "env": {
        "AAPANEL_CONFIG_PATH": "/path/to/servers.yaml"
      }
    }
  }
}
```

> **Using the standalone binary?** Replace `"command": "aapanel-mcp"` with the path to the extracted binary, e.g. `"command": "/path/to/aapanel-mcp/aapanel-mcp"`.

## Optional aaPanel Terminal Bridge

`terminal_execute_command` needs the optional **aaPanel Terminal Bridge** plugin only when you want MCP to run commands through aaPanel hosts saved in Terminal. aaPanel Terminal normally uses an authenticated browser WebSocket; an MCP client uses the aaPanel API token instead. The bridge runs inside aaPanel, validates the existing API-token signature, and reuses only hosts already saved in aaPanel Terminal.

The MCP server never installs this plugin on your computer or on an aaPanel server by default. Use `terminal_bridge_status` to inspect the state. If it is missing, `terminal_install_bridge` first explains why it is needed and shows the GitHub Release download URL. It downloads and imports the release ZIP only after you call it again with `confirmed=true`.

Release asset: `mcp_terminal.zip`

## Agent Skill

![aaPanel MCP skill logo](skills/aapanel/logo.png)

Prefer your agent to know *when and how* to use these tools? A packaged skill (SKILL.md) lives at [`skills/aapanel/SKILL.md`](skills/aapanel/SKILL.md) — drop it into your agent's skills directory (e.g. `~/.claude/skills/`, `.cursor/rules/`, `.windsurf/skills/`). It covers setup, multi-server usage, the safety guard, and operational runbooks (deploy a site, diagnose a slow server, harden a panel).

**Also listed free on the Agensi skill marketplace:** [agensi.io/skills/aapanel](https://www.agensi.io/skills/aapanel) — one-click install into Claude Code, Cursor, Codex CLI, and 20+ other agents via the Agensi MCP connection.

## Tool Categories

| Category | Tools | Description |
|----------|-------|-------------|
| System | 12 | CPU, memory, disk, network, service management |
| Sites | 19 | Create, delete, SSL, redirect, proxy, domains, backups |
| Databases | 12 | MySQL/PostgreSQL databases, backups, logs |
| FTP | 5 | FTP user management |
| Files | 15 | File operations (read, write, mkdir, compress, etc.) |
| Transfer | 2 | Local-disk ⇄ server file transfer (chunked, resumable, md5-verified) |
| Firewall | 8 | Port and IP rules, panel port |
| Crontab | 7 | Cron job management |
| SSL | 8 | Certificate management, Let's Encrypt |
| Panel Config | 14 | Panel settings, users, auth, API config |
| Plugins | 8 | Software/plugin install, configure |
| Docker | 10 | Container, image, network, volume management |
| Projects | 8 | Java/Node/Go/Python/.NET/Proxy/HTML projects |
| Logs | 8 | Panel, security, error, Nginx, Apache, Redis logs |
| SSH | 4 | SSH config, logs, security audit |
| Terminal | 4 | Command execution via aaPanel Terminal Bridge |
| Backup/Tasks | 6 | Backup management, background tasks |
| Monitoring | 5 | Real-time and historical monitoring |
| Deployment | 3 | One-click deployment packages |
| Optimization | 67 | RAM cleanup, CPU tuning, storage mgmt, WAF, security baseline, PHP/Nginx/Apache config, process mgmt, abnormal detection, software install |
| Security | 59 | Network scan, website stats, tamper proof, system hardening (SSH/2FA/IP whitelist), virus/malware scan, CVE scan, anti-theft, traffic limiting, alerts, operation logs |

## Large File Transfers (local disk ⇄ server)

`file_upload` carries the file inside the tool call as base64, so it costs
tokens and only suits small snippets. The MCP server runs on your own machine
and can read your disk, so two tools move files without passing the content
through the model:

| Tool | Direction | Notes |
|------|-----------|-------|
| `file_upload_local(local_path, remote_dir, filename?, confirmed?)` | MCP host → server | Streams the file in resumable chunks via aaPanel's own `/files?action=upload`, then verifies size + md5 on the panel |
| `file_download_to_local(remote_path, local_path, confirmed?)` | server → MCP host | Streams any file type via `/download`, writes to `<target>.part`, verifies md5, then renames into place |

`file_download` (panel fetches from a URL) is still the best choice when the
file is already hosted somewhere the panel can reach.

Typical deployment in two calls:

```
file_upload_local(local_path="C:\\Temp\\site.tar.gz", remote_dir="/www/wwwroot/example.com")
file_unzip(sfile="/www/wwwroot/example.com/site.tar.gz", dpath="/www/wwwroot/example.com", type="tar.gz")
```

Safety: overwriting an existing non-empty file (remote for uploads, local for
downloads) needs `confirmed=true`. Local paths must be absolute and can be
restricted with `upload.allowed_local_roots`.

Chunks are sent as urlencoded `b64_data` rather than multipart, because aaPanel
v8.0.7 rejects multipart bodies at API-token auth (it returns 404). A chunk that
fails is retried up to 3 times from the offset the panel reports.

## Safety Rules

The MCP server has a **built-in safety guard** that protects critical aaPanel resources from accidental or unauthorized deletion. This is enforced at the API client level — no tool can bypass it.

### Permanently Blocked (never allowed, even with confirmation)

- **Deleting files in critical paths**: `/www/server/panel`, `/www/server/data`, `/www/server/mysql`, `/www/server/nginx`, `/www/server/apache`, `/www/server/php`, `/www/server/docker`, `/www/wwwroot`, `/www/backup`, `/www/database`, `/root`, `/etc`, `/var/lib/mysql`, `/var/lib/docker`, `/var/lib/redis`, `/var/lib/postgresql`, `/boot`, `/proc`, `/sys`, `/dev`
- **Deleting system databases**: `mysql`, `information_schema`, `performance_schema`, `sys`, `postgres`, `template0`, `template1`

### Requires Explicit User Confirmation

The AI assistant **must ask for your permission** before executing any of these actions. Even if you request deletion in chat, the AI will prompt you to confirm before proceeding:

- **Databases**: `DeleteDatabase`, `DelBackup`
- **Docker**: `StopContainer`, `DeleteImage`, `DeleteVolume`, `DeleteNetwork`
- **Sites**: `DeleteSite`, `SiteStop`, `DelDomain`
- **Files**: `DeleteFile` (outside protected paths)
- **FTP**: `DeleteUser`
- **Firewall**: `DelAcceptPort`, `DelDropAddress`
- **Crontab**: `DelCrontab`
- **SSL**: `RemoveCert`
- **Plugins**: `uninstall_plugin`
- **Software**: `UninstallSoft`
- **System**: `KillProcess`, `ClearSystem`, `RestartServer`
- **Panel**: `ClosePanel`
- **Tasks**: `remove_task`
- **SSH**: `stop_password`, `stop_root`, `stop_key`, `stop_jian`
- **Tamper**: `del_file_deny`
- **Sessions**: `DelOldSession`
- **Cleanup**: `CloseLogs`, `clean_panel_error_logs`, `clear_temp_login`, `ReMemory`, `ReWeb`, `RepPanel`

### How It Works

1. Every API request passes through `check_request_safety()` before being sent to aaPanel
2. Blocked operations return `{"status": false, "blocked_by_safety": true}` with an explanation
3. Unconfirmed destructive operations return `{"status": false, "confirmation_required": true}` — the AI must ask you to confirm
4. Read-only operations (get, list, status) pass through without any restriction

## Multi-Server Usage

All tools accept an optional `server` parameter to target a specific panel:

```python
# Use default server
system_get_status()

# Target a specific server
system_get_status(server="staging-01")
```

## Configuration Reference

| Field | Required | Default | Description |
|-------|----------|---------|-------------|
| `name` | Yes | — | Server identifier |
| `host` | Yes | — | Panel URL (e.g. `http://ip:8888`) |
| `token` | Yes | — | API token from panel settings |
| `verify_ssl` | No | `false` | Verify SSL certificates |
| `timeout` | No | `30` | Request timeout in seconds |

Optional top-level `upload:` section (applies to `file_upload_local`, `file_download_to_local`, `file_upload`):

| Field | Default | Description |
|-------|---------|-------------|
| `max_size_mb` | `200` | Largest file either direction |
| `chunk_mb` | `2` | Upload chunk size |
| `allowed_local_roots` | `[]` | Local directories the tools may read/write; empty = any path |

## Authentication

The MCP server uses aaPanel's native API token mechanism:

```
request_token = md5(request_time + md5(api_token))
```

This is sent as query parameters with each API request. No session cookies or login flows are needed.

## Project Structure

```
aapanel-mcp/
├── main.py                     # Entry point
├── requirements.txt
├── pyproject.toml
├── LICENSE
├── .gitignore
├── config/
│   ├── servers.yaml.example    # Example configuration (safe to commit)
│   └── servers.yaml            # Your actual config (gitignored)
└── aapanel_mcp/
    ├── __init__.py
    ├── main.py                 # Main entry
    ├── server.py               # MCP server setup
    ├── client.py               # aaPanel API client (retry, timeout, auth)
    ├── config.py               # Configuration management
    ├── safety.py               # Safety guard for destructive operations
    ├── utils/
    │   └── __init__.py         # Utility functions (format_response)
    └── tools/
        ├── system.py           # System tools (12)
        ├── sites.py            # Site tools (19)
        ├── databases.py        # Database tools (12)
        ├── ftp.py              # FTP tools (5)
        ├── files.py            # File tools (15)
        ├── transfer.py         # Local-disk transfer tools (2)
        ├── firewall.py         # Firewall tools (8)
        ├── crontab.py          # Crontab tools (7)
        ├── ssl.py              # SSL tools (8)
        ├── panel_config.py     # Config tools (14)
        ├── plugins.py          # Plugin tools (8)
        ├── docker.py           # Docker tools (10)
        ├── projects.py         # Project tools (8)
        ├── logs.py             # Log tools (8)
        ├── ssh.py              # SSH tools (4)
        ├── terminal.py         # Terminal bridge tools (4)
        ├── backup.py           # Backup/task tools (6)
        ├── monitoring.py       # Monitoring tools (5)
        ├── deployment.py       # Deployment tools (3)
        ├── optimization.py     # Optimization tools (67)
        └── security.py         # Security tools (59)
```

## Contributing

Contributions are welcome! aaPanel updates may change API endpoints, so community help keeping this project up-to-date is greatly appreciated.

### How to Fix Broken Endpoints

If a tool returns a 404 error or unexpected response after an aaPanel update:

1. **Find the broken tool** — check which tool returned the error and which file it's in (`aapanel_mcp/tools/*.py`)
2. **Find the correct endpoint** — open aaPanel's web UI, use browser DevTools (Network tab) to see which API endpoint the UI calls for the same action
3. **Update the endpoint** — edit the corresponding `client.request("/path?action=ActionName", params)` call in the tool file
4. **Test** — restart the MCP server and call the tool to verify
5. **Submit a PR** — with a description like "Fix endpoint for tool X (aaPanel v8.x)"

### Common Endpoint Patterns

aaPanel uses a few consistent patterns:

| Pattern | Example | Used for |
|---------|---------|----------|
| `/data?action=getData&table=X` | `/data?action=getData&table=sites` | Listing data (sites, databases, firewall, etc.) |
| `/module?action=ActionName` | `/database?action=AddDatabase` | Module-specific actions |
| `/config?action=get_config` | `/config?action=get_config` | Panel configuration |
| `/plugin?action=a` | `/plugin?action=a` | Plugin operations |
| `/ajax?action=GetX` | `/ajax?action=GetNginxStatus` | Real-time status/monitoring |
| `/system?action=GetX` | `/system?action=GetNetWork` | System information |

### Development Setup

```bash
git clone https://github.com/nipunanirmal/aapanel-mcp.git
cd aapanel-mcp
pip install -r requirements.txt
cp config/servers.yaml.example config/servers.yaml
# Edit servers.yaml with your panel details
python main.py
```

### Building Standalone Binaries

```bash
pip install pyinstaller
pyinstaller aapanel_mcp.spec
# Binary is in dist/aapanel-mcp/aapanel-mcp
```

### Guidelines

- Keep changes minimal and focused
- Test against a real aaPanel instance before submitting
- Update the version compatibility table in this README if you test against a new aaPanel version
- Don't commit real credentials (servers.yaml is gitignored)

## Developed Using

This project was developed using **GLM 5.2 HIGH** (Zhipu AI) as the coding assistant, with all endpoints tested against a live aaPanel v8.0.4 instance. The v8.0.7 compatibility audit and endpoint fixes were performed with **Devin** (Cognition AI).

## License

MIT — see [LICENSE](LICENSE)
