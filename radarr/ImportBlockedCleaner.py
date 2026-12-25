#!/usr/bin/env python3
"""ImportBlockedCleaner helper.

Called by the ImportBlockedCleaner bash custom service with:

  argv[1]  arrUrl                       e.g. http://127.0.0.1:7878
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
video file for the movie from the queue record or the grab history) and only
when that does not make the item leave the queue it removes the item from the
download client and blocklists it.

Items reported as "not an upgrade of existing" are instead imported by copying
the new video file next to the existing one (both copies kept), then removed
from the download client without blocklisting.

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


def list_video_files(folder):
    videos = []
    for root, _dirs, files in os.walk(folder):
        for fn in files:
            if os.path.splitext(fn)[1].lower() in VIDEO_EXTS:
                p = os.path.join(root, fn)
                try:
                    videos.append((p, os.path.getsize(p)))
                except OSError:
                    videos.append((p, 0))
    videos.sort(key=lambda x: x[1], reverse=True)
    return videos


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
        while page <= 60:
            d = self.call(
                "queue",
                {
                    "page": page,
                    "pageSize": 250,
                    "sortKey": "id",
                    "sortDirection": "ascending",
                    "includeUnknownMovieItems": "true",
                },
            )
            recs = (d or {}).get("records") or []
            total = (d or {}).get("totalRecords") or 0
            records.extend(recs)
            if not recs or len(records) >= total:
                break
            page += 1
        return records

    def history_movie_id(self, download_id):
        if not download_id:
            return None
        try:
            d = self.call("history", {"downloadId": download_id, "pageSize": 20})
        except RuntimeError:
            return None
        recs = (d or {}).get("records") or []
        grabs = [
            h for h in recs
            if (h.get("eventType") or "").lower() == "grabbed" and h.get("movieId")
        ]
        if not grabs:
            return None
        grabs.sort(key=lambda h: h.get("date") or "")
        return grabs[-1].get("movieId")

    def movie(self, movie_id):
        if not movie_id:
            return None
        try:
            return self.call("movie/%s" % movie_id)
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
    return good or "movie"


def cleanup_folder(folder, movie, dry_run, max_fn_len, small_pct):
    """Delete small extra videos (keep the largest) and shorten a too-long name."""
    msgs = []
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
    if not videos:
        msgs.append("no video files found in folder")
        return None, msgs
    videos.sort(key=lambda x: x[1], reverse=True)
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
    if (len(base) > max_fn_len or len(largest) > 240) and movie:
        ext = os.path.splitext(base)[1]
        title = sanitize_name(
            "%s (%s)" % (movie.get("title") or "movie", movie.get("year") or "")
        )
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


def manual_import(arr, qid, folder, download_id, movie_id, target_path):
    """Ask Radarr for manual-import candidates and import the target file."""
    try:
        d = arr.call(
            "manualimport",
            {"folder": folder, "downloadId": download_id, "movieId": movie_id},
        )
    except RuntimeError as exc:
        out("%s :: manualimport lookup failed: %s" % (qid, exc))
        return False
    items = d if isinstance(d, list) else []
    cand = None
    for c in items:
        if os.path.normpath(c.get("path") or "") == os.path.normpath(target_path):
            cand = c
            break
    if cand is None and len(items) == 1:
        cand = items[0]
    if cand is None:
        out("%s :: no manual import candidate for %s (%d candidates)"
            % (qid, target_path, len(items)))
        return False
    body = {
        "name": "ManualImport",
        "importMode": "move",
        "files": [
            {
                "path": cand.get("path"),
                "folderName": cand.get("folderName"),
                "quality": cand.get("quality"),
                "languages": cand.get("languages"),
                "releaseGroup": cand.get("releaseGroup"),
                "indexerFlags": cand.get("indexerFlags") or 0,
                "downloadId": cand.get("downloadId") or download_id,
                "movieId": (cand.get("movie") or {}).get("id") or movie_id,
            }
        ],
    }
    try:
        resp = arr.call("command", method="POST", body=body)
    except RuntimeError as exc:
        out("%s :: ManualImport command failed: %s" % (qid, exc))
        return False
    cmd_id = resp.get("id") if isinstance(resp, dict) else None
    movie = cand.get("movie") or {}
    out(
        "%s :: posted ManualImport command id=%s for movie [%s][%s] file=%s"
        % (qid, cmd_id, movie.get("title"), movie.get("year"), cand.get("path"))
    )
    deadline = time.time() + 120
    while time.time() < deadline:
        time.sleep(5)
        try:
            still = any(r.get("id") == qid for r in arr.queue_records())
        except RuntimeError:
            still = True
        if not still:
            return True
    if cmd_id:
        try:
            cmd = arr.call("command/%s" % cmd_id)
            if isinstance(cmd, dict):
                out(
                    "%s :: command id=%s status=%s result=%s"
                    % (qid, cmd_id, cmd.get("status"), str(cmd.get("result"))[:200])
                )
        except RuntimeError:
            pass
    out("%s :: item still in queue 120s after ManualImport" % qid)
    return False


def attempt_fix(arr, rec, opts):
    qid = rec.get("id")
    title = rec.get("title") or ""
    download_id = rec.get("downloadId") or ""
    movie_id = rec.get("movieId")
    source = "queue record"
    if not movie_id:
        movie_id = arr.history_movie_id(download_id)
        source = "grab history"
    movie = arr.movie(movie_id) if movie_id else None
    if movie_id:
        out(
            "%s (%s) :: target movie from %s: movieId=%s [%s][%s]"
            % (qid, title, source, movie_id,
               (movie or {}).get("title"), (movie or {}).get("year"))
        )
    else:
        out("%s (%s) :: no movie id in queue record or grab history" % (qid, title))
    folder = find_completed_folder(opts["completed_dir"], title)
    if not folder:
        out(
            "%s (%s) :: no completed folder found for '%s' - cannot fix locally"
            % (qid, title, title_without_nzb(title))
        )
        return False
    out("%s (%s) :: completed folder: %s" % (qid, title, folder))
    target, msgs = cleanup_folder(
        folder, movie, opts["dry_run"], opts["max_fn_len"], opts["small_pct"]
    )
    for m in msgs:
        out("%s (%s) :: %s" % (qid, title, m))
    if not target:
        return False
    if not movie_id:
        return False
    if opts["dry_run"]:
        out(
            "%s (%s) :: DRY-RUN :: would manual-import %s for movieId %s"
            % (qid, title, target, movie_id)
        )
        return False
    return manual_import(arr, qid, folder, download_id, movie_id, target)


def keep_both(arr, rec, opts):
    """Import a 'not an upgrade' release while keeping the existing file."""
    qid = rec.get("id")
    title = rec.get("title") or ""
    download_id = rec.get("downloadId") or ""
    movie_id = rec.get("movieId") or arr.history_movie_id(download_id)
    movie = arr.movie(movie_id) if movie_id else None
    dest_dir = (movie or {}).get("path")
    if not dest_dir or not os.path.isdir(dest_dir):
        out("%s (%s) :: not-upgrade: cannot resolve movie folder" % (qid, title))
        return False
    folder = find_completed_folder(opts["completed_dir"], title)
    if not folder:
        out(
            "%s (%s) :: not-upgrade: no completed folder found for '%s'"
            % (qid, title, title_without_nzb(title))
        )
        return False
    videos = list_video_files(folder)
    if not videos:
        out("%s (%s) :: not-upgrade: no video files found in folder" % (qid, title))
        return False
    src = videos[0][0]
    dest = unique_path(dest_dir, os.path.basename(src))
    if opts["dry_run"]:
        out(
            "%s (%s) :: DRY-RUN :: would copy %s -> %s (keeping existing file)"
            % (qid, title, src, dest)
        )
        return False
    try:
        shutil.copy2(src, dest)
    except OSError as exc:
        out("%s (%s) :: ERROR copying %s -> %s: %s" % (qid, title, src, dest, exc))
        return False
    out("%s (%s) :: copied second copy to %s (existing file kept)" % (qid, title, dest))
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
        return False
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
    if fixed:
        out("%s (%s) :: FIXED :: import succeeded, item left the queue" % (qid, title))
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
