#!/usr/bin/env python3
"""
Reblog Bot — the point-and-click version.

Connect one or more Tumblr accounts, paste the link to a post, pick how many
reblogs and how often, press Go. The chosen blogs take turns reblogging it.

Start it with "Start Reblog Bot (Mac/Windows)" or:  python3 app.py
"""

import hashlib
import json
import os
import subprocess
import sys
import threading
import urllib.parse
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reblog_bot as rb  # noqa: E402

PORT = 8765
ADDRESS = f"http://localhost:{PORT}"
CALLBACK = f"{ADDRESS}/callback"
ALLOWED_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}

lock = threading.Lock()
pending_oauth = {}          # request token -> secret, while someone is on Tumblr's Allow page
accounts_info = {}          # account id -> {"name", "blogs", "error"}
job = {"running": False}
stop_event = threading.Event()


# --------------------------------------------------------------------------- #
#  Settings file
# --------------------------------------------------------------------------- #

def read_cfg():
    cfg = {}
    if os.path.exists(rb.CONFIG_PATH):
        try:
            with open(rb.CONFIG_PATH) as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            cfg = {}
    # Older versions stored a single account at the top level.
    if cfg.get("oauth_token") and not cfg.get("accounts"):
        cfg["accounts"] = [{"oauth_token": cfg["oauth_token"], "oauth_token_secret": cfg["oauth_token_secret"]}]
    cfg.pop("oauth_token", None)
    cfg.pop("oauth_token_secret", None)
    cfg.setdefault("accounts", [])
    return cfg


def write_cfg(cfg):
    rb.save_config({k: v for k, v in cfg.items() if v is not None})


def acct_id(acct):
    return hashlib.sha1(acct["oauth_token"].encode()).hexdigest()[:10]


def client_for(cfg, acct):
    return rb.Tumblr({"consumer_key": cfg["consumer_key"], "consumer_secret": cfg["consumer_secret"],
                      "oauth_token": acct["oauth_token"], "oauth_token_secret": acct["oauth_token_secret"]})


def load_account(cfg, acct):
    """Ask Tumblr who this account is and which blogs it has."""
    aid = acct_id(acct)
    try:
        user = client_for(cfg, acct).user_info().get("user", {})
        info = {"name": user.get("name") or acct.get("name") or "?",
                "blogs": [b["name"] for b in user.get("blogs", [])], "error": ""}
    except rb.TumblrError as e:
        info = {"name": acct.get("name") or "?", "blogs": [],
                "error": "Tumblr no longer accepts this account's login. Remove it and add it again."
                if e.status in (401, 403) else f"Couldn't check this account: {e}"}
    except OSError as e:
        info = {"name": acct.get("name") or "?", "blogs": [],
                "error": f"Couldn't reach Tumblr. Are you online? ({getattr(e, 'reason', e)})"}
    with lock:
        accounts_info[aid] = info
    return info


def check_accounts():
    cfg = read_cfg()
    if not (cfg.get("consumer_key") and cfg.get("consumer_secret")):
        return
    for acct in cfg["accounts"]:
        load_account(cfg, acct)


# --------------------------------------------------------------------------- #
#  Keeping the computer awake while a schedule runs
# --------------------------------------------------------------------------- #

class KeepAwake:
    def __init__(self):
        self.proc = None

    def __enter__(self):
        try:
            if sys.platform == "darwin":
                self.proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
            elif os.name == "nt":
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
        except Exception:
            pass
        return self

    def __exit__(self, *exc):
        try:
            if self.proc:
                self.proc.terminate()
            elif os.name == "nt":
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
#  The reblog job
# --------------------------------------------------------------------------- #

def job_log(msg):
    line = {"time": datetime.now().strftime("%H:%M"), "msg": msg}
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)
    with lock:
        job.setdefault("log", []).append(line)
        job["log"] = job["log"][-300:]


def run_job(targets, post_id, reblog_key, count, interval, start_delay, comment, tags):
    def progress(done, nxt):
        with lock:
            job["done"] = done
            job["next_at"] = nxt.isoformat(timespec="seconds") if nxt else None

    with KeepAwake():
        try:
            done = rb.reblog_loop(None, None, post_id, reblog_key, count, interval,
                                  comment=comment, tags=tags, start_delay=start_delay,
                                  stop=stop_event, log=job_log, on_progress=progress, targets=targets)
            if stop_event.is_set() and done < count:
                job_log(f"Stopped. {done} of {count} reblogs were posted.")
            else:
                job_log(f"All done! {done} reblogs posted. 🎉")
        except Exception as e:  # show anything unexpected on the page instead of dying silently
            job_log(f"Stopped because of a problem: {e}")
            with lock:
                job["error"] = str(e)
        finally:
            with lock:
                job["running"] = False
                job["next_at"] = None
                job["finished_at"] = datetime.now().isoformat(timespec="seconds")


def start_job(data):
    if job.get("running"):
        raise ValueError("A schedule is already running. Stop it first.")
    cfg = read_cfg()
    by_id = {acct_id(a): a for a in cfg["accounts"]}
    if not by_id:
        raise ValueError("Connect at least one Tumblr account first (step 1).")

    # Which blogs reblog: a list of "accountid:blogname".
    targets, names = [], []
    for item in data.get("targets") or []:
        aid, _, blog = str(item).partition(":")
        if aid in by_id and blog:
            targets.append((client_for(cfg, by_id[aid]), blog))
            names.append(blog)
    if not targets:
        raise ValueError("Tick at least one blog that should do the reblogging.")

    post_url = (data.get("post_url") or "").strip()
    if not post_url:
        raise ValueError("Paste the link to the post.")
    src_blog, post_id = rb.parse_post_url(post_url, default_blog=None) if not post_url.isdigit() else (None, None)
    if not post_id:
        raise ValueError("Paste the full link to the post, not just its number.")

    try:
        count = int(data.get("count"))
        every = float(data.get("every"))
    except (TypeError, ValueError):
        raise ValueError("Fill in how many reblogs and how often, using numbers.")
    if not 1 <= count <= 1000:
        raise ValueError("Number of reblogs must be between 1 and 1000.")
    interval = int(every * (3600 if data.get("unit") == "hours" else 60))
    if interval < rb.MIN_INTERVAL_SECONDS:
        raise ValueError("The gap between reblogs has to be at least 1 minute.")

    start_delay = 0
    if data.get("start_mode") == "later":
        try:
            start_delay = int(float(data.get("start_after") or 0) * 60)
        except ValueError:
            raise ValueError("'Start after' should be a number of minutes.")

    tags = ",".join(t.strip().lstrip("#") for t in (data.get("tags") or "").split(",") if t.strip()) or None
    comment = (data.get("comment") or "").strip() or None

    try:
        post = targets[0][0].get_post(src_blog, post_id)
    except LookupError:
        raise ValueError("Couldn't find that post. Check the link, and that the post isn't private.")
    except rb.TumblrError as e:
        if e.status == 404:
            raise ValueError("Couldn't find that post. Check the link, and that the post isn't private.")
        raise ValueError(f"Tumblr said: {e}")

    label = (post.get("summary") or post.get("slug") or f"post {post_id}").replace("\n", " ")[:80]
    cfg["last_form"] = {k: data.get(k) for k in
                        ("post_url", "count", "every", "unit", "start_mode", "start_after", "tags", "comment", "targets")}
    write_cfg(cfg)

    stop_event.clear()
    with lock:
        job.clear()
        job.update(running=True, done=0, total=count, interval=interval, post_label=label,
                   post_url=post_url, log=[], error=None, next_at=None,
                   started_at=datetime.now().isoformat(timespec="seconds"))
    who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] + " taking turns"
    job_log(f"Starting: {count} reblogs of “{label}” from {src_blog}, every {rb.human(interval)} — by {who}.")
    threading.Thread(target=run_job, daemon=True,
                     args=(targets, post_id, post["reblog_key"], count, interval, start_delay, comment, tags)).start()


def state():
    cfg = read_cfg()
    with lock:
        j = json.loads(json.dumps(job))
        info = dict(accounts_info)
    accounts = []
    for a in cfg["accounts"]:
        aid = acct_id(a)
        i = info.get(aid, {"name": a.get("name", "…"), "blogs": [], "error": "", "loading": True})
        accounts.append({"id": aid, **i})
    return {
        "has_keys": bool(cfg.get("consumer_key") and cfg.get("consumer_secret")),
        "accounts": accounts,
        "last_form": cfg.get("last_form", {}),
        "job": j,
        "callback": CALLBACK,
        "website": ADDRESS,
    }


# --------------------------------------------------------------------------- #
#  Web server
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (
            json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, where):
        self.send_response(303)
        self.send_header("Location", where)
        self.end_headers()

    def _host_ok(self):
        # Only answer pages loaded from this computer (blocks other websites poking at it).
        if self.headers.get("Host", "") not in ALLOWED_HOSTS:
            self._send(403, {"error": "forbidden"})
            return False
        return True

    def do_GET(self):
        if not self._host_ok():
            return
        url = urllib.parse.urlparse(self.path)
        if url.path == "/":
            self._send(200, PAGE, "text/html")
        elif url.path == "/api/state":
            self._send(200, state())
        elif url.path == "/callback":
            self._callback(dict(urllib.parse.parse_qsl(url.query)))
        else:
            self._send(404, {"error": "not found"})

    def _callback(self, q):
        token, verifier = q.get("oauth_token"), q.get("oauth_verifier")
        secret = pending_oauth.pop(token, None) if token else None
        if not verifier or secret is None:
            return self._send(400, message_page(
                "That didn't work", "Tumblr didn't send the approval back. Go back and try again."), "text/html")
        cfg = read_cfg()
        try:
            at, at_secret = rb.access_token(cfg["consumer_key"], cfg["consumer_secret"], token, secret, verifier)
        except (rb.TumblrError, OSError, KeyError) as e:
            return self._send(400, message_page("That didn't work", f"Tumblr said: {e}"), "text/html")
        new = {"oauth_token": at, "oauth_token_secret": at_secret}
        info = load_account(cfg, new)
        new["name"] = info["name"]
        # Same Tumblr user connected again: replace instead of listing it twice.
        cfg["accounts"] = [a for a in cfg["accounts"] if a.get("name") != new["name"] or new["name"] == "?"]
        cfg["accounts"].append(new)
        write_cfg(cfg)
        self._redirect(f"/?added={urllib.parse.quote(info['name'])}")

    def do_POST(self):
        if not self._host_ok():
            return
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._send(415, {"error": "JSON only"})
        try:
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "Bad request"})
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/connect":
                cfg = read_cfg()
                ck = (data.get("consumer_key") or "").strip()
                cs = (data.get("consumer_secret") or "").strip()
                if ck or cs:
                    if not (ck and cs):
                        raise ValueError("Paste both keys: the OAuth Consumer Key and the Secret Key.")
                else:
                    ck, cs = cfg.get("consumer_key"), cfg.get("consumer_secret")
                    if not (ck and cs):
                        raise ValueError("Paste your two keys first.")
                try:
                    tok, secret, url = rb.request_token(ck, cs, CALLBACK)
                except rb.TumblrError:
                    raise ValueError("Tumblr didn't accept those keys. Check you copied the "
                                     "OAuth Consumer Key and the Secret Key (no extra spaces).")
                pending_oauth[tok] = secret
                cfg.update(consumer_key=ck, consumer_secret=cs)
                write_cfg(cfg)
                self._send(200, {"authorize_url": url})
            elif path == "/api/remove_account":
                if job.get("running"):
                    raise ValueError("Stop the running schedule first.")
                cfg = read_cfg()
                cfg["accounts"] = [a for a in cfg["accounts"] if acct_id(a) != data.get("id")]
                write_cfg(cfg)
                self._send(200, state())
            elif path == "/api/forget_keys":
                if job.get("running"):
                    raise ValueError("Stop the running schedule first.")
                write_cfg({})
                accounts_info.clear()
                self._send(200, state())
            elif path == "/api/start":
                start_job(data)
                self._send(200, state())
            elif path == "/api/stop":
                if job.get("running"):
                    stop_event.set()
                    job_log("Stopping…")
                self._send(200, state())
            else:
                self._send(404, {"error": "not found"})
        except ValueError as e:
            self._send(400, {"error": str(e)})
        except OSError as e:
            self._send(502, {"error": f"Couldn't reach Tumblr. Are you online? ({getattr(e, 'reason', e)})"})


def message_page(title, text):
    return (f"<!doctype html><meta charset=utf-8><title>{title}</title>"
            "<body style='font-family:system-ui;background:#fff5f8;color:#4a2a3a;padding:3rem;text-align:center'>"
            f"<h1>{title}</h1><p>{text}</p><p><a href='/'>Back to Reblog Bot</a></p>")


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Reblog Bot</title>
<style>
  :root{--pink:#e0608a;--pink-d:#c4466f;--soft:#fff5f8;--line:#f3d3df;--ink:#3f2533;--muted:#8a6474;--ok:#2f8a5b;--bad:#c0392b}
  *{box-sizing:border-box}
  body{margin:0;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--soft);color:var(--ink)}
  main{max-width:640px;margin:0 auto;padding:28px 18px 60px}
  h1{font-size:1.9rem;margin:0 0 4px}
  .sub{color:var(--muted);margin:0 0 22px}
  .card{background:#fff;border:1px solid var(--line);border-radius:16px;padding:20px 22px;margin-bottom:18px;box-shadow:0 2px 10px #e0608a12}
  .card h2{font-size:1.15rem;margin:0 0 12px;display:flex;align-items:center;gap:10px}
  .num{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%;background:var(--pink);color:#fff;font-size:.95rem;flex:none}
  .done .num{background:var(--ok)}
  label{display:block;font-weight:600;margin:14px 0 6px}
  .hint{font-weight:400;color:var(--muted);font-size:.9rem}
  input,select,textarea{width:100%;font:inherit;padding:11px 12px;border:1.5px solid var(--line);border-radius:10px;background:#fff;color:var(--ink)}
  input:focus,select:focus,textarea:focus{outline:none;border-color:var(--pink)}
  .row{display:flex;gap:10px}.row>*{flex:1}
  button{font:inherit;font-weight:700;border:0;border-radius:12px;padding:13px 20px;cursor:pointer}
  .go{background:var(--pink);color:#fff;width:100%;font-size:1.15rem;margin-top:18px}
  .go:hover{background:var(--pink-d)}
  .add{background:var(--soft);color:var(--pink-d);border:2px dashed var(--line);width:100%;margin-top:12px}
  .ghost{background:transparent;color:var(--pink-d);padding:6px 0;font-weight:600}
  .stop{background:#fff;color:var(--bad);border:2px solid var(--bad);width:100%;margin-top:14px}
  button:disabled{opacity:.5;cursor:default}
  .err{background:#fdecea;color:var(--bad);border-radius:10px;padding:10px 12px;margin-top:12px;display:none}
  .good{background:#e9f6ef;color:var(--ok);border-radius:10px;padding:10px 12px;margin-bottom:12px;font-weight:600}
  ol.steps{padding-left:20px;margin:6px 0}
  ol.steps li{margin-bottom:10px}
  .copy{display:flex;gap:6px;align-items:center;margin:4px 0}
  .copy code{flex:1;background:var(--soft);border:1px dashed var(--line);border-radius:8px;padding:6px 9px;font-size:.9rem;word-break:break-all}
  .copy button{padding:6px 10px;font-size:.85rem;background:var(--soft);color:var(--pink-d);border:1px solid var(--line)}
  a{color:var(--pink-d)}
  .acct{border:1px solid var(--line);border-radius:12px;padding:10px 14px;margin-top:10px;display:flex;justify-content:space-between;align-items:center;gap:10px}
  .acct b{display:block}.acct .x{background:none;color:var(--muted);font-weight:600;padding:4px 8px;font-size:.9rem}
  .acct .bad{color:var(--bad);font-size:.9rem}
  .tip{background:var(--soft);border-radius:10px;padding:10px 12px;font-size:.92rem;margin-top:12px}
  .blogs label{display:flex;align-items:center;gap:10px;font-weight:500;margin:6px 0;padding:8px 12px;border:1px solid var(--line);border-radius:10px;cursor:pointer}
  .blogs input{width:20px;height:20px;accent-color:var(--pink);flex:none}
  .blogs .who{color:var(--muted);font-size:.85rem;margin-left:auto}
  .bar{height:14px;background:var(--soft);border-radius:99px;overflow:hidden;border:1px solid var(--line)}
  .bar>div{height:100%;background:var(--pink);width:0;transition:width .4s}
  .big{font-size:1.25rem;font-weight:700;margin:10px 0 2px}
  .log{max-height:240px;overflow:auto;background:var(--soft);border-radius:10px;padding:8px 12px;margin-top:14px;font-size:.92rem}
  .log div{padding:2px 0}.log span{color:var(--muted);margin-right:8px}
  .warn{background:#fff8e6;border:1px solid #f3dfa8;border-radius:10px;padding:10px 12px;font-size:.92rem;margin-top:14px}
  details summary{cursor:pointer;color:var(--pink-d);font-weight:600;margin-top:14px}
  .hidden{display:none!important}
</style></head>
<body><main>
  <h1>🔁 Reblog Bot</h1>
  <p class="sub">Have your Tumblr accounts reblog a post on a timer.</p>

  <!-- STEP 1 -->
  <section class="card" id="connectCard">
    <h2><span class="num">1</span> Tumblr accounts that will reblog</h2>
    <div class="good hidden" id="addedMsg"></div>

    <div id="needKeys" class="hidden">
      <p>Tumblr makes everyone do this once. It takes about 2 minutes, and you never have to do it again.</p>
      <ol class="steps">
        <li><a href="https://www.tumblr.com/oauth/apps" target="_blank" rel="noopener"><b>Open Tumblr's “Register application” page</b></a> (log in if asked), and click <b>Register application</b>.</li>
        <li>Fill in the form. Use the copy buttons for the two web addresses:
          <div><b>Application name:</b> anything, e.g. <i>My reblog bot</i></div>
          <div><b>Application website:</b></div>
          <div class="copy"><code id="cWebsite"></code><button data-copy="cWebsite">Copy</button></div>
          <div class="hint">If Tumblr won't accept that, put your blog's address instead, e.g. https://yourblog.tumblr.com</div>
          <div><b>Application description:</b> anything, e.g. <i>Reblogs posts on a timer</i></div>
          <div><b>Administrative contact email:</b> your email</div>
          <div><b>Default callback URL:</b></div>
          <div class="copy"><code id="cCallback"></code><button data-copy="cCallback">Copy</button></div>
          <div class="hint">Leave everything else empty. Tick the “I'm not a robot” box and click <b>Register</b>.</div>
        </li>
        <li>Tumblr now shows your new app with an <b>OAuth Consumer Key</b> and a <b>Secret Key</b> (click “Show secret key”). Copy them into the boxes below:</li>
      </ol>
      <label for="ck">OAuth Consumer Key</label>
      <input id="ck" autocomplete="off" spellcheck="false">
      <label for="cs">Secret Key</label>
      <input id="cs" autocomplete="off" spellcheck="false">
      <button class="go" id="connectKeys">Save keys & add the first account</button>
      <p class="hint">Tumblr then asks you to log in and click <b>Allow</b>. Log in as the account that should do the reblogging.</p>
    </div>

    <div id="haveKeys" class="hidden">
      <div id="acctList"></div>
      <p class="hint hidden" id="noAccts">No accounts added yet.</p>
      <button class="add" id="addAcct">+ Add a Tumblr account</button>
      <div class="tip"><b>How to add another account:</b> Tumblr adds whichever account is logged in.
        <ol class="steps" style="margin-top:6px">
          <li>On <a href="https://www.tumblr.com" target="_blank" rel="noopener">tumblr.com</a>, <b>log out</b> (Settings ⚙ → Log out).</li>
          <li>Come back here, click <b>+ Add a Tumblr account</b>, log in as the other account, and click <b>Allow</b>.</li>
        </ol>
        Repeat for each account. Already-added accounts stay connected after you log out.</div>
      <button class="ghost" id="forget">Start over (forget everything)</button>
    </div>
    <div class="err" id="connectErr"></div>
  </section>

  <!-- STEP 2 -->
  <section class="card" id="formCard">
    <h2><span class="num">2</span> Choose your reblogs</h2>
    <label for="post">Link to the post <span class="hint">(on the post, click ··· or the share arrow, then “Copy link”)</span></label>
    <input id="post" placeholder="https://www.tumblr.com/yourblog/123456789…" spellcheck="false">

    <label>Which blogs should reblog it? <span class="hint">(they take turns)</span></label>
    <div class="blogs" id="blogs"><p class="hint">Add an account in step 1 first.</p></div>

    <label for="count">How many reblogs in total?</label>
    <input id="count" type="number" min="1" max="1000" value="5">

    <label>How often?</label>
    <div class="row">
      <input id="every" type="number" min="1" step="any" value="5" aria-label="every">
      <select id="unit" aria-label="unit"><option value="minutes">minutes</option><option value="hours">hours</option></select>
    </div>

    <label for="startMode">When should the first one go out?</label>
    <div class="row">
      <select id="startMode"><option value="now">Right away</option><option value="later">After a wait…</option></select>
      <div class="row hidden" id="laterBox" style="align-items:center"><input id="startAfter" type="number" min="1" value="30"><span style="flex:0">minutes</span></div>
    </div>

    <details>
      <summary>Add tags or a comment (optional)</summary>
      <label for="tags">Tags <span class="hint">(separate with commas)</span></label>
      <input id="tags" placeholder="art, oc">
      <label for="comment">Comment added to each reblog</label>
      <textarea id="comment" rows="2" placeholder="omg look at this 💕"></textarea>
    </details>

    <p class="hint" id="preview" style="margin-top:14px"></p>
    <button class="go" id="go">Go!</button>
    <div class="err" id="formErr"></div>
  </section>

  <!-- STEP 3 -->
  <section class="card hidden" id="statusCard">
    <h2><span class="num">3</span> <span id="statusTitle">Reblogging…</span></h2>
    <div class="bar"><div id="barFill"></div></div>
    <div class="big" id="statusBig"></div>
    <div class="hint" id="statusSmall"></div>
    <button class="stop" id="stop">Stop</button>
    <div class="warn" id="keepOpen">Keep this computer on and leave the <b>Reblog Bot window</b> (the Terminal text window) open until it's finished. You can close this browser tab, though. To check on it, go to <b>localhost:8765</b> in your browser.</div>
    <div class="log" id="log"></div>
  </section>
</main>
<script>
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[<&>"]/g, c => ({"<":"&lt;","&":"&amp;",">":"&gt;",'"':"&quot;"}[c]));
let S = null, formFilled = false, blogsKey = "", checked = null;

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} :
    {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await r.json().catch(() => ({error: "Reblog Bot isn't responding. Is its window still open?"}));
  if (!r.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}
function showErr(el, msg) { el.textContent = msg || ""; el.style.display = msg ? "block" : "none"; }
function fmtTime(iso) { return new Date(iso).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"}); }
function fmtDur(sec) {
  const h = Math.floor(sec / 3600), m = Math.round(sec % 3600 / 60);
  return [h ? h + (h == 1 ? " hour" : " hours") : "", m ? m + (m == 1 ? " minute" : " minutes") : ""].filter(Boolean).join(" ") || "under a minute";
}
function selectedTargets() { return [...document.querySelectorAll("#blogs input:checked")].map(i => i.value); }

function renderBlogs() {
  const items = [];
  for (const a of S.accounts) for (const b of a.blogs) items.push({v: a.id + ":" + b, b, who: a.name});
  const key = JSON.stringify(items);
  if (key === blogsKey) return;
  const prev = blogsKey ? selectedTargets() : (S.last_form.targets || null);
  blogsKey = key;
  if (!items.length) { $("blogs").innerHTML = '<p class="hint">Add an account in step 1 first.</p>'; return; }
  $("blogs").innerHTML = items.map(i =>
    `<label><input type="checkbox" value="${esc(i.v)}" ${!prev || prev.includes(i.v) ? "checked" : ""}> ${esc(i.b)}<span class="who">${esc(i.who)}</span></label>`).join("");
  document.querySelectorAll("#blogs input").forEach(i => i.onchange = preview);
  preview();
}

function render() {
  if (!S) return;
  $("cWebsite").textContent = S.website; $("cCallback").textContent = S.callback;
  $("needKeys").classList.toggle("hidden", S.has_keys);
  $("haveKeys").classList.toggle("hidden", !S.has_keys);
  const ok = S.accounts.filter(a => a.blogs.length);
  $("connectCard").classList.toggle("done", ok.length > 0);
  $("noAccts").classList.toggle("hidden", S.accounts.length > 0);
  $("addAcct").textContent = S.accounts.length ? "+ Add another Tumblr account" : "+ Add a Tumblr account";
  $("acctList").innerHTML = S.accounts.map(a => `<div class="acct"><div><b>✓ ${esc(a.name)}</b>
      ${a.error ? `<span class="bad">${esc(a.error)}</span>` : `<span class="hint">${a.loading ? "checking…" : esc(a.blogs.join(", "))}</span>`}</div>
      <button class="x" data-rm="${a.id}">Remove</button></div>`).join("");
  document.querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => {
    if (!confirm("Remove this account from Reblog Bot?")) return;
    try { S = await api("/api/remove_account", {id: b.dataset.rm}); render(); } catch (e) { showErr($("connectErr"), e.message); }
  });
  renderBlogs();
  if (!formFilled && S.last_form) {
    const f = S.last_form;
    for (const [id, k] of [["post","post_url"],["count","count"],["every","every"],["unit","unit"],["startMode","start_mode"],["startAfter","start_after"],["tags","tags"],["comment","comment"]])
      if (f[k] != null && f[k] !== "") $(id).value = f[k];
    formFilled = true; $("laterBox").classList.toggle("hidden", $("startMode").value !== "later"); preview();
  }
  const j = S.job || {};
  const busy = !!j.running;
  $("formCard").classList.toggle("hidden", busy);
  if ($("go").textContent !== "Checking the post…") {
    $("go").disabled = !ok.length;
    $("go").textContent = ok.length ? "Go!" : "Add a Tumblr account first (step 1)";
  }
  $("statusCard").classList.toggle("hidden", !j.started_at);
  if (j.started_at) {
    const pct = j.total ? Math.round(100 * j.done / j.total) : 0;
    $("barFill").style.width = pct + "%";
    $("statusTitle").textContent = busy ? "Reblogging…" : (j.error ? "Stopped" : (j.done >= j.total ? "All done! 🎉" : "Stopped"));
    $("statusBig").textContent = `${j.done} of ${j.total} reblogs posted`;
    $("statusSmall").textContent = busy
      ? (j.next_at ? `Next one at ${fmtTime(j.next_at)} · “${j.post_label}”` : "Posting now…")
      : (j.error ? j.error : "Fill in step 2 again to start a new one.");
    $("stop").classList.toggle("hidden", !busy);
    $("keepOpen").classList.toggle("hidden", !busy);
    $("log").innerHTML = (j.log || []).slice().reverse().map(l => `<div><span>${l.time}</span>${esc(l.msg)}</div>`).join("");
  }
}

function preview() {
  const n = +$("count").value, every = +$("every").value * ($("unit").value === "hours" ? 3600 : 60);
  const wait = $("startMode").value === "later" ? +$("startAfter").value * 60 : 0;
  const t = selectedTargets().map(v => v.split(":").slice(1).join(":"));
  if (!(n >= 1) || !(every > 0) || !t.length) { $("preview").textContent = ""; return; }
  const end = new Date(Date.now() + (wait + every * (n - 1)) * 1000);
  const who = t.length === 1 ? `by ${t[0]}` : `${t.slice(0, -1).join(", ")} and ${t[t.length - 1]} taking turns`;
  $("preview").textContent = n === 1
    ? `1 reblog ${who}${wait ? ", at " + fmtTime(end) : ", right away"}.`
    : `${n} reblogs, one every ${fmtDur(every)}, ${who}. The last one goes out around ${end.toLocaleString([], {weekday: "short", hour: "numeric", minute: "2-digit"})}.`;
}

async function refresh() { try { S = await api("/api/state"); render(); } catch (e) {} }

async function connect(body) {
  showErr($("connectErr"), "");
  try { const r = await api("/api/connect", body); location.href = r.authorize_url; }
  catch (e) { showErr($("connectErr"), e.message); }
}
$("connectKeys").onclick = () => connect({consumer_key: $("ck").value, consumer_secret: $("cs").value});
$("addAcct").onclick = () => connect({});
$("forget").onclick = async () => {
  if (!confirm("Forget your keys and every connected account, and set up from scratch?")) return;
  try { S = await api("/api/forget_keys", {}); blogsKey = ""; render(); } catch (e) { showErr($("connectErr"), e.message); }
};
$("startMode").onchange = () => { $("laterBox").classList.toggle("hidden", $("startMode").value !== "later"); preview(); };
for (const id of ["count", "every", "unit", "startAfter"]) $(id).oninput = preview;
document.querySelectorAll("[data-copy]").forEach(b => b.onclick = async () => {
  await navigator.clipboard.writeText($(b.dataset.copy).textContent); b.textContent = "Copied ✓";
  setTimeout(() => b.textContent = "Copy", 1500);
});
$("go").onclick = async () => {
  showErr($("formErr"), ""); $("go").disabled = true; $("go").textContent = "Checking the post…";
  try {
    S = await api("/api/start", {
      post_url: $("post").value, count: $("count").value, every: $("every").value, unit: $("unit").value,
      start_mode: $("startMode").value, start_after: $("startAfter").value,
      tags: $("tags").value, comment: $("comment").value, targets: selectedTargets()});
  } catch (e) { showErr($("formErr"), e.message); }
  $("go").textContent = "Go!"; render();
};
$("stop").onclick = async () => {
  if (confirm("Stop the remaining reblogs?")) { S = await api("/api/stop", {}); render(); }
};
const added = new URLSearchParams(location.search).get("added");
if (added) { $("addedMsg").textContent = `✓ Added ${added}. To add another account, log out of Tumblr first (see below).`; $("addedMsg").classList.remove("hidden"); }
if (location.search) history.replaceState(null, "", "/");
refresh(); preview(); setInterval(refresh, 3000);
</script>
</body></html>
"""


def already_running():
    import urllib.request
    try:
        with urllib.request.urlopen(f"{ADDRESS}/api/state", timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def main():
    no_browser = "--no-browser" in sys.argv
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        if already_running():
            print("Reblog Bot is already running — opening it in your browser.")
            if not no_browser:
                webbrowser.open(ADDRESS)
            return
        print(f"Couldn't start: something else on this computer is using port {PORT}.")
        input("Press Enter to close.")
        return

    print("=" * 60)
    print("  Reblog Bot is running.")
    print(f"  It should open in your browser. If not, go to: {ADDRESS}")
    print("  KEEP THIS WINDOW OPEN while your reblogs are scheduled.")
    print("  Closing this window stops the bot.")
    print("=" * 60, flush=True)
    threading.Thread(target=check_accounts, daemon=True).start()
    if not no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(ADDRESS)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye!")


if __name__ == "__main__":
    main()
