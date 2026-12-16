# Media Automation Stack

A Docker Compose setup for automated media management running on TrueNAS, deployed via Dockge for easy stack management.

## Services

- **Gluetun** - VPN client (Surfshark) that routes all traffic for the *arr stack
- **qBittorrent** - Torrent client with WebUI on port 8080
- **Prowlarr** - Indexer manager on port 9696
- **Radarr** - Movie collection manager on port 7878
- **Sonarr** - TV show collection manager on port 8989
- **FlareSolverr** - Cloudflare bypass proxy on port 8191
- **Doplarr** - Discord requesting bot
- **Cleanuparr** - Queue cleaner on port 11011; blocklists malware/failed-import releases and searches for replacements
- **arr-mcp** - MCP server for requesting movies and series from an AI assistant, on the bridge at `172.20.0.20:8000` (no host port)
- **cloudflared** - Cloudflare Tunnel connector that publishes arr-mcp at `https://plexrequest.christofferbraun.com`

## Network Architecture

All *arr services and qBittorrent run through Gluetun's network stack, ensuring all traffic is routed through the VPN. FlareSolverr, arr-mcp, and cloudflared stay on the `arr_network` bridge (`172.20.0.0/16`) so public ingress does not hairpin through Surfshark.

Sonarr and Radarr share Gluetun's network namespace, so other containers reach them at Gluetun's bridge address: `http://172.20.0.2:8989` and `http://172.20.0.2:7878`. Gluetun's firewall accepts inbound traffic on `eth0` that is destined for its own docker subnet, which covers those ports from `arr_network`. `FIREWALL_INPUT_PORTS` is not set. `FIREWALL_OUTBOUND_SUBNETS` still allows the VPN namespace out to the LAN (`192.168.1.0/24`) and the bridge (`172.20.0.0/16`).

## Configuration Required

Before deploying, replace every `INSERT_HERE` in the compose file:

- `OPENVPN_USER` / `OPENVPN_PASSWORD` - Surfshark service credentials
- `SONARR__API` / `RADARR__API` / `DISCORD__TOKEN` - Doplarr
- `SONARR_API_KEY` / `RADARR_API_KEY` - arr-mcp (same keys as Doplarr; Settings → General → Security in each app)
- `ARR_MCP_TOKEN` - bearer token for the MCP server (`openssl rand -hex 32`)
- `TUNNEL_TOKEN` - Cloudflare named-tunnel token

Optional arr-mcp settings already have working defaults in the compose file: Sonarr `/tv` and `/anime`, Radarr `/movies`, and the quality profile with the lowest id. Uncomment `SONARR_QUALITY_PROFILE` or `RADARR_QUALITY_PROFILE` to pin a profile by name.

## Deployment via Dockge

This stack is managed through Dockge on TrueNAS:

1. Open Dockge web interface
2. Create a new stack or update the existing one
3. Paste the compose.yaml content
4. Update the configuration placeholders above
5. Click "Start" to deploy the stack

Dockge provides an easy way to start/stop the entire stack and monitor container logs from a single interface.

The arr-mcp image is pulled from GHCR. It is published by the **Publish arr-mcp** GitHub Actions workflow when `arr-mcp/` changes on `main` (or when that workflow is run manually). See [Request movies and TV from an AI](#request-movies-and-tv-from-an-ai) for making the package pullable.

## Request movies and TV from an AI

[arr-mcp/](arr-mcp/) is a small Python MCP server (official MCP Python SDK, Streamable HTTP, stateless JSON responses). It was written for this stack instead of adopting a public arr MCP project: those servers are either stdio-only, unauthenticated by default, or they don't know that TV is `/tv` and anime is `/anime`. The image is built from this repo so TrueNAS only has to pull it.

An assistant can search movies and series (including season episode counts), add them (monitor all, future, or specific seasons, search on add, anime root folder), monitor extra seasons of a show already in Sonarr, list quality profiles and root folders, read the download queue (including stalled torrents), remove a queue item after you confirm, read the upcoming calendar, and check whether a title is already in the library. If a search grabs nothing, it can list indexer releases and rejection reasons, indexer flags and health, and recent grab/fail history, then grab one release after you confirm.

The server listens only on the docker bridge:

| What | Value |
| --- | --- |
| Origin service URL (Cloudflare tunnel ingress) | `http://172.20.0.20:8000` |
| MCP path | `/mcp` |
| Public MCP URL | `https://plexrequest.christofferbraun.com/mcp` |
| Path-secret fallback | `https://plexrequest.christofferbraun.com/<token>/mcp` |

`cloudflared` is on `arr_network` at `172.20.0.21` and uses a token (`TUNNEL_TOKEN`). It does not carry an ingress file. The hostname route lives in Cloudflare and must target the static IP above, not a container DNS name and not a URL inside the VPN namespace.

### 1. API keys and bearer token

In Sonarr and Radarr: **Settings → General → Security → API Key**. Put each key in `SONARR_API_KEY` and `RADARR_API_KEY`. They are the same values Doplarr uses as `SONARR__API` and `RADARR__API`.

Generate the MCP token on any machine and paste it into `ARR_MCP_TOKEN`:

```sh
openssl rand -hex 32
```

The server refuses to start if the token or either API key is missing, still `INSERT_HERE`, or (for the token) shorter than 32 characters. The token may only contain letters, digits, `_`, and `-`, so the hex form works in both the Authorization header and the path fallback.

### 2. Publish or log in to GHCR

TrueNAS pulls `ghcr.io/christofferbraun/arr-mcp:latest`. The workflow pushes that name, tagged `latest` and the commit SHA, with the repo linked via `org.opencontainers.image.source`.

If this GitHub repo is private, the new GHCR package is private too, and an anonymous pull from TrueNAS fails. After the first successful workflow run, either:

- Open the `arr-mcp` package (repository → Packages, or your user packages) → **Package settings** → **Change visibility** → **Public**, or
- Log the TrueNAS host into GHCR with a personal access token that has `read:packages`. Do not put the token in `compose.yaml`:

```sh
docker login ghcr.io -u christofferbraun
```

Dockge uses the host Docker credentials for the pull.

### 3. Cloudflare tunnel

Create the named tunnel and the DNS route for `plexrequest.christofferbraun.com` yourself (API or Zero Trust dashboard). Point the public hostname at this origin:

```text
http://172.20.0.20:8000
```

Ingress snippet if you are calling the Cloudflare API (the catch-all rule is required):

```json
{
  "config": {
    "ingress": [
      {
        "hostname": "plexrequest.christofferbraun.com",
        "service": "http://172.20.0.20:8000"
      },
      {"service": "http_status:404"}
    ]
  }
}
```

DNS is a proxied CNAME from `plexrequest` to `<tunnel-id>.cfargotunnel.com`. Copy the tunnel's token into `TUNNEL_TOKEN`. No `httpHostHeader` override is required: the server accepts `Host: plexrequest.christofferbraun.com` and `Host: 172.20.0.20:8000`.

Leave arr-mcp and cloudflared off Gluetun's network namespace. Do not publish port 8000 on the host; the tunnel is the ingress. Sonarr and Radarr stay reachable on the LAN at their existing host ports and are not on this hostname.

Start the stack in Dockge. `cloudflared` waits until arr-mcp's healthcheck passes (`tools/list` with the bearer token).

### 4. Optional Cloudflare Access

You can put a Cloudflare Access application on `plexrequest.christofferbraun.com` with a Service Auth policy. Clients then also send `CF-Access-Client-Id` and `CF-Access-Client-Secret`.

Most AI connectors can set one `Authorization` header and cannot attach those extra headers. An Access policy that requires them will answer the connector with a login page instead of the MCP server. Skip Access unless the client can send the service-token headers. The bearer token is the check that works for an AI client, and it is required on every request either way.

### 5. Connect an AI client

Add a remote MCP server (Streamable HTTP):

- URL: `https://plexrequest.christofferbraun.com/mcp`
- Header name: `Authorization`
- Header value: `Bearer <ARR_MCP_TOKEN>` (the word Bearer, a space, then the token)

Example for clients that take a JSON config:

```json
{
  "mcpServers": {
    "arr": {
      "type": "http",
      "url": "https://plexrequest.christofferbraun.com/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_TOKEN"
      }
    }
  }
}
```

Grok and other remote connectors use the same two fields: the URL, and that Authorization header.

**Path secret, if the client has nowhere to put a header.** Use `https://plexrequest.christofferbraun.com/<token>/mcp` as the URL and send no Authorization header. The server strips the first path segment when it matches the token and then serves `/mcp`.

Tradeoff: the token is then part of the URL. It shows up in Cloudflare request logs, in the shell history of whoever ran curl, and in a `Referer` header if a browser ever loads that URL. Anyone who can read those logs can call the server. The header form keeps the token out of the URL. Use the path only for a client that cannot set headers, and rotate `ARR_MCP_TOKEN` if it leaks. arr-mcp redacts the token in its own logs; Cloudflare's logs still contain the path.

### Curl test

From anywhere once the hostname resolves:

```sh
curl -sS \
  -H "Authorization: Bearer $ARR_MCP_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  https://plexrequest.christofferbraun.com/mcp \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

A working server returns JSON whose `result.tools` names include `search_movies`, `search_series`, `add_movie`, `add_series`, `monitor_series_seasons`, `remove_queue_item`, `list_releases`, `get_indexer_status`, `get_history`, `grab_release`, `list_quality_profiles`, `list_root_folders`, `get_queue`, `get_calendar`, and `get_title_status`. This call does not touch Sonarr or Radarr. Omitting the header returns HTTP 401 `{"error":"unauthorized"}`.

Before DNS is in place, the same request from the TrueNAS host (the docker bridge is reachable there) is:

```sh
curl -sS \
  -H "Authorization: Bearer $ARR_MCP_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  http://172.20.0.20:8000/mcp \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

## Cleanuparr Setup

Cleanuparr shares Gluetun's network, so every service is reachable on `localhost`. In the Cleanuparr web UI:

1. **Download Clients** - add qBittorrent at `http://localhost:8080` with your WebUI username/password
2. **Arrs** - add Sonarr at `http://localhost:8989` and Radarr at `http://localhost:7878` with their API keys (Settings > General in each app)
3. **Malware Blocker** - enable it and point Sonarr and Radarr at their blocklists (see below). Make sure "delete known malware" / remove-when-nothing-left is on so bad torrents are blocklisted
4. **Queue Cleaner** - enable "Failed Imports" with a low strike count (1-3) so anything Sonarr/Radarr refuses to import is removed and blocklisted
5. **Search** - make sure searching for a replacement after removal is enabled

### Blocklists

[blocklists/](blocklists/) holds the Malware Blocker blacklists, one per arr: `sonarr.txt` and `radarr.txt`. One pattern per line, no comments. `*.exe` matches names ending in `.exe`; `regex:<pattern>` is also supported. Matching files are skipped in qBittorrent, and a torrent with nothing left is removed, blocklisted and re-searched.

Copy them to TrueNAS under Cleanuparr's config folder (`/mnt/crucialssd/cleanuparr/blocklists/`, which is `/config/blocklists/` inside the container):

```sh
# From this repo on your PC
scp blocklists/*.txt truenas_admin@192.168.1.202:/tmp/

# On TrueNAS
sudo mkdir -p /mnt/crucialssd/cleanuparr/blocklists
sudo mv /tmp/sonarr.txt /tmp/radarr.txt /mnt/crucialssd/cleanuparr/blocklists/
sudo chown -R 568:568 /mnt/crucialssd/cleanuparr/blocklists
```

In Cleanuparr > Malware Blocker, set for each arr:

| Arr    | Blocklist Path                   | Blocklist Type |
|--------|----------------------------------|----------------|
| Sonarr | `/config/blocklists/sonarr.txt`  | Blacklist      |
| Radarr | `/config/blocklists/radarr.txt`  | Blacklist      |

After editing a list, copy it over again and restart Cleanuparr.

## Access

Once running, access the services at:

- qBittorrent: http://truenas-ip:8080
- Prowlarr: http://truenas-ip:9696
- Radarr: http://truenas-ip:7878
- Sonarr: http://truenas-ip:8989
- Cleanuparr: http://truenas-ip:11011
- FlareSolverr: http://truenas-ip:8191
- MCP (public): https://plexrequest.christofferbraun.com/mcp
