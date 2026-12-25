# janitarr

Janitor for *arr — keeps the download queue of **Radarr**, **Radarr-4k** and **Sonarr** clean.

## What it is

`ImportBlockedCleaner` watches the *arr download queue for downloads that are stuck and
cannot be imported (for example "found multiple movies/series"). For each stuck download
it tries to fix the problem automatically; if it cannot fix it, it removes the download
and blocklists it so it is not downloaded again.

If a download is "not an upgrade of existing", it is copied next to the file you already
have instead — both copies are kept so you can pick the one you want in your media server.

Inspired by [arr-scripts](https://github.com/RandomNinjaAtk/arr-scripts).

## How to install

Run this once inside each *arr container (Radarr, Radarr-4k and Sonarr):

```bash
curl -fsSL https://raw.githubusercontent.com/kftar/janitarr/main/janitarr_init.bash | bash
```

The script detects which app it is, installs what it needs, and keeps itself up to date
automatically from then on. Nothing else to do.

## How to use (parameters)

The settings are in `/config/import-blocked-cleaner.conf`. Edit the values, then restart
the container for them to take effect.

| Setting | Default | What it does |
| --- | --- | --- |
| `enableImportBlockedCleaner` | `true` | Turn the cleaner on (`true`) or off (`false`). |
| `importBlockedCleanerScriptInterval` | `15m` | How often it runs. Use `s`, `m`, `h` or `d` (e.g. `30m`, `1h`). |
| `importBlockedCleanerTryFix` | `true` | Try to fix the stuck download first. Set `false` to skip fixing. |
| `importBlockedCleanerRemoveAndBlocklist` | `true` | If fixing fails, remove and blocklist the download. Set `false` to leave it in the queue. |
| `importBlockedCleanerDryRun` | `false` | Test mode: only write to the log, change nothing. |
| `importBlockedCleanerCompletedDir` | `/media/nzbdav/rclone/completed-symlinks` | Folder where your completed downloads are visible. |
| `importBlockedCleanerMaxFilenameLength` | `180` | Rename video files with names longer than this. |
| `importBlockedCleanerSmallVideoPercent` | `50` | Delete extra video files smaller than this % of the largest video file. |
| `importBlockedCleanerStates` | `importPending,importBlocked,downloading` | Which queue states count as "stuck". Leave as-is unless you know you need to change it. |
| `importBlockedCleanerStatuses` | `warning,error` | Which queue statuses count as "stuck". Leave as-is unless you know you need to change it. |

Logs are written to `/config/logs/ImportBlockedCleaner.log`, rotated daily, and the last
5 copies are kept.