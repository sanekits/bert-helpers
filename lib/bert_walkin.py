"""bert_walkin — shared walk-in logic for the bert-helpers kit.

One module, so the hook, the send tool, bert-ws, bert-note and the
registration step can never disagree about paths, identity or the
outbox line format. Design: sanekits/bert-architecture
plans/stage3-walkin-revision.md (#11 rev 3), sections cited inline.

Stdlib only. Every failure is a `Fail` with a one-line reason: callers
turn it into their loud exit. Nothing here falls back to a guessed
value.
"""

import hashlib
import json
import os
import re
import secrets
import socket
import sys
import subprocess
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

try:
    import fcntl
except ImportError:  # native Windows (Git Bash python)
    fcntl = None
    import msvcrt

HOME = os.path.expanduser("~")
KIT_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
KIT_BIN = os.path.join(KIT_ROOT, "bin")
PROFILE_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def kit_dirs(env=None):
    """(etc, share) for this process's kit profile.

    BERT_HELPERS_PROFILE names a second node that lives in the same login
    (Codex in the hive distro is agent.stablebeast.codex, while the
    distro's own walk-ins are agent.stablebeast.hive). Unset: the login's
    node, ~/.local/{etc,share}/bert-helpers, as always. Set: its own
    ~/.local/{etc,share}/bert-helpers.<profile>, so the second node has its
    own node.json, keys, outbox, sessions, answers and daemon. A bad name
    is a broken install, so this exits loudly instead of guessing."""
    env = os.environ if env is None else env
    prof = env.get("BERT_HELPERS_PROFILE", "")
    base = "bert-helpers"
    if prof:
        if not PROFILE_RE.match(prof):
            sys.stderr.write("bert-helpers: BERT_HELPERS_PROFILE=%r is not a "
                             "profile name ([a-z][a-z0-9-]*)\n" % prof)
            sys.exit(1)
        base = "bert-helpers." + prof
    return (os.path.join(HOME, ".local", "etc", base),
            os.path.join(HOME, ".local", "share", base))


KIT_ETC, KIT_SHARE = kit_dirs()
PROFILE = os.environ.get("BERT_HELPERS_PROFILE", "")

# The pipe's IDENT_RE (bert-pipe worker.js).
IDENT_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?){0,7}$")
WS_ID_RE = re.compile(r"^[a-z]+-[a-z]+-[a-z]+$")
WS_IDENT_RE = re.compile(r"^agent\.ws\.[a-z]+-[a-z]+-[a-z]+(\.[a-z]+-[a-z]+-[a-z]+)?$")
SESSION_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")          # sec. 3.1
THREAD_RE = re.compile(r"^t-\d{8}-[a-z0-9-]+$")           # bert-thread ID_RE
NODE_RE = re.compile(r"^[tk]-\d{8}-[a-z0-9]+(?:-[a-z0-9]+)*$")  # thread or task id
REF_RE = re.compile(r"^(https://github\.com/\S{1,280}|[\w.-]{1,100}/[\w.-]{1,100}@[0-9a-f]{7,40})$")
REFS_MAX = 10
NAME_MAX = 64
KINDS = ("status", "alert", "result", "question")
WANTS = ("answer",)    # a question's `want` (bert-ask; bert-pipe docs/mailbox-v1.md Answers)
TRANSPORTS = ("resident", "scheduled", "courier")
# node.json `host`: the AI tool whose sessions walk in on this node, and
# the variable its shell tool sets to the session id the SessionStart
# hook was given (Codex: CODEX_THREAD_ID == the hook's session_id,
# checked against codex-cli 0.171 on Stablebeast, bert-helpers#26).
HOSTS = {"claude-code": "CLAUDE_CODE_SESSION_ID", "codex": "CODEX_THREAD_ID"}
HOST_NAMES = {"claude-code": "Claude Code", "codex": "Codex"}
# Borrow mode (Coder row, bert-architecture#34; Les #36: ephemeral spaces
# enrol zero times). node.json `borrow` names a directory holding the
# parent login's kit dirs, mounted by the space's template:
#   <borrow>/etc    the parent's ~/.local/etc/bert-helpers (read-only)
#   <borrow>/share  the parent's ~/.local/share/bert-helpers (read-write)
# The space posts as the parent's identity through the parent's channel:
# it queues into the parent's outbox, which the parent's courier drains
# with its own post key, and it reads the parent's mailbox into the
# parent's answers store, shared by everyone who reads that mailbox.
# node.json `space` labels the space in every envelope (ws.space).
SPACE_KINDS = ("coder",)
SPACE_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$")
COURIER_STALE = 180    # seconds: older last_ok means "not delivering" (sec. 3.3 step 4)
LOCK_TIMEOUT = 1.0     # sec. 1.2: names-file writes take flock with a 1s timeout
NAMES_FILE = "bert-names.json"


class Fail(Exception):
    """A loud failure. str(e) is the one-line reason.

    `short`, when given, is the form for a screen that truncates (the
    SessionStart hook's stderr line, bert-helpers#18): a few words and a
    command the reader can type as is. The full reason still goes to
    hook.log."""

    def __init__(self, msg, short=None):
        super().__init__(msg)
        self.short = short


# ------------------------------------------------------------- helpers

def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(ts):
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def write_json_atomic(path, obj, mode=None):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
        f.write("\n")
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)


def _lock(f, blocking_timeout):
    """Exclusive lock on open file f, or Fail after the timeout."""
    deadline = time.time() + blocking_timeout
    while True:
        try:
            if fcntl is not None:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if time.time() >= deadline:
                raise Fail("lock %s busy for %.0fs" % (f.name, blocking_timeout))
            time.sleep(0.05)


def lock_is_held(path):
    """True if another process holds the daemon-style lock at path."""
    if not os.path.exists(path):
        return False
    try:
        f = open(path, "a")
    except OSError:
        return False
    try:
        if fcntl is not None:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
        else:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        return False
    except OSError:
        return True
    finally:
        f.close()


def tool_path(name):
    """Absolute path of a kit tool (sec. 5: rendered as full paths)."""
    return os.path.join(KIT_BIN, name)


def ensure_daemon(cfg):
    """transport=resident: start bert-daemon unless its lock is held.
    Called by bert-register-if-needed and by the SessionStart hook
    (bert-provision), so every session restarts a daemon that died with
    a reboot or a WSL shutdown. Other transports: nothing to do."""
    if transport(cfg) != "resident":
        return "daemon: not needed (transport %s)" % transport(cfg)
    if lock_is_held(os.path.join(KIT_SHARE, "daemon.lock")):
        return "daemon: running"
    os.makedirs(KIT_SHARE, exist_ok=True)
    # The interpreter running this (python3 by name, from the shim).
    # Its own session, so it outlives the hook and the claude session.
    subprocess.Popen([sys.executable, tool_path("bert-daemon")], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    return "daemon: started"


# ---------------------------------------------------------- node config

def load_node():
    """node.json as a dict. Missing or unparseable is a broken install."""
    path = os.path.join(KIT_ETC, "node.json")
    try:
        with open(path) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        raise Fail("%s missing (run bert-node-setup, from the bert-helpers kit)" % path)
    except ValueError as e:
        raise Fail("%s is not valid JSON: %s" % (path, e))
    if not isinstance(cfg, dict):
        raise Fail("%s is not a JSON object" % path)
    t = cfg.get("transport", "resident")
    if t not in TRANSPORTS:
        raise Fail("%s: transport %r is not one of %s"
                   % (path, t, "|".join(TRANSPORTS)))
    h = cfg.get("host", "claude-code")
    if h not in HOSTS:
        raise Fail("%s: host %r is not one of %s" % (path, h, "|".join(HOSTS)))
    if PROFILE:
        out = os.path.realpath(outbox_dir(cfg))
        if os.path.commonpath([out, os.path.realpath(KIT_SHARE)]) != os.path.realpath(KIT_SHARE):
            raise Fail("%s: outbox %s is outside this profile's %s, so another "
                       "node would deliver it; remove the outbox key"
                       % (path, cfg.get("outbox"), KIT_SHARE))
    if "borrow" in cfg or "space" in cfg:
        check_borrow(cfg, path)
    return cfg


def check_borrow(cfg, path):
    """Validate a borrow-mode node.json in place, or Fail.

    Declared, never inferred: the parent's dirs are used only because
    node.json says so, and anything missing names who has to fix it.
    The identity is the parent's own (its node.json), so the space and
    the parent can't drift apart."""
    b = cfg.get("borrow")
    if not (isinstance(b, str) and os.path.isabs(b)):
        raise Fail("%s: borrow must be an absolute directory (the parent "
                   "login's kit dirs, mounted by the template), got %r"
                   % (path, b))
    sp = cfg.get("space")
    if not (isinstance(sp, dict) and sp.get("kind") in SPACE_KINDS
            and isinstance(sp.get("name"), str) and SPACE_NAME_RE.match(sp["name"])):
        raise Fail("%s: borrow mode needs space {\"kind\": %s, \"name\": "
                   "<lowercase name>}, got %r"
                   % (path, "|".join(SPACE_KINDS), sp))
    if "outbox" in cfg:
        raise Fail("%s: borrow mode queues in the parent's outbox; remove "
                   "the outbox key" % path)
    if transport(cfg) != "courier":
        raise Fail("%s: borrow mode is transport courier (the parent's "
                   "courier delivers), got %r" % (path, transport(cfg)))
    etc, share = os.path.join(b, "etc"), os.path.join(b, "share")
    for d, what, mode in ((etc, "~/.local/etc/bert-helpers", "read-only"),
                          (share, "~/.local/share/bert-helpers", "read-write")):
        if not os.path.isdir(d):
            raise Fail("borrowed channel: %s is not a directory; the space's "
                       "template must mount the parent login's %s there (%s)"
                       % (d, what, mode), short="borrowed channel not mounted: %s" % d)
    pj = os.path.join(etc, "node.json")
    try:
        with open(pj) as f:
            parent = json.load(f)
    except FileNotFoundError:
        raise Fail("borrowed channel: %s missing; the parent login has never "
                   "run bert-node-setup" % pj,
                   short="parent login not set up: %s missing" % pj)
    except ValueError as e:
        raise Fail("borrowed channel: %s is not valid JSON: %s" % (pj, e))
    pid = parent.get("identity") if isinstance(parent, dict) else None
    if not (isinstance(pid, str) and IDENT_RE.match(pid) and pid.startswith("agent.")):
        raise Fail("borrowed channel: %s has no valid identity, got %r" % (pj, pid))
    if parent.get("transport", "resident") != "courier":
        raise Fail("borrowed channel: parent %s is transport %r; borrow mode "
                   "only rides a courier parent"
                   % (pid, parent.get("transport", "resident")))
    if cfg.get("identity") not in (None, pid):
        raise Fail("%s: identity %r is not the parent's %s; remove it "
                   "(borrow mode posts as the parent)"
                   % (path, cfg["identity"], pid))
    cfg["identity"] = pid


def borrowed(cfg):
    """True when this node rides its parent login's channel."""
    return "borrow" in cfg


def channel_share(cfg):
    """The share whose outbox, courier.json, answers and unexpected.jsonl
    belong to this node's channel: the parent's in borrow mode."""
    return os.path.join(cfg["borrow"], "share") if borrowed(cfg) else KIT_SHARE


def key_dir(cfg):
    """Where this node's channel keeps its keys."""
    return os.path.join(cfg["borrow"], "etc") if borrowed(cfg) else KIT_ETC


def transport(cfg):
    return cfg.get("transport", "resident")


def host(cfg):
    return cfg.get("host", "claude-code")


def session_from_env(cfg, env=None):
    """The calling session's id, from the variable node.json `host` names.
    None when it isn't set (the caller isn't inside such a session)."""
    env = os.environ if env is None else env
    return env.get(HOSTS[host(cfg)]) or None


def _sanitize(s):
    s = s.lower()
    s = re.sub(r"[^a-z0-9.-]", "-", s)
    s = re.sub(r"-{2,}", "-", s)
    s = re.sub(r"\.{2,}", ".", s)
    return s.strip("-.")


def node_identity(cfg, env=None):
    """The box's identity (sec. 1.3). BERT_NODE_IDENTITY (override),
    else node.json `identity`, else agent.<net-host>.<node>. No random
    parts: an identity nobody can recognize is a failure, not a value."""
    env = os.environ if env is None else env
    override = _sanitize(env.get("BERT_NODE_IDENTITY", ""))
    if borrowed(cfg) and override and override != cfg["identity"]:
        raise Fail("BERT_NODE_IDENTITY=%s, but this space borrows %s's "
                   "channel; unset it" % (override, cfg["identity"]))
    ident = override or cfg.get("identity")
    if not ident:
        net = _sanitize(env.get("BERT_NET_HOSTNAME", "")) \
            or ("container" if os.path.exists("/.dockerenv") else "self")
        node = _sanitize(env.get("BERT_NODE_NAME", ""))
        if not node:
            host = socket.gethostname()
            if env.get("WSL_DISTRO_NAME"):
                host = "%s-%s" % (host, env["WSL_DISTRO_NAME"])
            node = _sanitize(host)
        if not node:
            raise Fail("cannot name this node: set node.json identity "
                       "or BERT_NODE_NAME")
        ident = "agent.%s.%s" % (net, node)
    if not isinstance(ident, str) or not IDENT_RE.match(ident) \
            or not ident.startswith("agent."):
        raise Fail("node identity %r is not a valid agent.* identity" % (ident,))
    return ident


def outbox_dir(cfg, share=None):
    if share is not None:
        return os.path.join(share, "outbox")
    if borrowed(cfg):
        return os.path.join(channel_share(cfg), "outbox")
    out = cfg.get("outbox") or os.path.join(KIT_SHARE, "outbox")
    if out.startswith("~"):
        out = os.path.join(HOME, out[1:].lstrip("/\\"))
    return out


def check_delivery_configured(cfg):
    """sec. 3.2 step 2: the kit can deliver from here, or Fail.

    resident/scheduled: this box signs, so its post key must be on disk.
    courier: the key is the courier's; its courier.json must exist.
    """
    t = transport(cfg)
    if t == "courier":
        cj = os.path.join(channel_share(cfg), "courier.json")
        if not os.path.exists(cj):
            if borrowed(cfg):
                raise Fail("borrowed channel of %s: %s missing, so the parent's "
                           "courier has never drained it" % (cfg["identity"], cj),
                           short="parent's courier has never run: %s" % cj)
            raise Fail("courier node but %s missing: the courier has never "
                       "run against this share" % cj)
        return
    tok = os.path.join(KIT_ETC, "token")
    try:
        with open(tok) as f:
            ok = bool(f.read().strip())
    except OSError:
        ok = False
    if not ok:
        raise Fail("no post key at %s; run bert-enrol (it makes this node's "
                   "keys and prints the keyring lines to send Bert)" % tok,
                   short="no post key; run bert-enrol")


def delivery_warning(cfg):
    """sec. 3.3 step 4: a one-line `queued; ...` warning if nothing is
    delivering this outbox right now, else None."""
    t = transport(cfg)
    if t == "resident":
        if lock_is_held(os.path.join(KIT_SHARE, "daemon.lock")):
            return None
        return ("queued; bert-daemon is not running here, so this won't "
                "reach Bert until it starts")
    cj = os.path.join(channel_share(cfg), "courier.json")
    try:
        with open(cj) as f:
            last_ok = json.load(f).get("last_ok")
    except (OSError, ValueError, AttributeError):
        last_ok = None
    t_ok = parse_ts(last_ok)
    if t_ok is not None and time.time() - t_ok <= COURIER_STALE:
        return None
    return ("queued; the %s hasn't drained since %s"
            % ("courier" if t == "courier" else "delivery timer",
               last_ok or "it was installed"))


def pipe_url(cfg):
    """node.json `pipe_url` (the template seeds it), or Fail."""
    url = cfg.get("pipe_url")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise Fail("%s has no pipe_url (re-run bert-node-setup)"
                   % os.path.join(KIT_ETC, "node.json"))
    return url.rstrip("/")


def read_key(cfg, node_ident):
    """The channel's enrolled `read` key (<key dir>/read-token), or Fail.

    Separate from the post key on purpose: a courier node's post key
    lives on the courier, but whoever asks reads its own answers. In
    borrow mode it is the parent's, enrolled on the parent login."""
    path = os.path.join(key_dir(cfg), "read-token")
    try:
        with open(path) as f:
            key = f.read().strip()
    except FileNotFoundError:
        key = ""
    except OSError as e:
        raise Fail("cannot read %s: %s" % (path, e))
    if not key:
        if borrowed(cfg):
            raise Fail("no read key at %s: the parent login %s isn't enrolled "
                       "for reading; run bert-enrol on that login, not here"
                       % (path, node_ident))
        raise Fail("no read key at %s for %s, so answers can't be collected "
                   "here; run bert-enrol" % (path, node_ident))
    return key


# ------------------------------------------------------------ enrolment

POST_KEY = "token"
READ_KEY = "read-token"
KEY_LABEL_MAX = 64     # bert-pipe pipe-key.py LABEL_RE: 1-64 printable


def wanted_keys(cfg):
    """[(scope, path)] the node needs on its own disk. A courier node's
    post key is the courier's (sec. 1.3); everyone who asks reads.
    A borrowing space enrols nothing (Les, #36)."""
    if borrowed(cfg):
        raise Fail("this space borrows %s's channel and holds no keys; "
                   "enrol on that login instead" % cfg["identity"])
    keys = [] if transport(cfg) == "courier" \
        else [("post", os.path.join(KIT_ETC, POST_KEY))]
    return keys + [("read", os.path.join(KIT_ETC, READ_KEY))]


def make_key(path, ident, scope, label):
    """Generate an enrolled key at `path` and return its keyring.tsv line.

    The same contract as bert-pipe clients/pipe-key.py `new`: a `bpk1_`
    token from 32 random bytes, written O_EXCL mode 0600 (never
    overwritten), and the line `identity scope sha256 label date`. The
    token never leaves this box; only the hash goes in the line.
    bert-pipe's `pipe-key.py sync` validates every keyring line, so a
    line that drifted from its format fails there, loudly."""
    if not IDENT_RE.match(ident):
        raise Fail("bad identity %r" % (ident,))
    if not (0 < len(label) <= KEY_LABEL_MAX) or \
            any(not (0x20 <= ord(c) <= 0x7E) for c in label):
        raise Fail("bad key label %r (1-64 printable chars)" % (label,))
    token = "bpk1_" + secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Fail("refusing to overwrite %s" % path)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    h = hashlib.sha256(token.encode()).hexdigest()
    return "\t".join((ident, scope, h, label,
                      datetime.now(timezone.utc).date().isoformat()))


# ----------------------------------------------------------- workspaces

ADJECTIVES = """
able agile amber ample apt arid ashen azure balmy bold brave breezy brisk
bright brief broad bronze calm candid cedar chalky cheery chill civic clear
clever cloudy coastal cobalt cool copper cosmic cozy crisp curly dapper
deft dewy distant dry dusky dusty eager early earthy easy elder even fair
fancy fern fiery firm fleet fluent foggy fond frank free fresh frosty gentle
giant gilded glad glossy golden grand grassy great green hale handy hardy
hasty hazel hazy hearty humble icy idle inky ivory jade jolly keen kind lacy
lanky large late lavish lazy leafy lean level light lilac limber lively lofty
loyal lucid lucky lunar lush major mellow merry mild minty misty modest mossy
murky mystic narrow neat nimble noble north novel oaken ochre olive opal open
orange pale patient pearl peppy plain plucky plush polar polite proud quaint
quick quiet radiant rapid rare ready regal rosy round royal ruddy rugged rustic
sandy sage scarlet serene shady sharp shiny silent silky silver simple sleek
slow smoky smooth snowy snug soft solar solid sonic spare spry stark steady
still stony stout sturdy sunny super sure swift tall tame tawny teal tender
thrifty tidal tidy timber tiny topaz tranquil true tulip upbeat urban usual
valid velvet vivid wandering warm wary wavy wild windy winter wise witty woody
young zany zesty
""".split()

NOUNS = """
acorn alder anchor anvil apple arbor arrow aspen badger banjo barley basin
beacon beaver birch bison bobcat bramble brook buffalo bugle cabin camel
canal canoe canyon cedar cello cinder clover cobble comet condor coral cougar
coyote crane cricket crow dahlia delta dingo dolphin dove dune eagle easel
egret elm ember falcon fennel ferret finch fjord flute forge fox garnet
gecko geyser ginger glacier gopher granite grove gull harbor hare harp hawk
hazel heron hickory hollow hornet ibis iris jackal jaguar jasper juniper
kayak kestrel kettle kiwi koala lagoon lantern lark laurel lemur lichen
lily linden lizard llama locust loom lotus lynx magpie mallard mango maple
marmot marsh meadow mesa mink minnow moose moth mule nectar newt nutmeg
oak ocelot orchid oriole osprey otter owl oyster panda panther parrot
pebble pelican pepper petrel pine plover plum pony poplar prairie puffin
quail quarry quill rabbit raven reed ridge river robin rook rowan saddle
salmon sparrow spruce squid starling stoat stork summit swallow swan
sycamore tapir teal tern thistle thrush tiger timber toad topaz tortoise
trout tulip tundra turtle valley viola vole walnut walrus warbler weasel
whale willow wombat wren yak yarrow zebra zephyr
""".split()


def new_ws_id(taken):
    for _ in range(1000):
        wid = "%s-%s-%s" % (secrets.choice(ADJECTIVES), secrets.choice(ADJECTIVES),
                            secrets.choice(NOUNS))
        if wid not in taken:
            return wid
    raise Fail("could not find an unused workspace id")


def _git(cwd, *args):
    try:
        p = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True,
                           text=True, timeout=5)
    except FileNotFoundError:
        raise Fail("git is not installed")
    except subprocess.TimeoutExpired:
        raise Fail("git %s timed out" % args[0])
    if p.returncode != 0:
        return None
    return p.stdout.strip()


def clean_remote(url):
    """remote.origin.url without any userinfo (a token in an https URL
    must never travel in a report)."""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme in ("http", "https", "ssh", "git") and "@" in parts.netloc:
        host = parts.netloc.rsplit("@", 1)[1]
        return urlunsplit((parts.scheme, host, parts.path, parts.query, ""))
    return url


def git_tree(cwd):
    """(root, gitdir) of the working tree containing cwd, or Fail."""
    if not cwd or not os.path.isdir(cwd):
        raise Fail("launch directory %r does not exist" % (cwd,))
    root = _git(cwd, "rev-parse", "--show-toplevel")
    gitdir = _git(cwd, "rev-parse", "--absolute-git-dir")
    if not root or not gitdir:
        raise Fail("not inside a git working tree (%s): walk-in identity "
                   "needs one" % cwd)
    return os.path.realpath(root), os.path.realpath(gitdir)


def _read_names(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {"version": 1, "workspaces": {}}
    except ValueError as e:
        raise Fail("%s is not valid JSON: %s" % (path, e))
    if not isinstance(data, dict) or not isinstance(data.get("workspaces"), dict):
        raise Fail("%s is not a bert names file" % path)
    for rel, ent in data["workspaces"].items():
        if not (isinstance(ent, dict) and WS_ID_RE.match(str(ent.get("id", "")))
                and isinstance(ent.get("name"), str)):
            raise Fail("%s: bad entry for %r" % (path, rel))
    return data


def _relpath(root, cwd):
    rel = os.path.relpath(os.path.realpath(cwd), root)
    if rel == "." :
        return "."
    rel = rel.replace(os.sep, "/")
    if rel.startswith(".."):
        raise Fail("launch directory %s is outside its tree %s" % (cwd, root))
    return rel


def resolve_workspace(cwd, create=True):
    """sec. 1.2. Returns a dict describing the workspace at cwd:
    tree, sub (or None), identity, root, path, gitdir, name, tree_name,
    repo, and created (True if this call minted the workspace's id)."""
    root, gitdir = git_tree(cwd)
    rel = _relpath(root, cwd)
    store = os.path.join(gitdir, NAMES_FILE)
    data = _read_names(store)
    wss = data["workspaces"]
    created = False
    if "." not in wss or rel not in wss:
        if not create:
            raise Fail("no bert workspace at %s (start a session there first)" % rel)
        with open(store + ".lock", "a") as lf:
            _lock(lf, LOCK_TIMEOUT)
            data = _read_names(store)
            wss = data["workspaces"]
            taken = {e["id"] for e in wss.values()}
            for key in (".", rel):
                if key not in wss:
                    wid = new_ws_id(taken)
                    taken.add(wid)
                    wss[key] = {"id": wid, "name": wid}
                    created = True
            if created:
                write_json_atomic(store, data)
    tree = wss["."]
    sub = wss[rel] if rel != "." else None
    ident = "agent.ws.%s" % tree["id"] + (".%s" % sub["id"] if sub else "")
    return {
        "tree": tree["id"], "sub": sub["id"] if sub else None,
        "identity": ident, "root": root, "path": rel, "gitdir": gitdir,
        "name": (sub or tree)["name"], "tree_name": tree["name"],
        "repo": clean_remote(_git(root, "config", "--get", "remote.origin.url")),
        "created": created,
    }


def rename_workspace(cwd, new_name):
    """Rename the workspace at cwd. Returns (ws, old_name)."""
    name = new_name.strip()
    if not name:
        raise Fail("empty name")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise Fail("name must be one plain line")
    if len(name) > NAME_MAX:
        raise Fail("name longer than %d chars" % NAME_MAX)
    ws = resolve_workspace(cwd, create=True)
    store = os.path.join(ws["gitdir"], NAMES_FILE)
    with open(store + ".lock", "a") as lf:
        _lock(lf, LOCK_TIMEOUT)
        data = _read_names(store)
        ent = data["workspaces"][ws["path"]]
        old = ent["name"]
        ent["name"] = name
        write_json_atomic(store, data)
    ws = resolve_workspace(cwd, create=False)
    return ws, old


def workspace_names(state):
    """(name, tree_name) for a session's workspace, re-read from the
    names file (sec. 3.1: names are never cached in session state)."""
    ws = state["ws"]
    data = _read_names(os.path.join(state["gitdir"], NAMES_FILE))
    wss = data["workspaces"]
    tree = wss.get(".")
    if not tree or tree["id"] != ws["tree"]:
        raise Fail("workspace %s is gone from %s" % (ws["tree"], state["gitdir"]))
    name = tree["name"]
    if ws.get("sub"):
        sub = wss.get(ws["path"])
        if not sub or sub["id"] != ws["sub"]:
            raise Fail("workspace %s is gone from %s" % (ws["sub"], state["gitdir"]))
        name = sub["name"]
    return name, tree["name"]


# ------------------------------------------------------- session state

def session_path(sid):
    if not isinstance(sid, str) or not SESSION_RE.match(sid):
        raise Fail("bad session id %r" % (sid,))
    return os.path.join(KIT_SHARE, "sessions", sid + ".json")


def read_session(sid):
    path = session_path(sid)
    try:
        with open(path) as f:
            st = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError as e:
        raise Fail("%s is not valid JSON: %s" % (path, e))
    if not (isinstance(st, dict) and WS_IDENT_RE.match(str(st.get("identity", "")))
            and isinstance(st.get("ws"), dict) and st.get("gitdir")):
        raise Fail("%s is not a bert session state file" % path)
    return st


def write_session(sid, ws, node):
    path = session_path(sid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    st = {"version": 1, "session_id": sid, "identity": ws["identity"],
          "origin": "workspace", "node": node, "gitdir": ws["gitdir"],
          "ws": {"tree": ws["tree"], "sub": ws["sub"], "root": ws["root"],
                 "path": ws["path"], "repo": ws["repo"]},
          "created": utcnow()}
    write_json_atomic(path, st)
    return st


# --------------------------------------------------------------- outbox

def queue(cfg, obj, stem):
    """Append obj as one line to outbox/<stem>.jsonl; return the path.

    One write() of a whole line opened O_APPEND, so concurrent writers
    never interleave inside a line. A borrowing space writes into its
    parent's outbox, so its files carry the space name
    (<space>.<stem>.jsonl) and never share one with the parent or
    another space."""
    out = outbox_dir(cfg)
    os.makedirs(out, exist_ok=True)
    if borrowed(cfg):
        stem = "%s.%s" % (cfg["space"]["name"], stem)
    path = os.path.join(out, stem + ".jsonl")
    data = (json.dumps(obj, ensure_ascii=True) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return path


def report_line(state, node_ident, kind, text, thread=None, node=None, refs=None,
                want=None, space=None):
    """The outbox line for one session report (sec. 3.3 step 3).
    want="answer" (bert-ask only) asks the hub to answer a question.
    space: node.json `space` (borrow mode), copied into ws.space so the
    hub can tell spaces that share one identity apart."""
    if kind not in KINDS:
        raise Fail("kind must be one of %s" % "|".join(KINDS))
    if want is not None and (want not in WANTS or kind != "question"):
        raise Fail("want=%r is only for a question (one of %s)"
                   % (want, "|".join(WANTS)))
    if thread is not None and not THREAD_RE.match(thread):
        raise Fail("bad thread id %r (want t-YYYYMMDD-slug)" % thread)
    if node is not None and not NODE_RE.match(node):
        raise Fail("bad --node %r (a registry id you were given: t-… or k-…)" % node)
    refs = list(refs or [])
    if len(refs) > REFS_MAX:
        raise Fail("at most %d --ref" % REFS_MAX)
    for r in refs:
        if not REF_RE.match(r):
            raise Fail("bad --ref %r (a github.com URL or owner/repo@sha)" % r)
    name, tree_name = workspace_names(state)
    ws = state["ws"]
    line = {"id": uuid.uuid4().hex, "kind": kind, "text": text, "sent": utcnow(),
            "identity": state["identity"], "session": state["session_id"],
            "ws": {"tree": ws["tree"], "sub": ws.get("sub"), "name": name,
                   "tree_name": tree_name, "path": ws["path"], "root": ws["root"],
                   "host": node_ident, "repo": ws.get("repo", "")}}
    if space:
        line["ws"]["space"] = dict(space)
    if thread:
        line["thread"] = thread
    if node:
        line["node"] = node
    if refs:
        line["refs"] = refs
    if want:
        line["want"] = want
    return line
