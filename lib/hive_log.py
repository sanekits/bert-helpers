"""hive_log: the hive logging standard (sanekits/bert-architecture#51, design
plans/hive-logging-design.md), configured once per process.

    import logging, hive_log
    log = logging.getLogger("bert-drive")

    def main():
        hive_log.setup("bert-drive", verbose=args.verbose)   # once, first thing
        with hive_log.job(log, "pass", pass_id=pid) as j:     # start + end lines
            ...
            log.info("task launched", extra=hive_log.kv(task=t.id, pr=t.pr))
            j.set(launched=3)                                 # fields on the end line

Lines: `time level host component message key=value ...`, New York time,
one line per event, redacted, capped at 8 KiB, appended with one os.write()
to `<dir>/<component>-<YYYY-MM-DD>.log` (New York date). `dir`, `host` and
`user` come from ~/.local/etc/hive/log.conf, written by `hive-log setup`.

There are no fallbacks: a missing tz database, log.conf, log directory or a
bad HIVE_LOG_LEVEL stops setup() with a HiveLogError naming the fix.

Stdlib only.
"""

import contextlib
import datetime
import logging
import os
import re
import sys
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TZ_NAME = "America/New_York"
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
LINE_MAX = 8192                      # bytes, including the trailing \n (§5.1)
VERBOSE_DEFAULT_S = 2 * 3600
VERBOSE_MAX_S = 24 * 3600
STORE_DEFAULT = "/srv/hive-log"
STORE_KEEP_DAYS = 180
LOCAL_KEEP_DAYS = 14
SETUP_HINT = "hive-log setup --host <name> --user <name> --dir <path>"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DAYFILE_RE = re.compile(r"^(?P<component>[A-Za-z0-9._-]+)-(?P<date>\d{4}-\d{2}-\d{2})\.log$")


class HiveLogError(RuntimeError):
    """A configuration problem; the message names the fix."""


# ---------------------------------------------------------------- paths


def _home():
    home = os.environ.get("HOME")
    if not home:
        raise HiveLogError("HOME is not set")
    return home


def conf_path():
    return os.path.join(_home(), ".local", "etc", "hive", "log.conf")


def state_dir():
    return os.path.join(_home(), ".local", "state", "hive")


def verbose_path(component):
    return os.path.join(state_dir(), "verbose", component)


def ship_ok_path():
    """Written by `hive-log ship` (L2) after a successful ship: the ISO time
    the ship started. Local prune trusts nothing else (§5.3)."""
    return os.path.join(state_dir(), "ship-ok")


# ---------------------------------------------------------------- time


def tz():
    try:
        return ZoneInfo(TZ_NAME)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise HiveLogError(
            "tz database lacks %s (%s); run setup.sh bert-helpers" % (TZ_NAME, e)) from None


def now():
    return datetime.datetime.now(tz())


def stamp(ts):
    """Epoch seconds -> 2026-11-28T15:23:04.117-05:00 (New York)."""
    return datetime.datetime.fromtimestamp(ts, tz()).isoformat(timespec="milliseconds")


def ny_date(ts):
    return datetime.datetime.fromtimestamp(ts, tz()).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- conf


def read_conf():
    path = conf_path()
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        raise HiveLogError("%s is missing; run: %s" % (path, SETUP_HINT)) from None
    conf = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key not in ("host", "user", "dir"):
            raise HiveLogError("%s:%d: expected host=, user= or dir=, got %r" % (path, n, raw))
        if key in conf:
            raise HiveLogError("%s:%d: %s= given twice" % (path, n, key))
        conf[key] = value.strip()
    missing = [k for k in ("host", "user", "dir") if not conf.get(k)]
    if missing:
        raise HiveLogError("%s lacks %s; run: %s" % (path, ", ".join(missing), SETUP_HINT))
    for k in ("host", "user"):
        if not NAME_RE.match(conf[k]):
            raise HiveLogError("%s: %s=%r is not [a-z0-9-]" % (path, k, conf[k]))
    return conf


def check_dir(path):
    """setup() writes into an existing directory only. It never creates the
    store root, so an unmounted /srv/hive-log fails here (§5.2)."""
    if not os.path.isdir(path):
        raise HiveLogError("log dir %s does not exist (is the store mounted?); "
                           "check %s or run: %s" % (path, conf_path(), SETUP_HINT))
    if not os.access(path, os.W_OK):
        raise HiveLogError("log dir %s is not writable" % path)


def write_conf(host, user, dir_, force=False):
    for k, v in (("host", host), ("user", user)):
        if not NAME_RE.match(v):
            raise HiveLogError("--%s %r is not [a-z0-9-]" % (k, v))
    if not os.path.isabs(dir_):
        raise HiveLogError("--dir %r is not an absolute path" % dir_)
    check_dir(dir_)
    body = "host=%s\nuser=%s\ndir=%s\n" % (host, user, dir_)
    path = conf_path()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            old = f.read()
        if old == body:
            return path, False
        if not force:
            raise HiveLogError("%s exists with other values; re-run with --force to replace it:\n%s"
                               % (path, old.rstrip()))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    os.replace(tmp, path)
    return path, True


# ---------------------------------------------------------------- format

_BARE = re.compile(r"^[A-Za-z0-9._:/@#+-]+$")
_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def fmt_value(v):
    s = v if isinstance(v, str) else str(v)
    if _BARE.match(s):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "\\r") \
                  .replace("\n", "\\n") + '"'


def fmt_message(msg):
    # One line, and no key= token in the free text (§4).
    return msg.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n") \
              .replace("=", "\\=")


_SECRET_KEY = r"[A-Za-z0-9_.-]*(?:token|secret|password|passwd|authorization|cookie|api_?key|private)[A-Za-z0-9_.-]*"
_REDACT = [
    # PEM private key blocks (newlines are escaped by now; match either way)
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)",
                re.S), "-----BEGIN PRIVATE KEY-----***"),
    # Authorization: <scheme> <value>, as a header line or a dict repr
    (re.compile(r"""(?i)(authorization['"]?\s*[:=]\s*['"]?)([A-Za-z]+)\s+[^\s'",}]+"""),
     r"\1\2 ***"),
    (re.compile(r"""(?i)(authorization['"]?\s*[:=]\s*['"]?)(?![A-Za-z]+\s)[^\s'",}]+"""),
     r"\1***"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***"),
    # key=value with a secret-ish key; the value may be quoted, the = escaped
    (re.compile(r"(?i)\b(" + _SECRET_KEY + r")(\\?=)(\"(?:[^\"\\]|\\.)*\"|[^\s\"]+)"),
     r"\1\2***"),
    # known token shapes anywhere
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), "***"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "***"),
]


def redact(line):
    for pat, rep in _REDACT:
        line = pat.sub(rep, line)
    return line


def cap(line):
    """UTF-8 bytes of one line ending in \\n, at most LINE_MAX (§5.1)."""
    data = line.encode("utf-8", errors="backslashreplace")
    if len(data) + 1 <= LINE_MAX:
        return data + b"\n"
    tail = (" truncated=%d" % len(data)).encode("ascii")
    head = data[:LINE_MAX - 1 - len(tail)].decode("utf-8", errors="ignore").encode("utf-8")
    return head + tail + b"\n"


class Formatter(logging.Formatter):
    """render -> redact -> cap (§7: truncating first could cut a token in half)."""

    def __init__(self, host, component):
        super().__init__()
        self.host = host
        self.component = component

    def render(self, record):
        level = record.levelname if record.levelname in LEVELS else (
            "ERROR" if record.levelno >= logging.ERROR else
            "WARNING" if record.levelno >= logging.WARNING else
            "INFO" if record.levelno >= logging.INFO else "DEBUG")
        parts = [stamp(record.created), level, self.host, self.component,
                 fmt_message(record.getMessage())]
        if record.name not in ("root", self.component):
            parts.append("logger=" + fmt_value(record.name))
        for k, v in (getattr(record, "hive_kv", None) or {}).items():
            parts.append("%s=%s" % (k, fmt_value(v)))
        if record.exc_info:
            parts.append("exc=" + fmt_value(self.formatException(record.exc_info)))
        return " ".join(parts)

    def format(self, record):
        return cap(redact(self.render(record))).decode("utf-8")

    def format_bytes(self, record):
        return cap(redact(self.render(record)))


# ---------------------------------------------------------------- handler


class DayFileHandler(logging.Handler):
    """Append-only `<component>-<NY date>.log`, reopened when the date
    changes. Never renamed (no TimedRotatingFileHandler: renaming the live
    file isn't safe with several processes, §5.1). One os.write per line."""

    def __init__(self, directory, component):
        super().__init__()
        self.directory = directory
        self.component = component
        self._date = None
        self._fd = None

    def path_for(self, date):
        return os.path.join(self.directory, "%s-%s.log" % (self.component, date))

    def _open(self, date):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
        self._fd = os.open(self.path_for(date), flags, 0o600)
        self._date = date

    def emit(self, record):
        try:
            data = self.formatter.format_bytes(record)
            date = ny_date(record.created)
            with self.lock:
                if date != self._date:
                    self._open(date)
                n = os.write(self._fd, data)
            if n != len(data):
                raise OSError("short write to %s: %d of %d bytes"
                              % (self.path_for(date), n, len(data)))
        except Exception:
            self.handleError(record)

    def close(self):
        with self.lock:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
        super().close()


class _StderrHandler(logging.StreamHandler):
    def __init__(self):
        super().__init__(sys.stderr)

    def format(self, record):
        return self.formatter.format(record).rstrip("\n")


# ---------------------------------------------------------------- verbose


def parse_duration(text):
    m = re.fullmatch(r"(\d+)([smhd])", text or "")
    if not m:
        raise HiveLogError("duration %r: expected <n>s|m|h|d, e.g. 2h" % text)
    s = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    if s <= 0 or s > VERBOSE_MAX_S:
        raise HiveLogError("duration %r: must be more than 0 and at most 24h" % text)
    return s


def set_verbose(component, seconds=VERBOSE_DEFAULT_S):
    if not NAME_RE.match(component):
        raise HiveLogError("component %r is not [a-z0-9-]" % component)
    path = verbose_path(component)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    until = now() + datetime.timedelta(seconds=seconds)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(until.isoformat(timespec="seconds") + "\n")
    return until


def clear_verbose(component):
    try:
        os.unlink(verbose_path(component))
        return True
    except FileNotFoundError:
        return False


def _verbose_file(component):
    """(until, expired_note): until is a datetime if the file turns verbose on."""
    path = verbose_path(component)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().strip()
    except FileNotFoundError:
        return None, None
    try:
        until = datetime.datetime.fromisoformat(text)
        if until.tzinfo is None:
            raise ValueError("no offset")
    except ValueError:
        raise HiveLogError("%s holds %r, not an ISO time with offset; "
                           "remove it or run: hive-log verbose %s" % (path, text, component)) from None
    if until <= now():
        os.unlink(path)
        return None, "verbose expired at %s; file removed" % until.isoformat(timespec="seconds")
    return until, None


def resolve_level(component, verbose=False):
    """(level, why_verbose, until, note) per §2.1."""
    env = os.environ.get("HIVE_LOG_LEVEL")
    if env is not None and env not in LEVELS:
        raise HiveLogError("HIVE_LOG_LEVEL=%r: must be one of %s" % (env, ", ".join(LEVELS)))
    until, note = _verbose_file(component)
    if verbose:
        return "DEBUG", "--verbose", None, note
    if env is not None:
        return env, ("HIVE_LOG_LEVEL" if env == "DEBUG" else None), None, note
    if until is not None:
        return "DEBUG", "hive-log verbose", until, note
    return "INFO", None, None, note


# ---------------------------------------------------------------- setup

_state = {"component": None, "handlers": []}


def setup(component, verbose=False):
    """Configure the root logger for this process. Call once, first thing."""
    if _state["component"] is not None:
        raise HiveLogError("hive_log.setup() called twice (first for %s)" % _state["component"])
    if not NAME_RE.match(component):
        raise HiveLogError("component %r is not [a-z0-9-]" % component)
    tz()
    conf = read_conf()
    check_dir(conf["dir"])
    level, why, until, note = resolve_level(component, verbose)
    root = logging.getLogger()
    if root.handlers:
        raise HiveLogError("logging is already configured in this process "
                           "(root has %d handler(s)); hive_log.setup() must come first"
                           % len(root.handlers))
    fmt = Formatter(conf["host"], component)
    fileh = DayFileHandler(conf["dir"], component)
    fileh.setFormatter(fmt)
    errh = _StderrHandler()
    errh.setFormatter(fmt)
    errh.setLevel(logging.WARNING)
    root.addHandler(fileh)
    root.addHandler(errh)
    root.setLevel(getattr(logging, level))
    _state.update(component=component, handlers=[fileh, errh])
    log = logging.getLogger(component)
    if note:
        log.info(note)
    if why:
        when = until.isoformat(timespec="seconds") if until else "the end of this run"
        log.warning("verbose logging ON for %s until %s (%s): DEBUG goes to %s; "
                    "this is a lot of text"
                    % (component, when, why, fileh.path_for(ny_date(time.time()))))
    return log


def configured():
    """True once setup() has run in this process (a tool's die() logs only then)."""
    return _state["component"] is not None


def _reset():
    """Tests only: undo setup()."""
    root = logging.getLogger()
    for h in _state["handlers"]:
        root.removeHandler(h)
        h.close()
    root.setLevel(logging.WARNING)
    _state.update(component=None, handlers=[])


def kv(**fields):
    """`extra=` mapping: the formatter renders it as key=value."""
    for k in fields:
        if not _KEY.match(k):
            raise ValueError("log key %r is not [A-Za-z_][A-Za-z0-9_.-]*" % k)
    return {"hive_kv": fields}


class Job:
    def __init__(self):
        self.fields = {}
        self.outcome = None

    def set(self, outcome=None, **fields):
        """Fields for the end line; outcome='aborted' or 'error' makes it ERROR."""
        if outcome is not None:
            if outcome not in ("ok", "error", "aborted"):
                raise ValueError("outcome %r: ok, error or aborted" % outcome)
            self.outcome = outcome
        self.fields.update(fields)


@contextlib.contextmanager
def job(logger, name, **fields):
    """`<name> start`, then `<name> end outcome=ok|error|aborted ms=...` from a
    finally. An uncaught exception is logged at ERROR (with exc=) and re-raised."""
    kv(**fields)
    j = Job()
    logger.info("%s start" % name, extra=kv(**fields))
    t0 = time.monotonic()
    exc_info = None
    try:
        yield j
    except SystemExit as e:
        if e.code not in (None, 0):
            j.outcome = j.outcome or "error"
            j.fields.setdefault("reason", "exit %s" % e.code)
        raise
    except BaseException:
        exc_info = sys.exc_info()
        j.outcome = j.outcome if j.outcome in ("error", "aborted") else (
            "error" if isinstance(exc_info[1], Exception) else "aborted")
        j.fields.setdefault("reason", "%s: %s" % (exc_info[0].__name__, exc_info[1]))
        raise
    finally:
        outcome = j.outcome or "ok"
        end = dict(fields, outcome=outcome, ms=int((time.monotonic() - t0) * 1000))
        end.update(j.fields)
        lvl = logging.INFO if outcome == "ok" else logging.ERROR
        logger.log(lvl, "%s end" % name, extra=kv(**end), exc_info=exc_info)


# ---------------------------------------------------------------- readers

_LINE_RE = re.compile(r"^(?P<time>\S+) (?P<level>DEBUG|INFO|WARNING|ERROR) (?P<host>\S+) "
                      r"(?P<component>\S+) ")


def parse_line(line):
    m = _LINE_RE.match(line)
    if not m:
        return None
    try:
        t = datetime.datetime.fromisoformat(m.group("time"))
    except ValueError:
        return None
    if t.tzinfo is None:
        return None
    return dict(m.groupdict(), dt=t)


def parse_since(text):
    m = re.fullmatch(r"(\d+)([mhd])", text)
    if m:
        s = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
        return now() - datetime.timedelta(seconds=s)
    try:
        t = datetime.datetime.fromisoformat(text)
    except ValueError:
        raise HiveLogError("--since %r: expected an ISO time or <n>m|h|d" % text) from None
    return t if t.tzinfo else t.replace(tzinfo=tz())


def has_kv(line, key, value):
    return re.search(r"(?:^| )%s=%s(?: |$)" % (re.escape(key), re.escape(fmt_value(value))),
                     line) is not None


def scan(store, since=None, level="INFO", host=None, component=None, match=None,
         bad=None):
    """Matching lines from every day file under `store`, in time order.
    A last line without \\n (a ship in progress, §6.3) is skipped. Lines
    that don't parse are counted in bad[path] and skipped."""
    if not os.path.isdir(store):
        raise HiveLogError("store %s does not exist (is it mounted?)" % store)
    floor = LEVELS.index(level)
    since_date = since.astimezone(tz()).date() if since else None
    out = []
    for dirpath, dirnames, filenames in os.walk(store):
        dirnames.sort()
        for fn in sorted(filenames):
            m = DAYFILE_RE.match(fn)
            if not m:
                continue
            if component and m.group("component") != component:
                continue
            if since_date and datetime.date.fromisoformat(m.group("date")) < \
                    since_date - datetime.timedelta(days=1):
                continue
            path = os.path.join(dirpath, fn)
            with open(path, "rb") as f:
                data = f.read()
            lines = data.split(b"\n")
            lines.pop()          # after the last \n: empty, or a partial tail
            for raw in lines:
                line = raw.decode("utf-8", errors="backslashreplace")
                p = parse_line(line)
                if p is None:
                    if bad is not None:
                        bad[path] = bad.get(path, 0) + 1
                    continue
                if LEVELS.index(p["level"]) < floor:
                    continue
                if host and p["host"] != host:
                    continue
                if component and p["component"] != component:
                    continue
                if since and p["dt"] < since:
                    continue
                if match and not all(has_kv(line, k, v) for k, v in match):
                    continue
                out.append((p["dt"], line))
    out.sort(key=lambda x: x[0])
    return [line for _, line in out]


def prunable(directory, keep_days, before_date=None, today=None):
    """Day files under `directory` older than keep_days (by NY date), and,
    if before_date is given, dated before it."""
    today = today or now().date()
    cutoff = today - datetime.timedelta(days=keep_days)
    out = []
    for dirpath, dirnames, filenames in os.walk(directory):
        for fn in filenames:
            m = DAYFILE_RE.match(fn)
            if not m:
                continue
            d = datetime.date.fromisoformat(m.group("date"))
            if d >= cutoff:
                continue
            if before_date is not None and d >= before_date:
                continue
            out.append(os.path.join(dirpath, fn))
    return sorted(out)


def last_ship_date():
    """NY date of the start of the last successful ship, or None."""
    try:
        with open(ship_ok_path(), encoding="utf-8") as f:
            text = f.read().strip()
    except FileNotFoundError:
        return None
    try:
        t = datetime.datetime.fromisoformat(text)
        if t.tzinfo is None:
            raise ValueError("no offset")
    except ValueError:
        raise HiveLogError("%s holds %r, not an ISO time with offset" % (ship_ok_path(), text)) from None
    return t.astimezone(tz()).date()
