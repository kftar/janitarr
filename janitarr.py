#!/usr/bin/env python3
"""janitarr cross-platform runner.

Reads the arr config.xml and import-blocked-cleaner.conf from the config
dir, waits for the app to be ready, then runs the arr-specific
ImportBlockedCleaner.py helper (in <config>/scripts/ImportBlockedCleaner.py).

Usage:
  janitarr.py --config-dir /config --service    # loop forever (Docker service)
  janitarr.py --config-dir /config --once       # run one cycle (systemd timer / Task Scheduler)

Only the Python standard library is used.
"""

import argparse
import contextlib
import importlib.util
import os
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

SCRIPT_NAME = "ImportBlockedCleaner"
SCRIPT_VERSION = "3.0"
LOG_KEEP = 5

DEFAULTS = {
    "enableImportBlockedCleaner": "true",
    "importBlockedCleanerScriptInterval": "15m",
    "importBlockedCleanerStates": "importPending,importBlocked,downloading",
    "importBlockedCleanerStatuses": "warning,error",
    "importBlockedCleanerTryFix": "true",
    "importBlockedCleanerRemoveAndBlocklist": "true",
    "importBlockedCleanerDryRun": "false",
    "importBlockedCleanerKeepBoth": "true",
    "importBlockedCleanerMaxFilenameLength": "90",
    "importBlockedCleanerSmallVideoPercent": "50",
}


class Logger:
    def __init__(self, config_dir):
        self._stdout = sys.stdout
        self.log_dir = os.path.join(config_dir, "logs")
        self.log_file = os.path.join(self.log_dir, "ImportBlockedCleaner.log")
        self.stamp_file = os.path.join(self.log_dir, ".ImportBlockedCleaner.log.date")
        self._owner = None
        try:
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                st = os.stat(config_dir)
                self._owner = (st.st_uid, st.st_gid)
        except OSError:
            self._owner = None
        self.rotate()

    def _fix_owner(self, path):
        if not self._owner:
            return
        try:
            os.chown(path, self._owner[0], self._owner[1])
        except OSError:
            pass

    def _chown_all(self):
        if not self._owner:
            return
        self._fix_owner(self.log_dir)
        self._fix_owner(self.stamp_file)
        self._fix_owner(self.log_file)
        for i in range(1, LOG_KEEP + 1):
            self._fix_owner("%s.%d" % (self.log_file, i))

    def rotate(self):
        try:
            os.makedirs(self.log_dir, exist_ok=True)
        except OSError:
            return
        today = time.strftime("%Y-%m-%d")
        last = ""
        try:
            with open(self.stamp_file, "r", encoding="utf-8") as f:
                last = f.read().strip()
        except OSError:
            pass
        if last == today:
            self._chown_all()
            return
        try:
            if os.path.isfile(self.log_file):
                oldest = "%s.%d" % (self.log_file, LOG_KEEP)
                if os.path.exists(oldest):
                    os.remove(oldest)
                for i in range(LOG_KEEP - 1, 0, -1):
                    src = "%s.%d" % (self.log_file, i)
                    if os.path.exists(src):
                        os.replace(src, "%s.%d" % (self.log_file, i + 1))
                os.replace(self.log_file, self.log_file + ".1")
            with open(self.stamp_file, "w", encoding="utf-8") as f:
                f.write(today + "\n")
        except OSError:
            pass
        self._chown_all()

    def log(self, msg):
        line = "%s :: %s :: %s :: %s" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), SCRIPT_NAME, SCRIPT_VERSION, msg,
        )
        try:
            self._stdout.write(line + "\n")
            self._stdout.flush()
        except Exception:
            pass
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            self._fix_owner(self.log_dir)
            self._fix_owner(self.log_file)
        except OSError:
            pass


def load_conf(config_dir):
    conf = dict(DEFAULTS)
    path = os.path.join(config_dir, "import-blocked-cleaner.conf")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if value and value[0] in "\"'":
                    quote = value[0]
                    end = value.find(quote, 1)
                    value = value[1:end] if end != -1 else value[1:]
                else:
                    value = value.split("#", 1)[0].strip()
                conf[key] = value
    except OSError:
        pass
    return conf


def read_arr_config(config_dir):
    values = {"ApiKey": "", "Port": "", "UrlBase": "", "InstanceName": ""}
    path = os.path.join(config_dir, "config.xml")
    try:
        root = ET.parse(path).getroot()
        for child in root:
            if child.tag in values:
                values[child.tag] = (child.text or "").strip()
    except Exception:
        pass
    return values


def detect_app(config_dir, arr_conf):
    if os.path.isfile(os.path.join(config_dir, "sonarr.db")):
        return "sonarr"
    if os.path.isfile(os.path.join(config_dir, "radarr.db")):
        return "radarr"
    inst = (arr_conf.get("InstanceName") or "").lower()
    if "sonarr" in inst:
        return "sonarr"
    if "radarr" in inst:
        return "radarr"
    return ""


def build_url(arr_conf, app):
    port = arr_conf.get("Port") or ("8989" if app == "sonarr" else "7878")
    base = (arr_conf.get("UrlBase") or "").strip("/")
    if base:
        return "http://127.0.0.1:%s/%s" % (port, base)
    return "http://127.0.0.1:%s" % port


def parse_interval(value):
    text = (value or "").strip().lower()
    if not text:
        return 900
    if text.isdigit():
        return max(1, int(text))
    unit = text[-1]
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}.get(unit)
    if mult is None:
        return 900
    try:
        return max(1, int(text[:-1]) * mult)
    except ValueError:
        return 900


def wait_for_arr(url, key, log, timeout=None):
    waited = 0
    while True:
        ready = False
        try:
            query = urllib.parse.urlencode({"apikey": key})
            req = urllib.request.Request("%s/api/v3/system/status?%s" % (url, query))
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = resp.read().decode("utf-8", "replace")
                if "instanceName" in data or "appName" in data:
                    ready = True
        except Exception:
            ready = False
        if ready:
            return True
        if waited % 60 == 0:
            log.log("App not ready at %s - waiting..." % url)
        if timeout is not None and waited >= timeout:
            log.log("ERROR :: app not ready at %s after %ss" % (url, timeout))
            return False
        time.sleep(5)
        waited += 5


def load_helper(config_dir, log):
    path = os.path.join(config_dir, "scripts", "ImportBlockedCleaner.py")
    if not os.path.isfile(path):
        log.log("ERROR :: helper script %s is missing" % path)
        return None
    try:
        spec = importlib.util.spec_from_file_location("janitarr_helper", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as exc:  # noqa: BLE001
        log.log("ERROR :: cannot load helper %s: %s" % (path, exc))
        return None


class _LineLogger:
    def __init__(self, log):
        self._log = log
        self._buf = ""

    def write(self, text):
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._log.log(line.rstrip("\r"))

    def flush(self):
        if self._buf.strip():
            self._log.log(self._buf.rstrip("\r\n"))
            self._buf = ""


def run_once(config_dir, app, log, wait_timeout=None):
    log.rotate()
    conf = load_conf(config_dir)
    if conf.get("enableImportBlockedCleaner") != "true":
        log.log('Disabled (enableImportBlockedCleaner is not "true")')
        return

    arr_conf = read_arr_config(config_dir)
    key = arr_conf.get("ApiKey", "")
    if not key:
        log.log("ERROR :: could not read ApiKey from %s"
                % os.path.join(config_dir, "config.xml"))
        return

    url = build_url(arr_conf, app)
    if not wait_for_arr(url, key, log, timeout=wait_timeout):
        return

    helper = load_helper(config_dir, log)
    if helper is None:
        return

    log.log("Starting...")
    argv = [
        "ImportBlockedCleaner", url, key, "v3",
        conf.get("importBlockedCleanerStates", ""),
        conf.get("importBlockedCleanerStatuses", ""),
        conf.get("importBlockedCleanerTryFix", "true"),
        conf.get("importBlockedCleanerRemoveAndBlocklist", "true"),
        conf.get("importBlockedCleanerDryRun", "false"),
        conf.get("importBlockedCleanerKeepBoth", "true"),
        conf.get("importBlockedCleanerMaxFilenameLength", "90"),
        conf.get("importBlockedCleanerSmallVideoPercent", "50"),
    ]
    line_logger = _LineLogger(log)
    try:
        with contextlib.redirect_stdout(line_logger):
            helper.main(argv)
    except Exception as exc:  # noqa: BLE001
        log.log("ERROR :: %s" % exc)
    finally:
        line_logger.flush()


def service_loop(config_dir, app, log):
    while True:
        try:
            run_once(config_dir, app, log, wait_timeout=None)
        except Exception as exc:  # noqa: BLE001
            log.log("ERROR :: %s" % exc)
        conf = load_conf(config_dir)
        interval_text = conf.get("importBlockedCleanerScriptInterval", "15m")
        log.log("Sleeping %s..." % interval_text)
        time.sleep(parse_interval(interval_text))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="janitarr.py")
    parser.add_argument("--config-dir", default=os.environ.get("JANITARR_CONFIG_DIR", "/config"))
    parser.add_argument("--app", choices=["radarr", "sonarr"], default=None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--service", action="store_true")
    parser.add_argument("--wait-timeout", type=int, default=None)
    args = parser.parse_args(argv)

    config_dir = os.path.abspath(os.path.expanduser(args.config_dir))
    if not os.path.isdir(config_dir):
        print("janitarr: config dir not found: %s" % config_dir, file=sys.stderr)
        return 1

    log = Logger(config_dir)
    arr_conf = read_arr_config(config_dir)
    app = args.app or detect_app(config_dir, arr_conf)
    if not app:
        log.log("ERROR :: cannot detect Radarr/Sonarr in %s" % config_dir)
        return 1
    log.log("detected app: %s" % app)

    if args.service:
        service_loop(config_dir, app, log)
        return 0

    timeout = args.wait_timeout if args.wait_timeout is not None else 120
    run_once(config_dir, app, log, wait_timeout=timeout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
