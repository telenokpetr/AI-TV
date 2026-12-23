# Series imports from qBittorrent

Enable the optional `torrents` Docker Compose profile and mount a qBittorrent credentials JSON file at `secrets/qbittorrent.json`. Set `TORRENT_DOWNLOAD_ROOT` to the host folder that qBittorrent sees as `/data/downloads`. The importer needs write access to this folder's `complete/iptv-my-series` subtree, the IPTV data directory and `MEDIA_ROOT/Series`.

Run the importer with the qBittorrent filesystem UID/GID. Grant that UID access to its credentials file, SQLite database and import manifests, and write access to Series. The controller needs read access to published files. The importer publishes directories with mode 0755 and video files with mode 0644. The NAS deployment uses separate controller and importer UIDs with explicit filesystem ACLs.

Add series torrents to the category `iptv-my-series`. Its default save path is `/data/downloads/complete/iptv-my-series`. The importer polls every 30 seconds.

Completed, selected video files are validated before copying. A persisted manifest records original paths, destination paths, sizes and checksums. Copies are staged in a hidden directory, verified and published as one directory before original videos are removed. A failed transfer can be retried. Other files in the torrent remain in the downloads folder.

The torrent is stopped before transfer and its entry is retained with the tag `iptv-imported`. Its original data paths now refer to files that have moved, so a manual recheck or restart may display missing-data information. The published Series copy is independent of deleting the original torrent entry.

The importer regenerates the next broadcast day's program from cached media. It leaves the current broadcast program running. Regular preparation continues at 01:00 and the next program begins at 06:00.

## TerraMaster desktop

Run `python3 scripts/install_tos_shortcut.py --url http://YOUR_NAS:8080/ --icon src/iptv_manager/static/icon.png` on a TOS 6 NAS to register **AI-TV — управление**. The script backs up the module list, adds the icon and configures a same-origin `/ai-tv/` Nginx route. The management dashboard opens inside the TOS desktop window, without a separate browser toolbar. Its module configuration requests a close-only title bar. Refresh the TOS desktop after registration. Firmware upgrades may replace custom desktop entries, in which case rerun the script.

You can add `.torrent` files, magnet links and YouTube/VK video URLs directly from the Downloads section. Download progress, speed and estimated remaining time appear per job. Imported torrent entries remain stopped and are protected against restarting from the AI-TV panel.
