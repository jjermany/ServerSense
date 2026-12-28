# Unraid installation

ServerSense is designed to run as one Docker container. The Community Applications template is a draft pending submission; it uses the public GitHub Container Registry image.

Array capacity comes from `/var/local/emhttp/disks.ini`: ServerSense sums assigned data-disk filesystem totals and free space while excluding parity, boot, and named pools. `/mnt/user` is never used for array capacity, because Unraid user shares can combine array and pool content.

## Manual Docker setup

Build or pull the ServerSense image, then create a container with:

- Web UI port: container `8080`, host `8080` or another free port.
- `/config` → `/mnt/user/appdata/serversense` read/write.
- `/var/local/emhttp` → `/var/local/emhttp` read-only.
- `/etc/unraid-version` → `/etc/unraid-version` read-only.
- `/dev` → `/dev` read-only for SMART access.
- Extra Parameters: `--cap-add=SYS_RAWIO --device-cgroup-rule='b 8:* r' --device-cgroup-rule='b 259:* r'` for read-only SATA/SAS and NVMe access, including SAT passthrough.
- `/var/run/docker.sock` → `/var/run/docker.sock` read-only for container inventory.
- Optional, for the library and storage scans: one path mapping `/mnt` → `/mnt`, read-only. It includes `/mnt/user`, so do not add a separate `/mnt/user` mapping; it would lie on top of `/mnt` with its own access mode.
- Optional library scan: open **Settings → Integrations → Library folders**, click **Browse**, and choose each movie, TV or music folder, for example `/mnt/user/Movies`. Do not save `/mnt/user` itself.
- Optional storage usage scan: open **Settings → Integrations → Storage usage scan → Scan settings**, choose `/mnt` with **Browse**, save and click **Scan now**. This lets SENSE answer what is using array space, including hardlinked and duplicated downloads. The scan reads file sizes only and wakes sleeping disks when it runs.
- Optional download cleanup: add qBittorrent and Plex under **Settings → Integrations**, click **Scan now**, then select safe downloads on the **Storage** page and paste the generated command into the Unraid terminal. The `/mnt` mapping can stay read-only; the command runs on the server, outside ServerSense. To delete from the Storage page instead, set **File access** to **Allow deleting downloads** in the scan settings, and change the `/mnt` mapping to Read/Write so downloads that are not in qBittorrent can be removed too.
- `SERVERSENSE_SECRET_KEY` → a stable random 64-character hex string.
- `TZ=America/Chicago` (or another valid IANA timezone) for every displayed date and time.

Example command:

```bash
docker run -d \
  --name serversense \
  --restart unless-stopped \
  --security-opt no-new-privileges:true \
  --cap-add SYS_RAWIO \
  -p 8080:8080 \
  -e SERVERSENSE_SECRET_KEY="$(openssl rand -hex 32)" \
  -e TZ=America/Chicago \
  -v /mnt/user/appdata/serversense:/config \
  -v /var/local/emhttp:/var/local/emhttp:ro \
  -v /etc/unraid-version:/etc/unraid-version:ro \
  -v /dev:/dev:ro \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  --device-cgroup-rule='b 8:* r' \
  --device-cgroup-rule='b 259:* r' \
  ghcr.io/jjermany/serversense:latest
```

Save the generated secret in a password manager before running the container. Reuse it on every update; it protects encrypted provider credentials.

After applying or updating the template, verify SMART access with the container's exact,
case-sensitive name and one physical device reported by `disks.ini`:

```bash
docker exec ServerSense smartctl -a -j /dev/sde
```

An `Operation not permitted` message or an SAT response containing only the device header
means the container was not recreated with `SYS_RAWIO` and the device cgroup rules. Do not
enable privileged mode. Edit the container, switch to Advanced View, confirm all three entries
are present under Extra Parameters, and apply the update.

## Updating and backup

Stop the container, back up `/mnt/user/appdata/serversense`, pull/build the new image, and recreate the container with the same paths and secret. Startup automatically runs database migrations. Restoring the appdata directory and the same secret restores the installation.

## Security notes

The Docker socket grants meaningful host visibility even with a read-only filesystem mount. The ServerSense collector only performs container inventory reads; the API and SENSE tool registry provide no Docker control operation. Avoid public port forwarding. Use a trusted VPN or authenticated HTTPS reverse proxy for remote access.
