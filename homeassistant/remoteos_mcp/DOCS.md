# remoteos-mcp as a Home Assistant app

This app runs the [remoteos-mcp](https://github.com/zbynekdrlik/remoteos-mcp) server on a Home Assistant
device. An MCP client with the app's key gets Shell, file and network tools on port 8092. There is no
screen in the container, so there are no desktop tools.

## Access to this app is full control of the device

**Protection mode must be OFF.** With it on, the Supervisor does not give the app the Docker socket, and
the app stops at once and says so in its log. Whoever has the key can use Docker, and Docker is root on the
device: every app, every file, every secret of Home Assistant. Give access to this machine only to someone
who may have all of that. The port speaks plain HTTP: keep it inside a trusted network.

| Right in `config.yaml` | Why |
|---|---|
| `host_network` | The server answers on the device's own address, and its network tools see the LAN |
| `host_uts` | `/health` and the MCP client see the device's hostname, not the container's |
| `docker_api` | `docker` in Shell. Needs protection mode off |
| `hassio_api`, `hassio_role: manager` | The Supervisor API in Shell: apps, backups, updates, host, network |

The app maps no folder of the device and asks for no extra Linux capability: Docker reaches both.

## Install

You need a shell on the device with the local apps folder and Docker: the "Advanced SSH & Web Terminal" app,
with its own protection mode off. (The official "Terminal & SSH" app has the folder as `/local_apps` and has no
Docker, so it cannot read the key.) Use a release that contains this folder: 0.7.0.dev82 or newer.

1. Put the folder on the device. The app installs the release its folder comes from. Go on only when the last
   line says `ready`:

   ```bash
   (
     set -euo pipefail
     tag=vX.Y.Z   # the release
     new=$(mktemp -d)
     trap 'rm -rf "$new"' EXIT
     curl -fsSL "https://github.com/zbynekdrlik/remoteos-mcp/archive/refs/tags/$tag.tar.gz" \
       | tar -xz -C "$new" --strip-components=1
     test -f "$new/homeassistant/remoteos_mcp/config.yaml"
     sudo rm -rf /addons/remoteos_mcp
     sudo cp -r "$new/homeassistant/remoteos_mcp" /addons/
     echo "ready: $tag"
   )
   ```

2. Let the Supervisor build it: `ha store reload`, then `ha apps install local_remoteos_mcp`. The build
   downloads the Python image and the packages, so it takes some minutes.
3. In Home Assistant open the app's page (Settings, Apps, remoteos-mcp). Turn **Protection mode** off and
   **Watchdog** on. "Start on boot" is on by default. The watchdog is off after an install: without it the
   Supervisor does not restart an app that died.
4. `ha apps start local_remoteos_mcp`, then check: `curl -s http://127.0.0.1:8092/health` shows the version
   and the device's hostname.

## The key

The first start creates the key in the app's private data folder (`/data/auth_key` in the container, mode
0600). It stays the same across restarts, rebuilds and updates. It is in no image, log or command line.
Uninstalling the app deletes it. A Home Assistant backup that includes this app contains it.

Read it once, straight into the program that stores it, so it appears on no screen and in no log. Do not
read it through an MCP client's Shell: the reply ends up in that client's transcript. From the computer that
runs the gateway:

```bash
ssh <device> 'sudo docker exec $(sudo docker ps -q --filter "name=^(app|addon)_local_remoteos_mcp$") cat /data/auth_key' \
  | remoteos-gateway machine set-key <name> --url http://<device>:8092/mcp --org <org>
```

A new key: delete `/data/auth_key` the same way (`rm` instead of `cat`), restart the app, read the new one.
A key file that is empty or damaged is never replaced: the app stops and says so.

## Upgrade

The version on the app's page is the remoteos release in the image. Do step 1 of the install with the new
tag, then:

```bash
ha store reload
ha apps update local_remoteos_mcp
```

The Supervisor builds the new image first and then replaces the container. `ha apps rebuild` is not an
upgrade: it builds the same version again. The `SelfUpgrade` tool and the daily updater of other boxes do
nothing here: they refuse and name these steps.

## Use

- `docker ps`, `docker logs homeassistant`, `docker exec homeassistant ...`.
- A file of the device: `docker run --rm -v /mnt/data/supervisor:/d alpine ls /d`.
- The Supervisor API: `curl -s --unix-socket "$SUPERVISOR_SOCKET" http://supervisor/supervisor/info`. The
  socket (Supervisor 2026.11 or newer) needs no token. `http://supervisor` with the header
  `Authorization: Bearer $SUPERVISOR_TOKEN` works too, but the Supervisor reports it as deprecated.
- A command that stops or updates this app ends its own Shell call. The Supervisor still finishes it.
- Shell runs in the app's container (Alpine Linux, root). What you install there is gone at the next start.
