# janitarr

Janitor for *arr — a standalone queue cleaner for **Radarr**, **Radarr-4k** and **Sonarr**.

`ImportBlockedCleaner` watches the *arr download queue for items that are stuck in an
import state (for example *"found multiple movies/series"*). For each stuck item it
first tries to repair the download, and only if that fails does it remove the item
from the download client and blocklist it.

It does **not** depend on [arr-scripts](https://github.com/RandomNinjaAtk/arr-scripts)
(no `extended.conf`, no `jq`/`xq`, ...). It only needs `bash`, `curl` and `python3`,
and the Python helper uses the standard library only.

## What it does

For every queue item whose `trackedDownloadState` and `trackedDownloadStatus` match the
configured values, the cleaner tries to repair it (`tryFix`):

1. Resolve the target movie (Radarr) or series + episodes (Sonarr) from the queue
   record or the grab history.
2. Locate the completed release folder (the queue item's `outputPath`, or under
   `importBlockedCleanerCompletedDir`).
3. Clean the folder:
   - delete small extra video files (smaller than `smallVideoPercent` % of the largest
     video file),
   - shorten an over-long video filename.
4. Trigger a `ManualImport` for the kept video file.

If the repair works, the item leaves the queue on its own. If it cannot be repaired
(and `removeAndBlocklist` is enabled) the item is removed from the download client,
blocklisted and not re-downloaded. With `dryRun` enabled nothing is changed — it only
logs what it would do.

> The Sonarr helper additionally re-checks a pending `ManualImport` command on the next
> run (Sonarr's command queue can be busy for a long time), while the Radarr helper must
> see the import complete within the current run.

## Repository layout

| Path | Installed to | Purpose |
| --- | --- | --- |
| [`janitarr_init.bash`](./janitarr_init.bash) | `/config/custom-cont-init.d/janitarr_init.bash` | Universal installer + self-update hook |
| [`custom-services.d/ImportBlockedCleaner`](./custom-services.d/ImportBlockedCleaner) | `/config/custom-services.d/ImportBlockedCleaner` | s6 service that schedules the cleaner |
| [`radarr/ImportBlockedCleaner.py`](./radarr/ImportBlockedCleaner.py) | `/config/scripts/ImportBlockedCleaner.py` | Radarr Python helper |
| [`sonarr/ImportBlockedCleaner.py`](./sonarr/ImportBlockedCleaner.py) | `/config/scripts/ImportBlockedCleaner.py` | Sonarr Python helper |
| [`import-blocked-cleaner.conf`](./import-blocked-cleaner.conf) | `/config/import-blocked-cleaner.conf` | Default settings (not overwritten if present) |

The bash service reads `ApiKey`, `Port` and `UrlBase` from `/config/config.xml`, so the
same service works for Radarr, Radarr-4k and Sonarr.

## Install

Run **once inside each container** (Radarr, Radarr-4k and Sonarr):

```bash
curl -fsSL https://raw.githubusercontent.com/kftar/janitarr/main/janitarr_init.bash | bash
```

`janitarr_init.bash`:

- detects the app from `/config` (`sonarr.db` / `radarr.db`; Radarr-4k uses the Radarr
  helper),
- installs `python3` with `apk` if it is missing,
- downloads / updates the service, the Python helper and (if not already present) the
  config file,
- copies itself to `/config/custom-cont-init.d/janitarr_init.bash`.

### Self-update

Because the installer is placed in `custom-cont-init.d`, the container runs it on every
boot and pulls the latest files from this repository (via `main`). Re-running the install
command does the same thing, so nothing has to be updated by hand.

## Configuration

Settings live in `/config/import-blocked-cleaner.conf`:

| Option | Default | Description |
| --- | --- | --- |
| `enableImportBlockedCleaner` | `true` | Enable/disable the service |
| `importBlockedCleanerScriptInterval` | `15m` | Time between runs (`s`/`m`/`h`/`d`) |
| `importBlockedCleanerStates` | `importPending,importBlocked,downloading` | `trackedDownloadState` values to act on |
| `importBlockedCleanerStatuses` | `warning,error` | `trackedDownloadStatus` values to act on |
| `importBlockedCleanerTryFix` | `true` | Try to repair the item before removing it |
| `importBlockedCleanerRemoveAndBlocklist` | `true` | Remove + blocklist when repair fails |
| `importBlockedCleanerDryRun` | `false` | Log actions only, change nothing |
| `importBlockedCleanerCompletedDir` | `/media/nzbdav/rclone/completed-symlinks` | Where completed release folders are exposed |
| `importBlockedCleanerMaxFilenameLength` | `180` | Rename video filenames longer than this |
| `importBlockedCleanerSmallVideoPercent` | `50` | Delete video files smaller than this % of the largest |

Logs are written to `/config/logs/ImportBlockedCleaner.log` (rotated at 1 MiB).

## License

[GPL-3.0](./LICENSE)
