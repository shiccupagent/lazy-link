"""colab.py - `imagegen.py make RECIPE ASKS.json --on colab`: the same recipe on a Google Colab machine, for when your PC
is busy. Same graph, same model files (sha256 from models.json), same asks, same output names. Your PC stays the default.

Needs Google's own command line tool, signed in once by you: `uv tool install google-colab-cli`, then `colab usage`.
It uses the compute units of a Colab plan you already have. This file never buys any: at zero it stops.

One run = one rented machine for the whole batch:
  units before -> new machine -> right graphics card? -> send the job -> linux/colab_job.py installs ComfyUI, downloads
  the models, makes the asks -> each finished file comes back at once, sha256 checked -> stop the machine -> units after

The machine is stopped on every way out (done, failed, Ctrl-C, kill), and the stop is checked. If this computer dies,
the machine gives itself back after 15 minutes without a look (colab_job.py). Three limits end a run early: --timeout
(the whole session, seconds), --max-units (10) and the day's units (DAY_UNITS, all batches together). Finished files are
kept; the same command again makes only the rest.

What goes up: models.json, the recipe, four scripts, asks.json and the asks' pictures. Never config.json, never a key.
Only recipes with a "colab" entry in models.json run there. Send only pictures you may share with a cloud service.
"""
import contextlib, hashlib, io, json, os, re, shutil, signal, subprocess, sys, tarfile, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREFIX = "lazylink-"           # our sessions' names; `imagegen.py colab stop` stops only these
GPUS = {"L4": "L4", "T4": "T4", "A100": "A100", "H100": "H100", "G4": "RTX PRO 6000"}   # what nvidia-smi calls each one
ROOT = "/content/lazy"
LONGEST_S = 11 * 3600          # Google ends a session at about 12 hours; end ours first, with the results home
PART = 16 * 2**20              # one upload request; Colab takes each file as one JSON message
MAX_UNITS = 10                 # one batch stops here (--max-units)
DAY_UNITS = 20                 # and all batches of one day here, whatever --max-units says
LEDGER = Path.home() / ".lazy-link-colab.json"   # what was used today, counted on this computer for every checkout
SETUP_S, ASK_S = 1500, 900     # the default session limit: set-up, plus this per ask (or the recipe's own colab.ask_s)
LOOK_S = 45                    # one look waits this long on the machine for news
TOOL_S = 30                    # the tool's own share of a call. It waits 10 s for its connection, then sends the code even without one: the code
                               # is lost and it waits for ever (about 1 call in 100, 2026-12-25 to 27). A call this much over its time was lost
STARTS = 3                     # so a start is sent up to this often; START itself lets only one of them begin
LOST_S = 600                   # no answer for this long = give up (a lost line, not a lost machine)
UNITS_EVERY_S = 120
RATES = {"T4": 1.32, "L4": 2.62}   # units an hour of one machine, measured alone; used while other machines run beside ours
CARD_WAIT_S, CARD_RETRY_S = 1800, 180   # no card free: ask again this often, for this long. It costs nothing
MACHINES = 3                   # this many in a row that do not answer = give up
DRIVER_MARGIN_S = 300          # the machine's own limit comes this much after ours
MARK = "LAZY "


class Colab(Exception):
    """Something the Colab tool said no to; the message is safe to print."""


class Busy(Colab):
    """Google has none of these cards free right now (2026-12-25, a Friday 07:24: HTTP 503 for an L4)."""


class Deaf(Colab):
    """A new machine that never answers its first command (2026-12-25: 1 of the first 2 T4s). Another one usually does."""


class Stopped(SystemExit):
    pass


# ---------------------------------------------------------------- Google's tool

def tool():
    t = shutil.which("colab") or str(Path.home() / ".local/bin/colab")
    if not os.access(t, os.X_OK):
        sys.exit("imagegen: --on colab needs Google's Colab tool: uv tool install google-colab-cli, then run `colab usage` once and sign in")
    return t


def said(p):
    """What the tool said, short and without anything secret: its errors can carry a web address with an access token."""
    lines = [s.strip() for s in ((p.stdout or "") + "\n" + (p.stderr or "")).splitlines() if s.strip()]
    keep = [s for s in lines if s.startswith("[colab]")] or lines[-1:]
    text = re.sub(r"\?\S*", "?...", " ".join(keep))
    return re.sub(r"[A-Za-z0-9_\-+/=.]{60,}", "...", text)[:600] or f"exit code {p.returncode}"


def call(args, timeout, stdin="", check=True):
    """One command of the tool. It runs in a session of its own: a Ctrl-C reaches this program, which then stops the
    machine, and never the tool half way through asking Google for one."""
    env = {**os.environ, "TYPER_STANDARD_TRACEBACK": "1", "NO_COLOR": "1", "TERM": "dumb"}
    try:
        p = subprocess.run([tool(), *args], input=stdin, capture_output=True, text=True, timeout=timeout,
                           start_new_session=True, env=env)
    except subprocess.TimeoutExpired:
        raise Colab(f"colab {args[0]} gave no answer in {timeout} s")
    if "To authorize colab-cli" in (p.stderr or "") + (p.stdout or ""):   # it wants a sign-in; never print that address
        sys.exit("imagegen: the Colab tool is not signed in. Run `colab usage` yourself in a terminal once and follow it.")
    if check and p.returncode:
        raise Colab(f"colab {args[0]}: {said(p)}")
    return p


def usage():
    """(units left, units per hour now, machines running)"""
    text = call(["usage"], 90).stdout
    got = [re.search(p, text) for p in (r"balance:\s*(-?[\d.]+)", r"rate:\s*(-?[\d.]+)", r"assignments:\s*(\d+)")]
    if not all(got):
        raise Colab("colab usage: could not read the units left")
    return float(got[0][1]), float(got[1][1]), int(got[2][1])


def our_rate(gpu, total, machines):
    """Units an hour of our machine. Google gives one sum for the whole account; with others running it is not only ours,
    so then the table counts. A card without a row there keeps the sum: that stops early, never late."""
    return total if machines <= 1 else min(total, RATES.get(gpu, total))


def used_today():
    """Units our batches used since midnight, counted on this computer; somebody else's notebook does not count."""
    book = json.loads(LEDGER.read_text()) if LEDGER.exists() else {}
    return book["used"] if book.get("day") == time.strftime("%Y-%m-%d") else 0.0


def charge(day, used):
    """Written while a batch runs, so a killed one counts too. A batch counts on the day it began."""
    save({"day": day, "used": round(used, 2)}, LEDGER)


def sessions():
    """[(name, endpoint, card)] of every machine Google says is running; the name is ? when it was not started from here."""
    text = call(["sessions"], 90).stdout
    rows = re.findall(r"^\[([^\]]+)\] (\S+) \| Hardware: ([^|]+?) \|", text, re.M)
    if not rows and "No active sessions" not in text:
        raise Colab("colab sessions: could not read the list")
    return rows


def show_usage(when, u=None):
    b, rate, n = u or usage()
    print(f"colab {when}: {b:.2f} units left, {rate:.2f} an hour now, {n} machine(s) running", flush=True)
    return b


# ---------------------------------------------------------------- the machine

@contextlib.contextmanager
def signals(handler):
    old = {n: signal.signal(getattr(signal, n), handler) for n in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, n)}
    try:
        yield
    finally:
        for n, h in old.items():
            signal.signal(getattr(signal, n), signal.SIG_DFL if h is None else h)


def stop_now(num, frame):
    raise Stopped(f"imagegen: stopped by {signal.Signals(num).name}")


class Machine:
    """`with Machine("L4") as m:` rents one, checks its card, and stops it on every way out."""

    def __init__(self, gpu, min_vram_gb=0, wait_s=0, machines=MACHINES):
        self.gpu, self.min_vram_gb, self.wait_s, self.machines = gpu, min_vram_gb, wait_s, machines
        self.name, self.endpoint = None, None
        self.began = None      # set just before Google is asked for a machine
        self.maybe = False     # True from then on, until Google's own list says that none of ours is running
        self.card = gpu
        self.tries = 0
        self.deaf_s = 0.0      # what machines that never answered ran before this one: they cost units too

    def used_s(self):
        return self.deaf_s + time.time() - self.began

    def __enter__(self):
        give_up, deaf = time.time() + self.wait_s, 0
        while True:
            try:
                return self.rent()
            except Busy as e:
                if time.time() + CARD_RETRY_S > give_up:
                    raise Colab(f"no {self.gpu} free at Google, asked for {self.wait_s / 60:.0f} min. Nothing was used. Try later, or another --gpu ({e})")
                print(f"colab: {time.strftime('%H:%M')} no {self.gpu} free at Google, asking again in {CARD_RETRY_S / 60:.0f} min", flush=True)
                time.sleep(CARD_RETRY_S)   # a signal ends this at once
            except Deaf as e:   # rent() has stopped it
                deaf += 1
                if self.maybe or deaf >= self.machines:
                    raise
                self.deaf_s = self.used_s()
                print(f"colab: {e}. Taking another one", flush=True)

    def rent(self):
        late = []
        self.name, self.endpoint = f"{PREFIX}{time.strftime('%m%d-%H%M%S')}-{self.tries}", None
        self.tries += 1
        before = {e for _, e, _ in sessions()}
        self.began, self.maybe = time.time(), True
        try:
            with signals(lambda num, frame: late.append(num)):   # a signal now waits until we know what we rented
                try:
                    call(["new", "-s", self.name, "--gpu", self.gpu], 900)
                except Colab as e:
                    if re.search(r"HTTP 50[234] while allocating", str(e)):
                        raise Busy(str(e))
                    raise
                finally:
                    self.find(before)
            if late:
                stop_now(late[0], None)
            if not self.endpoint:
                raise Colab(f"colab new said yes, but {self.name} is not on the list of machines")
            self.card = self.check_card()
        except BaseException:
            self.stop()
            raise
        return self

    def find(self, before):
        """Our endpoint, also when `new` failed: Google may have started one all the same."""
        now = [r for r in sessions() if r[1] not in before]
        self.endpoint = next((e for n, e, _ in now if n == self.name), None)
        self.maybe = bool(self.endpoint)
        for n, e, card in now:
            if n == "?" and not self.endpoint:   # could also be a notebook somebody opened this minute: never guess
                print(f"imagegen: CHECK THIS: a {card} machine nobody named appeared while ours was starting. If no notebook "
                      f"was opened just now, it is ours and costs units: colab stop -s {e}", file=sys.stderr, flush=True)

    def __exit__(self, *exc):
        self.stop()

    def stop(self):
        """Stop it and look that it is gone. By name first, then by endpoint (the tool forgets a name after a 404)."""
        if not self.maybe:
            return
        why = ""
        with signals(signal.SIG_IGN):
            for wait in (0, 5, 15, 30):
                time.sleep(wait)
                try:
                    for name in filter(None, (self.name, self.endpoint)):
                        call(["stop", "-s", name], 120, check=False)
                        if not any(n == self.name or e == self.endpoint for n, e, _ in sessions()):
                            print(f"colab: machine stopped after {(time.time() - self.began) / 60:.1f} min", flush=True)
                            self.maybe = False
                            return
                except (Colab, SystemExit) as e:
                    why = str(e)
        print(f"imagegen: THE COLAB MACHINE MAY STILL BE RUNNING and using units ({why or 'still on the list'}).\n"
              f"  Stop it: colab stop -s {self.endpoint or self.name}    See it: colab sessions", file=sys.stderr, flush=True)

    def python(self, code, silent_s=45):
        """Run code in the machine's notebook kernel; returns what it printed after MARK, as data."""
        p = call(["exec", "-s", self.name, "--timeout", str(silent_s)], silent_s + TOOL_S, stdin=code)
        hits = [s for s in p.stdout.splitlines() if s.startswith(MARK)]   # the tool may show a growing output twice
        for s in reversed(hits):
            with contextlib.suppress(ValueError):
                return json.loads(s[len(MARK):])
        raise Colab(f"no answer from the machine: {said(p)}")

    def check_card(self):
        """Google may hand out another card than the one asked for: slower, or dearer."""
        code = ("import json, os, subprocess\n"
                "try:\n"
                "    r = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total,driver_version', '--format=csv,noheader,nounits'],\n"
                "                       capture_output=True, text=True, timeout=30)\n"
                "    out = r.stdout.strip()\n"
                "except Exception as e:\n"
                "    out = ''\n"
                f"print({MARK!r} + json.dumps({{'smi': out, 'ram': os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 1e9}}))\n")
        for wait in (0, 5, 15):
            time.sleep(wait)
            try:
                info = self.python(code)
                break
            except Colab as e:
                why = str(e)
        else:
            raise Deaf(f"the new machine does not answer ({why})")
        got = info["smi"]
        if not got:
            raise Colab(f"asked for a {self.gpu}, got a machine with no graphics card")
        name, mem, driver = (x.strip() for x in got.splitlines()[0].split(","))
        print(f"colab: {self.name} has a {name}, {int(mem) / 1024:.0f} GB, driver {driver}; {info['ram']:.0f} GB of memory", flush=True)
        if not re.search(rf"\b{re.escape(GPUS[self.gpu])}\b", name):
            raise Colab(f"asked for a {self.gpu}, got a {name}")
        if int(mem) < self.min_vram_gb * 1000:
            raise Colab(f"the {name} has {int(mem)} MB, this recipe needs {self.min_vram_gb} GB")
        return name

    def upload(self, src, dst):
        call(["upload", "-s", self.name, str(src), dst], 600)

    def download(self, src, dst, size, sha):
        """One file, checked against the machine's own sha256; it only gets its real name when it is right."""
        part = dst.with_name(dst.name + ".part")
        why = ""
        try:
            for wait in (0, 5, 20):
                time.sleep(wait)
                try:   # three slow tries stay under colab_job.py's ABANDON_S
                    call(["download", "-s", self.name, src, str(part)], 240)
                    data = part.read_bytes()
                    if len(data) == size and hashlib.sha256(data).hexdigest() == sha:
                        os.replace(part, dst)
                        return
                    why = f"{len(data)} bytes, expected {size}, or another sha256"
                except (Colab, OSError) as e:
                    why = str(e)
        finally:
            part.unlink(missing_ok=True)
        raise Colab(f"{dst.name} did not come back whole: {why}")


# ---------------------------------------------------------------- one job

START = """
import hashlib, io, json, os, pathlib, subprocess, sys, tarfile, time
cfg = json.loads(%r)
root = pathlib.Path(%r)
data = b"".join(pathlib.Path(p).read_bytes() for p in cfg["parts"])
if hashlib.sha256(data).hexdigest() != cfg["sha256"]:
    sys.exit("the job arrived damaged")
try:
    (root / "job").mkdir(parents=True)   # only one start can make it
except FileExistsError:   # sent again, but the first one did begin: only its answer was lost
    for _ in range(200):
        if (root / "pid").exists():
            break
        time.sleep(0.1)
else:
    tarfile.open(fileobj=io.BytesIO(data)).extractall(root / "job", filter="data")
    _lazy = subprocess.Popen([sys.executable, "-u", "colab_job.py", str(cfg["limit_s"])], cwd=root / "job", stdin=subprocess.DEVNULL,
                             stdout=open(root / "driver.txt", "ab"), stderr=subprocess.STDOUT, start_new_session=True)
    (root / "pid.part").write_text(str(_lazy.pid))
    os.replace(root / "pid.part", root / "pid")
print(%r + json.dumps({"pid": int((root / "pid").read_text())}))
"""

LOOK = """
import json, os, pathlib, time
def _alive(pid):
    if "_lazy" in globals():
        return _lazy.poll() is None
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
def _look(pid, n, off, wait):
    root, t0 = pathlib.Path(%r), time.time()
    (root / "seen").touch()
    while True:
        alive = _alive(pid)
        f = root / "events.jsonl"
        ev = f.read_text(encoding="utf-8").split("\\n")[:-1] if f.exists() else []
        if len(ev) > n or not alive or time.time() - t0 > wait:
            break
        time.sleep(1)
    text = b""
    if (root / "log.txt").exists():
        with open(root / "log.txt", "rb") as f:
            f.seek(off); text = f.read(60000)
    text = text[:text.rfind(b"\\n") + 1]
    more = "" if alive or ev else (root / "driver.txt").read_text(errors="replace")[-1500:]
    print(%r + json.dumps({"events": ev[n:], "log": text.decode("utf-8", "replace"), "off": off + len(text), "alive": alive, "driver": more}))
_look(%d, %d, %d, %d)
"""


def model_files(r, models, asks):
    """The recipe's model files, plus the cutout model when an ask wants one (a PC has it already, a new machine has nothing)."""
    return r["files"] + ([models["cutout"]["model"]] if any(x.get("cutout") is True for x in asks) else [])


def ask_key(r, models, tmpl, ask, pic):
    """What a finished ask was made from: if any of it changes, the ask is made again."""
    h = hashlib.sha256(json.dumps([r["version"], model_files(r, models, [ask]), r.get("fixed"), ask], sort_keys=True).encode())
    h.update(tmpl)
    if pic:
        h.update(Path(pic).read_bytes())
    return h.hexdigest()


def unfold(tar):
    """A folder that came as one tar (a clip's PNG frames): OUT/<folder>/..., as a job on the PC leaves it."""
    out = tar.parent
    with tarfile.open(tar) as t:
        t.extractall(out, filter="data")
        names = [i.name for i in t if i.isfile()]
    tar.unlink()
    return [{"name": n, "sha256": hashlib.sha256((out / n).read_bytes()).hexdigest()} for n in names]


def pack(files, texts):
    """The job as one tar: files = [(local file, place in the job)], texts = {place: text}. No owner, no local paths."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for place, data in [(p, Path(f).read_bytes()) for f, p in files] + [(p, s.encode()) for p, s in texts.items()]:
            i = tarfile.TarInfo(place)
            i.size = len(data)
            t.addfile(i, io.BytesIO(data))
    return buf.getvalue()


def make(key, r, models, asks, pics, out, gpu=None, limit_s=None, max_units=MAX_UNITS, wait_s=CARD_WAIT_S):
    """asks and pics as imagegen.make() prepared them (pics: [(local file, inputs/<name>)]). Leaves OUT as a job on the
    PC does: <name>__<key>.<ext>, timings.json, comfy.log, plus colab.json (what was made, from what, at what cost)."""
    if "colab" not in r:
        ok = [k for k, v in models["recipes"].items() if isinstance(v, dict) and "colab" in v]
        sys.exit(f"imagegen make {key}: not set up for Colab (models.json recipes.<name>.colab); ready there: {', '.join(ok)}")
    if any(models["files"][f].get("gated") for f in model_files(r, models, asks)):
        sys.exit(f"imagegen make {key}: this recipe needs a key for its model files, and keys never go to Colab")
    if len({x["name"] for x in asks}) != len(asks):
        sys.exit(f"imagegen make {key}: two asks have the same name; their files would overwrite each other")
    gpu = gpu or r["colab"]["gpu"]
    if gpu not in GPUS:
        sys.exit(f"imagegen make: --gpu {gpu}? Colab has {', '.join(GPUS)}")
    out.mkdir(parents=True, exist_ok=True)
    tmpl_file = HERE / "recipes" / f"{r['template']}.api.json"
    where = {place: src for src, place in pics}
    keys = {x["name"]: ask_key(r, models, tmpl_file.read_bytes(), x, where.get(f"inputs/{x['image']}") if "image" in x else None) for x in asks}
    book_file = out / "colab.json"
    book = json.loads(book_file.read_text()) if book_file.exists() else {"asks": {}, "sessions": []}

    def have(name):
        b = book["asks"].get(name)
        return bool(b) and b["key"] == keys[name] and all(
            (out / f["name"]).is_file() and hashlib.sha256((out / f["name"]).read_bytes()).hexdigest() == f["sha256"] for f in b["files"])

    todo = [x for x in asks if not have(x["name"])]
    for x in asks:
        if x not in todo:
            print(f"have  {x['name']} (made before from the same picture and settings)")
    if todo:
        limit_s = limit_s or min(SETUP_S + r["colab"].get("ask_s", ASK_S) * len(todo), LONGEST_S)
        want = {"recipe": key, "files": model_files(r, models, todo), "ask_s": round(limit_s)}   # one slow ask may use the whole session
        rent(want, r, todo, keys, where, out, book, book_file, gpu, limit_s, max_units, wait_s)
    rows = [book["asks"][x["name"]]["row"] for x in asks if have(x["name"])]
    last = book["sessions"][-1] if book["sessions"] else {}
    timings = {"comfy_boot_s": last.get("comfy_boot_s"), "comfy": f"Colab {last.get('card', '')}".strip(), "runs": rows}
    (out / "timings.json").write_text(json.dumps(timings, indent=1))
    left = [x["name"] for x in asks if not have(x["name"])]
    if left:
        sys.exit(f"imagegen make: {len(rows)} of {len(asks)} came back and are kept in {out}. Not made: {', '.join(left)}. "
                 "The same command again makes only those.")


def rent(want, r, todo, keys, where, out, book, book_file, gpu, limit_s, max_units, wait_s):
    pics = [(src, place) for place, src in where.items() if place in {f"inputs/{x['image']}" for x in todo if "image" in x}]
    files = [(HERE / "linux" / "colab_job.py", "colab_job.py"), (HERE / "linux" / "setup.sh", "setup.sh"),
             (HERE / "linux" / "fetch.sh", "fetch.sh"), (HERE / "models.json", "batch/models.json"),
             (HERE / "pc" / "batch.py", "batch/batch.py"),
             (HERE / "recipes" / f"{r['template']}.api.json", f"batch/recipes/{r['template']}.api.json"),
             *((src, f"batch/{place}") for src, place in pics)]
    job = pack(files, {"batch/asks.json": json.dumps(todo, indent=1), "batch/want.json": json.dumps(want)})
    hire(job, {x["name"]: keys[x["name"]] for x in todo}, out, book, book_file, gpu, limit_s, max_units, wait_s,
         r["colab"].get("min_vram_gb", r.get("min_vram_gb", 0)), f"{len(files)} files, {len(job) / 1e6:.1f} MB ({len(pics)} pictures)")


def hire(job, keys, out, book, book_file, gpu, limit_s, max_units, wait_s=CARD_WAIT_S, min_vram_gb=0, what="", machines=MACHINES):
    """Rent one machine for a packed job, within every limit, and stop it on every way out. The job is any tar with a
    colab_job.py that writes the events work() reads; keys = {ask: what it is made from} of the asks to bring home.
    machines = 1: a machine that never answers ends the run, instead of another one being taken."""
    session = {"card": gpu, "started": time.strftime("%Y-%m-%d %H:%M"), "asks": len(keys)}
    problem, before, m = None, 0.0, Machine(gpu, min_vram_gb, wait_s, machines)   # session["shared"]: another machine ran beside ours
    with signals(stop_now):
        try:
            units = usage()
            before = show_usage("before", units)
            session["shared"] = units[2] > 0
            if before < 0.5:
                sys.exit("imagegen: no Colab units left. Nothing started; they come back with the plan's next month.")
            today, used = time.strftime("%Y-%m-%d"), used_today()
            day = DAY_UNITS - used
            if day < 0.5:
                sys.exit(f"imagegen: today's {DAY_UNITS} Colab units are used ({LEDGER}). Nothing started; it can go on tomorrow.")
            max_units = min(max_units, day)
            ours = [n for n, _, _ in sessions() if n.startswith(PREFIX)]
            if ours:
                sys.exit(f"imagegen: a Lazy Link machine is already running on Colab ({', '.join(ours)}). Wait for it, or: imagegen.py colab stop")
            print(f"colab: {len(keys)} ask(s) on a {gpu}; at most {limit_s / 60:.0f} min and {max_units:.3g} units (today: {day:.3g} of {DAY_UNITS} left). "
                  f"Going up: {what or f'{len(job) / 1e6:.1f} MB'}", flush=True)
            with m:
                work(m, job, keys, out, book, book_file, session, before, limit_s, max_units, lambda units: charge(today, used + units))
        except Colab as e:
            problem = str(e)
        finally:
            if m.began:
                session.update(card=m.card, minutes=round(m.used_s() / 60, 1))
                if problem or sys.exc_info()[1]:
                    session["ended"] = problem or str(sys.exc_info()[1])
                with signals(signal.SIG_IGN):
                    try:
                        time.sleep(5)
                        left = usage()
                        show_usage("after", left)
                        session["shared"] = session["shared"] or left[2] > 0
                        # the account's balance also pays for the others: with one beside us only the clock is ours
                        by_clock = session.get("units_by_clock") or round(RATES.get(gpu, 0) * session["minutes"] / 60, 2)
                        session["units"] = by_clock if session["shared"] else round(before - left[0], 2)
                        charge(today, used + max(session["units"], session.get("units_by_clock", 0)))
                    except (Colab, SystemExit) as e:
                        print(f"imagegen: could not read the units after the run ({e})", file=sys.stderr)
                    book["sessions"].append(session)
                    save(book, book_file)
                    print(f"colab: {session['minutes']} min, {session.get('units', '?')} units (by the clock: "
                          f"{session.get('units_by_clock', '?')}), set-up "
                          f"{session.get('setup_min', '?')} min", flush=True)
    if problem:
        print(f"imagegen: COLAB RUN FAILED: {problem}", file=sys.stderr, flush=True)


def save(book, book_file):
    tmp = book_file.with_name(book_file.name + ".part")
    tmp.write_text(json.dumps(book, indent=1))
    os.replace(tmp, book_file)


def begin(m, start):
    """Start the job and return its process number. No answer: look that the machine is still ours and send it again."""
    for left in reversed(range(STARTS)):
        try:
            return m.python(start)["pid"]
        except Colab as e:
            if not left:
                raise Colab(f"the job did not start, sent {STARTS} times ({e})")
            if m.endpoint not in {x for _, x, _ in sessions()}:
                raise Colab("the session ended early: Google took the machine back")
            print(f"colab: the start got no answer, sending it again ({e})", flush=True)
            time.sleep(5)


def work(m, job, keys, out, book, book_file, session, before, limit_s, max_units, count):
    """Send the job, then look about once a minute until it ends: print its log, bring back what is finished, mind the
    limits. Raises Colab when it ended any other way than well."""
    with tempfile.TemporaryDirectory() as td:
        parts = []
        for i in range(0, len(job), PART):
            f = Path(td) / f"lazy-job.{len(parts):03d}"
            f.write_bytes(job[i:i + PART])
            m.upload(f, f"/content/{f.name}")
            parts.append(f"/content/{f.name}")
    cfg = {"parts": parts, "sha256": hashlib.sha256(job).hexdigest(), "limit_s": round(limit_s + DRIVER_MARGIN_S)}
    pid = begin(m, START % (json.dumps(cfg), ROOT, MARK))
    n, off, answered, units_at, rate, alone, used, balance = 0, 0, time.time(), 0, 0.0, 0.0, 0.0, before
    trouble = []   # asks whose files did not come back: the others go on, and the run still ends as failed
    log = open(out / "_log.txt", "w", encoding="utf-8")

    def look(wait):
        nonlocal n, off, answered
        a = m.python(LOOK % (ROOT, MARK, pid, n, off, wait), wait + 30)
        answered = time.time()
        n, off = n + len(a["events"]), a["off"]
        log.write(a["log"])
        log.flush()
        for line in a["log"].splitlines():
            print("  " + line[:220], flush=True)
            boot = re.search(r"ComfyUI up in ([\d.]+) s", line)
            if boot:
                session["comfy_boot_s"] = float(boot[1])
        end = None
        for e in map(json.loads, a["events"]):
            if e["kind"] == "ready":
                session.update(setup_min=round((time.time() - m.began) / 60, 1), python_torch=e["python_torch"], comfy=e["comfy"],
                               setup_s=e["setup_s"], fetch_s=e["fetch_s"])
            elif e["kind"] == "done":
                try:
                    bring(e)
                except Colab as x:
                    trouble.append(str(x))
                    print(f"imagegen: {x}", file=sys.stderr, flush=True)
            elif e["kind"] == "exit":
                end = e
                session["ram_low_gb"] = e.get("ram_low_gb")
            elif e["kind"].startswith("give_back"):
                print(f"colab: the machine says {e['kind']}: {e['why']}", file=sys.stderr, flush=True)
        if end is None and not a["alive"]:
            end = {"ok": False, "phase": "driver", "why": "it stopped without saying why " + a["driver"][-600:]}
        return end

    def bring(e):
        name = e["row"]["ask"]
        if not e["files"]:
            raise Colab(f"{name}: the recipe ended without a file")
        files = []
        for f in e["files"]:
            m.download(f"{ROOT}/{f['at']}", out / f["name"], f["size"], f["sha256"])
            files += unfold(out / f["name"]) if f["folder"] else [{"name": f["name"], "sha256": f["sha256"]}]
        book["asks"][name] = {"key": keys[name], "row": e["row"], "files": files, "card": m.card}
        save(book, book_file)
        print(f"colab: {name} is here, {e['row']['seconds']:.0f} s", flush=True)

    end = None
    try:
        while end is None:
            age = time.time() - m.began
            if time.time() - units_at > UNITS_EVERY_S:
                with contextlib.suppress(Colab):   # the clock below still counts while Google does not answer
                    balance, now, machines = usage()
                    units_at = time.time()
                    if machines > 1:
                        session["shared"] = True
                    else:
                        alone = max(alone, now)
                    rate = alone or max(rate, our_rate(m.gpu, now, machines))
                    if not session.get("shared"):
                        used = max(used, before - balance)
            session["units_by_clock"] = round(rate * m.used_s() / 3600, 2)
            spent = max(used, session["units_by_clock"])   # Google's count can lag, the clock cannot
            count(spent)
            over = (f"the session's limit of {limit_s / 60:.0f} min" if age > limit_s else
                    f"{max_units:.3g} units" if spent >= max_units else
                    "no units left" if min(balance, before - spent) < 0.2 else None)
            try:
                end = look(0 if over else LOOK_S)
            except Colab as e:
                if over or time.time() - answered > LOST_S:
                    raise
                if m.endpoint not in {x for _, x, _ in sessions()}:
                    raise Colab("the session ended early: Google took the machine back")
                print(f"colab: no answer, looking again ({e})", flush=True)
                time.sleep(15)
                continue
            if over and end is None:
                raise Colab(f"stopped at {over}")
        if not end["ok"]:
            raise Colab(f"{end['phase']}: {end['why']}")
        if trouble:
            raise Colab("; ".join(trouble))
    finally:
        log.close()
        if not isinstance(sys.exc_info()[1], SystemExit):   # told to stop: the machine first, no time for logs
            with contextlib.suppress(Colab):   # ComfyUI's own log: worth having most when something went wrong
                call(["download", "-s", m.name, f"{ROOT}/out/comfy.log", str(out / "comfy.log")], 120)


# ---------------------------------------------------------------- imagegen.py colab usage | stop

def command(what):
    try:
        show_usage("now")
        print(f"colab today: {used_today():.2f} of {DAY_UNITS} units used by our batches")
        rows = sessions()
        for n, e, card in rows:
            print(f"  {n}  {card}  {e}")
        if what == "stop":
            for n, e, _ in rows:
                if n.startswith(PREFIX):
                    m = Machine(card)
                    m.name, m.endpoint, m.began, m.maybe = n, e, time.time(), True
                    m.stop()
    except Colab as e:
        sys.exit(f"imagegen: {e}")
