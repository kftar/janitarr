#!/usr/bin/env python3
"""ImportBlockedCleaner helper for Sonarr.

Called by the ImportBlockedCleaner bash custom service with:

  argv[1]  arrUrl                       e.g. http://127.0.0.1:8989
  argv[2]  arrApiKey
  argv[3]  arrApiVersion                e.g. v3
  argv[4]  states csv                   trackedDownloadState values to act on
  argv[5]  statuses csv                 trackedDownloadStatus values to act on
  argv[6]  tryFix                       "true"/"false"
  argv[7]  removeAndBlocklist           "true"/"false"
  argv[8]  dryRun                       "true"/"false"
  argv[9]  completedDir                 nzbdav completed-symlinks dir
  argv[10] maxFilenameLength            rename video basenames longer than this
  argv[11] smallVideoPercent            delete video files smaller than this %
                                        of the largest video file

For every matching queue item it first tries to repair the download (delete
small extra video files, rename over-long file names, manual-import the kept
video file for the series/episodes from the queue record or the grab history)
and only when that does not make the item leave the queue it removes the item
from the download client and blocklists it.

Items reported as "not an upgrade of existing" are instead imported by copying
the new video file(s) next to the existing one(s) (both copies kept), then
removed from the download client without blocklisting.

Only the Python standard library is used.
"""

import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

VIDEO_EXTS = {
    ".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".m2ts",
    ".mpg", ".mpeg", ".flv", ".webm", ".vob", ".iso", ".divx", ".3gp", ".ogm",
}

_dir_cache = {}


def out(msg):
    print(msg, flush=True)


_NOT_UPGRADE_RE = re.compile(r"not an? upgrade for existing", re.IGNORECASE)


def is_not_upgrade(rec):
    text = json.dumps(rec.get("statusMessages") or [], ensure_ascii=False)
    text += " " + (rec.get("errorMessage") or "")
    return bool(_NOT_UPGRADE_RE.search(text))


def unique_path(dest_dir, filename):
    base, ext = os.path.splitext(filename)
    candidate = os.path.join(dest_dir, filename)
    n = 2
    while os.path.exists(candidate):
        candidate = os.path.join(dest_dir, "%s - %d%s" % (base, n, ext))
        n += 1
    return candidate


class Arr:
    def __init__(self, url, api_key, api_version):
        self.url = (url or "").rstrip("/")
        self.key = api_key or ""
        self.version = api_version or "v3"

    def call(self, path, params=None, method="GET", body=None, timeout=60):
        query = dict(params or {})
        query["apikey"] = self.key
        url = "%s/api/%s/%s?%s" % (
            self.url, self.version, path, urllib.parse.urlencode(query),
        )
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            raise RuntimeError("HTTP %s %s %s: %s" % (exc.code, method, path, raw[:300]))
        except Exception as exc:  # noqa: BLE001 - reported as a message
            raise RuntimeError("%s %s: %s" % (method, path, exc))
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw

    def queue_records(self):
        records = []
        page = 1
        while page <= 300:
            d = self.call(
                "queue",
                {
                    "page": page,
                    "pageSize": 250,
                    "sortKey": "id",
                    "sortDirection": "ascending",
                    "includeUnknownSeriesItems": "true",
                },
            )
            recs = (d or {}).get("records") or []
            total = (d or {}).get("totalRecords") or 0
            records.extend(recs)
            if not recs or len(records) >= total:
                break
            page += 1
        return records

    def history_series_id(self, download_id):
        if not download_id:
            return None
        try:
            d = self.call("history", {"downloadId": download_id, "pageSize": 20})
        except RuntimeError:
            return None
        recs = (d or {}).get("records") or []
        grabs = [
            h for h in recs
            if (h.get("eventType") or "").lower() == "grabbed" and h.get("seriesId")
        ]
        if not grabs:
            return None
        grabs.sort(key=lambda h: h.get("date") or "")
        return grabs[-1].get("seriesId")

    def series(self, series_id):
        if not series_id:
            return None
        try:
            return self.call("series/%s" % series_id)
        except RuntimeError:
            return None


def listdir_cached(path):
    if path not in _dir_cache:
        try:
            _dir_cache[path] = sorted(os.listdir(path))
        except OSError:
            _dir_cache[path] = []
    return _dir_cache[path]


def title_without_nzb(title):
    t = (title or "").strip()
    if t.lower().endswith(".nzb"):
        t = t[:-4]
    return t


def find_completed_folder(completed_dir, title):
    if not completed_dir or not os.path.isdir(completed_dir):
        return None
    name = title_without_nzb(title)
    if not name:
        return None
    cats = listdir_cached(completed_dir)
    for c in cats:
        p = os.path.join(completed_dir, c, name)
        if os.path.isdir(p):
            return p
    lower = name.lower()
    for c in cats:
        cp = os.path.join(completed_dir, c)
        for d in listdir_cached(cp):
            if d.lower() == lower:
                return os.path.join(cp, d)
    return None


def sanitize_name(text):
    good = "".join(ch for ch in (text or "") if ch not in '\\/:*?"<>|')
    good = " ".join(good.split()).strip(" .")
    return good or "episode"


def list_video_files(folder):
    videos = []
    for root, _dirs, files in os.walk(folder):
        for fn in files:
            if os.path.splitext(fn)[1].lower() in VIDEO_EXTS:
                p = os.path.join(root, fn)
                try:
                    sz = os.path.getsize(p)
                except OSError:
                    sz = 0
                videos.append((p, sz))
    videos.sort(key=lambda x: x[1], reverse=True)
    return videos


def main_videos(videos, small_pct):
    if not videos:
        return []
    largest_sz = videos[0][1]
    kept = [videos[0]]
    for p, sz in videos[1:]:
        if largest_sz <= 0 or sz * 100 >= largest_sz * small_pct:
            kept.append((p, sz))
    return kept


def cleanup_folder(videos, rename_base, dry_run, max_fn_len, small_pct):
    """Delete small extra videos (keep the largest) and shorten a too-long name."""
    msgs = []
    if not videos:
        msgs.append("no video files found in folder")
        return None, msgs
    largest, largest_sz = videos[0]
    msgs.append("largest video file: %s (%d bytes)" % (largest, largest_sz))
    for p, sz in videos[1:]:
        if largest_sz > 0 and sz * 100 < largest_sz * small_pct:
            if dry_run:
                msgs.append("would delete small video file: %s (%d bytes)" % (p, sz))
            else:
                try:
                    os.remove(p)
                    msgs.append("deleted small video file: %s (%d bytes)" % (p, sz))
                except OSError as exc:
                    msgs.append("failed to delete small video file %s: %s" % (p, exc))
        else:
            msgs.append(
                "kept extra video file (not < %d%% of largest): %s (%d bytes)"
                % (small_pct, p, sz)
            )
    base = os.path.basename(largest)
    if (len(base) > max_fn_len or len(largest) > 240) and rename_base:
        ext = os.path.splitext(base)[1]
        title = sanitize_name(rename_base)
        limit = max(20, max_fn_len - len(ext))
        new_name = title[:limit].rstrip(" .") + ext
        new_path = os.path.join(os.path.dirname(largest), new_name)
        if new_path != largest:
            suffix = 2
            while os.path.exists(new_path):
                new_name = "%s-%d%s" % (title[: max(10, limit - 4)].rstrip(" ."), suffix, ext)
                new_path = os.path.join(os.path.dirname(largest), new_name)
                suffix += 1
            if dry_run:
                msgs.append("would rename too-long file: %s -> %s" % (largest, new_path))
            else:
                try:
                    os.rename(largest, new_path)
                    msgs.append("renamed too-long file: %s -> %s" % (largest, new_path))
                    largest = new_path
                except OSError as exc:
                    msgs.append("failed to rename %s: %s" % (largest, exc))
    return largest, msgs


def list_related_manual_commands(arr, download_id, target_path):
    """ManualImport commands (pending or finished) for this download/file."""
    try:
        cmds = arr.call("command", {"page": 1, "pageSize": 200})
    except RuntimeError:
        return None
    if not isinstance(cmds, list):
        return []
    out_cmds = []
    for c in cmds:
        if (c.get("name") or "").lower() != "manualimport":
            continue
        files = ((c.get("body") or {}).get("files") or [])
        hit = False
        for f in files:
            p = f.get("path") or ""
            if p and os.path.normpath(p) == os.path.normpath(target_path):
                hit = True
            if download_id and f.get("downloadId") == download_id:
                hit = True
        if hit:
            out_cmds.append(c)
    return out_cmds


def manual_import(arr, qid, download_id, cand, target_path):
    """Post a Sonarr ManualImport command for the target file (if needed).

    Returns True when the import succeeded, False when it failed, None when a
    ManualImport command is still queued/started (the next run re-checks it).
    """
    series = cand.get("series") or {}
    episodes = cand.get("episodes") or []
    episode_ids = [e.get("id") for e in episodes if e.get("id")]
    if not episode_ids:
        out("%s :: manual import candidate has no episodes - cannot import" % qid)
        return False

    related = list_related_manual_commands(arr, download_id, target_path)
    if related:
        pending = [
            c for c in related
            if (c.get("status") or "").lower() in ("queued", "started")
        ]
        if pending:
            p = pending[0]
            out(
                "%s :: ManualImport command id=%s is %s - waiting for it to run"
                % (qid, p.get("id"), p.get("status"))
            )
            return None
        latest = max(related, key=lambda c: c.get("id") or 0)
        st = (latest.get("status") or "").lower()
        res = str(latest.get("result") or "").lower()
        if st == "completed" and res in ("successful", "true"):
            out(
                "%s :: earlier ManualImport command id=%s completed successfully"
                % (qid, latest.get("id"))
            )
            return True
        out(
            "%s :: earlier ManualImport command id=%s status=%s result=%s -> treating as failed"
            % (qid, latest.get("id"), st, res)
        )
        return False

    body = {
        "name": "ManualImport",
        "importMode": "move",
        "files": [
            {
                "path": cand.get("path") or target_path,
                "folderName": cand.get("folderName"),
                "seriesId": series.get("id") or 0,
                "episodeIds": episode_ids,
                "quality": cand.get("quality"),
                "languages": cand.get("languages"),
                "releaseGroup": cand.get("releaseGroup"),
                "indexerFlags": cand.get("indexerFlags") or 0,
                "releaseType": cand.get("releaseType"),
                "downloadId": cand.get("downloadId") or download_id,
            }
        ],
    }
    try:
        resp = arr.call("command", method="POST", body=body)
    except RuntimeError as exc:
        out("%s :: ManualImport command failed: %s" % (qid, exc))
        return False
    cmd_id = resp.get("id") if isinstance(resp, dict) else None
    out(
        "%s :: posted ManualImport command id=%s for series [%s][%s] episodes=%s file=%s"
        % (
            qid, cmd_id, series.get("title"), series.get("id"),
            episode_ids, cand.get("path") or target_path,
        )
    )
    # One quick check only: Sonarr's command queue can be busy for a long time
    # (huge queue). If it has not finished we pick the result up next run.
    time.sleep(1)
    if cmd_id:
        try:
            cmd = arr.call("command/%s" % cmd_id)
            if isinstance(cmd, dict):
                st = (cmd.get("status") or "").lower()
                res = str(cmd.get("result") or "").lower()
                if st == "completed" and res in ("successful", "true"):
                    out("%s :: ManualImport command id=%s completed successfully" % (qid, cmd_id))
                    return True
                if st in ("failed", "aborted"):
                    out(
                        "%s :: ManualImport command id=%s %s result=%s"
                        % (qid, cmd_id, st, str(cmd.get("result"))[:200])
                    )
                    return False
        except RuntimeError:
            pass
    out(
        "%s :: ManualImport command id=%s pending - will re-check next run"
        % (qid, cmd_id)
    )
    return None


def attempt_fix(arr, rec, opts):
    qid = rec.get("id")
    title = rec.get("title") or ""
    download_id = rec.get("downloadId") or ""
    series_id = rec.get("seriesId")
    source = "queue record"
    if not series_id:
        series_id = arr.history_series_id(download_id)
        source = "grab history"
    series = arr.series(series_id) if series_id else None
    if series_id:
        out(
            "%s (%s) :: target series from %s: seriesId=%s [%s][%s]"
            % (qid, title, source, series_id,
               (series or {}).get("title"), (series or {}).get("year"))
        )
    else:
        out("%s (%s) :: no series id in queue record or grab history" % (qid, title))

    folder = rec.get("outputPath") or ""
    if not folder or not os.path.isdir(folder):
        folder = find_completed_folder(opts["completed_dir"], title) or ""
    if not folder or not os.path.isdir(folder):
        out(
            "%s (%s) :: no completed folder found for '%s' - cannot fix locally"
            % (qid, title, title_without_nzb(title))
        )
        return False
    out("%s (%s) :: completed folder: %s" % (qid, title, folder))

    try:
        d = arr.call("manualimport", {"folder": folder, "downloadId": download_id})
    except RuntimeError as exc:
        # API timeouts happen while Sonarr is busy with a big queue: retry next run
        out(
            "%s (%s) :: manualimport lookup failed (will retry next run): %s"
            % (qid, title, exc)
        )
        return None
    candidates = d if isinstance(d, list) else []
    if not candidates:
        out(
            "%s (%s) :: manualimport returned no candidates (will retry next run)"
            % (qid, title)
        )
        return None

    videos = list_video_files(folder)
    if not videos:
        out("%s (%s) :: no video files found in folder" % (qid, title))
        return False
    largest = videos[0][0]
    cand = None
    for c in candidates:
        if os.path.normpath(c.get("path") or "") == os.path.normpath(largest):
            cand = c
            break
    if cand is None and len(candidates) == 1:
        cand = candidates[0]
    if cand is None:
        out(
            "%s (%s) :: no manual import candidate matches largest video file %s (will retry next run)"
            % (qid, title, largest)
        )
        return None

    cand_series = cand.get("series") or {}
    episodes = cand.get("episodes") or []
    rename_base = ""
    series_title = cand_series.get("title") or (series or {}).get("title") or ""
    if episodes:
        season = cand.get("seasonNumber")
        if season is None:
            season = episodes[0].get("seasonNumber")
        nums = sorted(
            int(e.get("episodeNumber") or 0) for e in episodes
            if e.get("episodeNumber") is not None
        )
        if nums and season is not None:
            if len(nums) > 1:
                rename_base = "%s - S%02dE%02d-E%02d" % (
                    series_title, int(season), nums[0], nums[-1],
                )
            else:
                rename_base = "%s - S%02dE%02d" % (series_title, int(season), nums[0])
    if not rename_base:
        rename_base = series_title

    target, msgs = cleanup_folder(
        videos, rename_base, opts["dry_run"], opts["max_fn_len"], opts["small_pct"]
    )
    for m in msgs:
        out("%s (%s) :: %s" % (qid, title, m))
    if not target:
        return False
    if not episodes:
        out("%s (%s) :: no episodes resolved for %s - cannot import" % (qid, title, target))
        return False
    if opts["dry_run"]:
        out(
            "%s (%s) :: DRY-RUN :: would manual-import %s for series [%s] episodes=%s"
            % (qid, title, target, series_title,
               [e.get("id") for e in episodes])
        )
        return False
    cand["path"] = target
    return manual_import(arr, qid, download_id, cand, target)


def keep_both(arr, rec, opts):
    """Import a 'not an upgrade' release while keeping the existing files."""
    qid = rec.get("id")
    title = rec.get("title") or ""
    download_id = rec.get("downloadId") or ""
    series_id = rec.get("seriesId") or arr.history_series_id(download_id)
    series = arr.series(series_id) if series_id else None
    if not series or not series.get("path"):
        out("%s (%s) :: not-upgrade: cannot resolve series folder" % (qid, title))
        return False
    folder = rec.get("outputPath") or ""
    if not folder or not os.path.isdir(folder):
        folder = find_completed_folder(opts["completed_dir"], title) or ""
    if not folder or not os.path.isdir(folder):
        out(
            "%s (%s) :: not-upgrade: no completed folder found for '%s'"
            % (qid, title, title_without_nzb(title))
        )
        return False

    season = rec.get("seasonNumber")
    dest_dir = ""
    try:
        episodes = arr.call("episode", {"seriesId": series_id}) or []
    except RuntimeError:
        episodes = []
    fid = None
    for e in episodes:
        if season is not None and e.get("seasonNumber") != season:
            continue
        if e.get("hasFile") and e.get("episodeFileId"):
            fid = e.get("episodeFileId")
            break
    if fid:
        try:
            ef = arr.call("episodefile/%s" % fid)
            if isinstance(ef, dict) and ef.get("path"):
                dest_dir = os.path.dirname(ef["path"])
        except RuntimeError:
            pass
    if not dest_dir:
        if season is not None:
            dest_dir = os.path.join(series["path"], "Season %d" % int(season))
        else:
            dest_dir = series["path"]
    try:
        os.makedirs(dest_dir, exist_ok=True)
    except OSError as exc:
        out("%s (%s) :: not-upgrade: cannot create %s: %s" % (qid, title, dest_dir, exc))
        return False

    videos = main_videos(list_video_files(folder), opts["small_pct"])
    if not videos:
        out("%s (%s) :: not-upgrade: no video files found in folder" % (qid, title))
        return False
    copies = [(src, unique_path(dest_dir, os.path.basename(src))) for src, _ in videos]
    if opts["dry_run"]:
        for src, dest in copies:
            out(
                "%s (%s) :: DRY-RUN :: would copy %s -> %s (keeping existing files)"
                % (qid, title, src, dest)
            )
        return False
    copied = 0
    for src, dest in copies:
        try:
            shutil.copy2(src, dest)
            out("%s (%s) :: copied second copy to %s" % (qid, title, dest))
            copied += 1
        except OSError as exc:
            out("%s (%s) :: ERROR copying %s -> %s: %s" % (qid, title, src, dest, exc))
    if not copied:
        return False
    try:
        arr.call(
            "queue/%s" % qid,
            {
                "removeFromClient": "true",
                "blocklist": "false",
                "skipRedownload": "true",
                "changeCategory": "false",
            },
            method="DELETE",
        )
        out("%s (%s) :: removed from queue (not blocklisted)" % (qid, title))
    except RuntimeError as exc:
        out("%s (%s) :: ERROR removing item: %s" % (qid, title, exc))
    return True


def process(arr, rec, opts):
    qid = rec.get("id")
    title = rec.get("title") or ""
    out(
        "%s (%s) :: matched (status=%s, trackedDownloadStatus=%s, trackedDownloadState=%s)"
        % (
            qid,
            title,
            rec.get("status"),
            rec.get("trackedDownloadStatus"),
            rec.get("trackedDownloadState"),
        )
    )
    if opts["try_fix"] and is_not_upgrade(rec):
        out("%s (%s) :: 'not an upgrade of existing' - keeping both copies" % (qid, title))
        if keep_both(arr, rec, opts):
            out("%s (%s) :: FIXED :: second copy kept, item removed from queue" % (qid, title))
        else:
            out("%s (%s) :: not-upgrade handling did not complete - leaving in queue" % (qid, title))
        return
    fixed = False
    if opts["try_fix"]:
        fixed = attempt_fix(arr, rec, opts)
    if fixed is True:
        out("%s (%s) :: FIXED :: import succeeded" % (qid, title))
        return
    if fixed is None:
        out(
            "%s (%s) :: ManualImport pending - leaving item in queue for the next run"
            % (qid, title)
        )
        return
    if not opts["remove_and_block"]:
        out(
            "%s (%s) :: could not fix; removeAndBlocklist disabled, leaving in queue"
            % (qid, title)
        )
        return
    if opts["dry_run"]:
        out("%s (%s) :: DRY-RUN :: would remove from queue + blocklist" % (qid, title))
        return
    try:
        arr.call(
            "queue/%s" % qid,
            {
                "removeFromClient": "true",
                "blocklist": "true",
                "skipRedownload": "true",
                "changeCategory": "false",
            },
            method="DELETE",
        )
        out("%s (%s) :: REMOVED from queue and BLOCKLISTED" % (qid, title))
    except RuntimeError as exc:
        out("%s (%s) :: ERROR removing item: %s" % (qid, title, exc))


def main(argv):
    if len(argv) < 12:
        out(
            "usage: ImportBlockedCleaner.py <arrUrl> <apiKey> <apiVersion> "
            "<states> <statuses> <tryFix> <removeAndBlocklist> <dryRun> "
            "<completedDir> <maxFilenameLength> <smallVideoPercent>"
        )
        return 1
    (
        arr_url, api_key, api_ver, states_csv, statuses_csv, try_fix,
        remove_and_block, dry_run, completed_dir, max_fn_len, small_pct,
    ) = argv[1:12]
    opts = {
        "try_fix": str(try_fix).lower() == "true",
        "remove_and_block": str(remove_and_block).lower() == "true",
        "dry_run": str(dry_run).lower() == "true",
        "completed_dir": completed_dir,
        "max_fn_len": int(max_fn_len),
        "small_pct": int(small_pct),
    }
    states = {s.strip().lower() for s in states_csv.split(",") if s.strip()}
    statuses = {s.strip().lower() for s in statuses_csv.split(",") if s.strip()}
    arr = Arr(arr_url, api_key, api_ver)
    try:
        records = arr.queue_records()
    except RuntimeError as exc:
        out("ERROR :: cannot read queue: %s" % exc)
        return 1
    matched = [
        r for r in records
        if (r.get("trackedDownloadState") or "").lower() in states
        and (r.get("trackedDownloadStatus") or "").lower() in statuses
    ]
    if not matched:
        out(
            "%d items in queue, no items matching states [%s] with status [%s]"
            % (len(records), states_csv, statuses_csv)
        )
        return 0
    out(
        "%d items in queue, %d matching states [%s] with status [%s]"
        % (len(records), len(matched), states_csv, statuses_csv)
    )
    for rec in matched:
        try:
            process(arr, rec, opts)
        except Exception as exc:  # noqa: BLE001 - keep processing other items
            out("%s (%s) :: ERROR :: %s" % (rec.get("id"), rec.get("title"), exc))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
