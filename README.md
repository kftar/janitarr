# janitarr

Janitor for *arr — keeps the download queue of **Radarr**, **Radarr-4k** and **Sonarr** clean.

## What it is

`ImportBlockedCleaner` watches the *arr download queue for downloads that are stuck and
cannot be imported (for example "found multiple movies/series"). For each stuck download
it tries to fix the problem automatically; if it cannot fix it, it removes the download
and blocklists it so it is not downloaded again.

Inspired by [arr-scripts](https://github.com/RandomNinjaAtk/arr-scripts).

## How to install

`janitarr.sh` handles Linux (Docker or bare-metal); `janitarr.ps1` handles Windows.

### Docker (LinuxServer Radarr / Sonarr containers)

Run this once inside each *arr container (Radarr, Radarr-4k and Sonarr):

```bash
curl -fsSL https://raw.githubusercontent.com/kftar/janitarr/main/janitarr.sh | bash
```

It detects that it is running in a container, installs the cleaner plus a boot hook that
keeps it up to date, and then you just restart the container.

### Linux (bare-metal, systemd)

Requires Python 3 and systemd. Run as root, once per arr config folder:

```bash
sudo bash janitarr.sh --config-dir /path/to/arr/config
```

This installs a systemd service + timer (fires every 15 minutes by default).

### Windows (Task Scheduler)

Requires Python 3. Run in an Administrator PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\janitarr.ps1 -ConfigDir "C:\ProgramData\Radarr"
```

This registers a scheduled task that runs the cleaner every 15 minutes.

## How to use (parameters)

The settings are in `import-blocked-cleaner.conf` in your arr config folder
(`/config/import-blocked-cleaner.conf` in Docker). Edit the values, then restart the
container / re-run the installer for them to take effect.

| Setting | Default | What it does |
| --- | --- | --- |
| `enableImportBlockedCleaner` | `true` | Turn the cleaner on (`true`) or off (`false`). |
| `importBlockedCleanerScriptInterval` | `15m` | How often it runs. Use `s`, `m`, `h` or `d` (e.g. `30m`, `1h`). |
| `importBlockedCleanerTryFix` | `true` | Try to fix the stuck download first. Set `false` to skip fixing. |
| `importBlockedCleanerRemoveAndBlocklist` | `true` | If fixing fails, remove and blocklist the download. Set `false` to leave it in the queue. |
| `importBlockedCleanerDryRun` | `false` | Test mode: only write to the log, change nothing. |
| `importBlockedCleanerKeepBoth` | `true` | When a download is "not an upgrade of existing", keep both copies. Set `false` to remove and blocklist it instead. |
| `importBlockedCleanerMaxFilenameLength` | `90` | Rename video files with names longer than this. |
| `importBlockedCleanerSmallVideoPercent` | `50` | Delete extra video files smaller than this % of the largest video file. |
| `importBlockedCleanerStates` | `importPending,importBlocked,downloading` | Which queue states count as "stuck". Leave as-is unless you know you need to change it. |
| `importBlockedCleanerStatuses` | `warning,error` | Which queue statuses count as "stuck". Leave as-is unless you know you need to change it. |

Logs are written to `logs/ImportBlockedCleaner.log` inside your arr config folder,
rotated daily, and the last 5 copies are kept.

In Docker, `importBlockedCleanerScriptInterval` controls how often it runs. On bare-metal
and Windows the schedule is set by the systemd timer / scheduled task at install time.

## Star History

<a href="https://www.star-history.com/?repos=kftar%2Fjanitarr&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=kftar/janitarr&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=kftar/janitarr&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=kftar/janitarr&type=date&legend=top-left" />
 </picture>
</a>