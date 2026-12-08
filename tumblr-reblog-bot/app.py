#!/usr/bin/env python3
"""
Reblog Bot — the point-and-click version.

Double-click "Start Reblog Bot" (Mac or Windows) and this opens a page in your
web browser with boxes to fill in and a Go button. Nothing to install besides Python.
"""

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
pending_oauth = {}          # request token -> secret, while you're on Tumblr's Allow page
session = {"blogs": [], "connected": False, "connect_error": ""}
job = {"running": False}
stop_event = threading.Event()


# --------------------------------------------------------------------------- #
#  Settings file
# --------------------------------------------------------------------------- #

def read_cfg():
    if os.path.exists(rb.CONFIG_PATH):
        try:
            with open(rb.CONFIG_PATH) as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    return {}


def update_cfg(**changes):
    cfg = read_cfg()
    cfg.update(changes)
    for k in [k for k, v in cfg.items() if v is None]:
        del cfg[k]
    rb.save_config(cfg)
    return cfg


def has_tokens(cfg):
    return all(cfg.get(k) for k in ("consumer_key", "consumer_secret", "oauth_token", "oauth_token_secret"))


def check_connection():
    cfg = read_cfg()
    if not has_tokens(cfg):
        session.update(connected=False, blogs=[])
        return
    try:
        blogs = rb.blogs_of(cfg)
        session.update(connected=True, blogs=blogs, connect_error="")
        if blogs and cfg.get("blog") not in blogs:
            update_cfg(blog=blogs[0])
    except rb.TumblrError as e:
        session.update(connected=False, blogs=[],
                       connect_error="Tumblr didn't accept your saved login. Please connect again."
                       if e.status in (401, 403) else f"Couldn't check your Tumblr login: {e}")
    except OSError as e:
        session.update(connected=False, blogs=[],
                       connect_error=f"Couldn't reach Tumblr. Are you online? ({getattr(e, 'reason', e)})")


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
        job["log"] = job["log"][-200:]


def run_job(cfg, to_blog, post_id, reblog_key, count, interval, start_delay, comment, tags):
    def progress(done, nxt):
        with lock:
            job["done"] = done
            job["next_at"] = nxt.isoformat(timespec="seconds") if nxt else None

    with KeepAwake():
        try:
            done = rb.reblog_loop(rb.Tumblr(cfg), to_blog, post_id, reblog_key, count, interval,
                                  comment=comment, tags=tags, start_delay=start_delay,
                                  stop=stop_event, log=job_log, on_progress=progress)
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
    if not has_tokens(cfg) or not session["connected"]:
        raise ValueError("Connect your Tumblr account first (step 1).")

    to_blog = (data.get("blog") or cfg.get("blog") or "").strip()
    if not to_blog:
        raise ValueError("Pick which of your blogs the reblogs should go to.")
    post_url = (data.get("post_url") or "").strip()
    if not post_url:
        raise ValueError("Paste the link to your post.")
    src_blog, post_id = rb.parse_post_url(post_url, default_blog=to_blog)

    try:
        count = int(data.get("count"))
        every = float(data.get("every"))
    except (TypeError, ValueError):
        raise ValueError("Fill in how many reblogs and how often, using numbers.")
    if not 1 <= count <= 1000:
        raise ValueError("Number of reblogs must be between 1 and 1000.")
    unit = 3600 if data.get("unit") == "hours" else 60
    interval = int(every * unit)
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
        post = rb.Tumblr(cfg).get_post(src_blog, post_id)
    except LookupError:
        raise ValueError("Couldn't find that post. Check the link, and that the post isn't private.")
    except rb.TumblrError as e:
        if e.status == 404:
            raise ValueError("Couldn't find that post. Check the link, and that the post isn't private.")
        raise ValueError(f"Tumblr said: {e}")

    label = (post.get("summary") or post.get("slug") or f"post {post_id}").replace("\n", " ")[:80]
    update_cfg(blog=to_blog, last_form={k: data.get(k) for k in
               ("post_url", "count", "every", "unit", "start_mode", "start_after", "tags", "comment")})

    stop_event.clear()
    with lock:
        job.clear()
        job.update(running=True, done=0, total=count, interval=interval, blog=to_blog,
                   post_label=label, post_url=post_url, log=[], error=None, next_at=None,
                   started_at=datetime.now().isoformat(timespec="seconds"))
    job_log(f"Starting: {count} reblogs of “{label}” to {to_blog}, every {rb.human(interval)}.")
    threading.Thread(target=run_job, daemon=True,
                     args=(cfg, to_blog, post_id, post["reblog_key"], count, interval,
                           start_delay, comment, tags)).start()


def state():
    cfg = read_cfg()
    with lock:
        j = json.loads(json.dumps(job))
    return {
        "has_keys": bool(cfg.get("consumer_key") and cfg.get("consumer_secret")),
        "connected": session["connected"],
        "connect_error": session["connect_error"],
        "blogs": session["blogs"],
        "blog": cfg.get("blog", ""),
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
                "That didn't work", "Tumblr didn't send the approval back. Go back and click Connect again."), "text/html")
        cfg = read_cfg()
        try:
            at, at_secret = rb.access_token(cfg["consumer_key"], cfg["consumer_secret"], token, secret, verifier)
        except (rb.TumblrError, OSError, KeyError) as e:
            return self._send(400, message_page("That didn't work", f"Tumblr said: {e}"), "text/html")
        update_cfg(oauth_token=at, oauth_token_secret=at_secret)
        check_connection()
        self._redirect("/?connected=1")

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
                ck = (data.get("consumer_key") or "").strip()
                cs = (data.get("consumer_secret") or "").strip()
                cfg = read_cfg()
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
                update_cfg(consumer_key=ck, consumer_secret=cs)
                self._send(200, {"authorize_url": url})
            elif path == "/api/forget_keys":
                if job.get("running"):
                    raise ValueError("Stop the running schedule first.")
                update_cfg(consumer_key=None, consumer_secret=None, oauth_token=None, oauth_token_secret=None)
                session.update(connected=False, blogs=[], connect_error="")
                self._send(200, state())
            elif path == "/api/blog":
                update_cfg(blog=(data.get("blog") or "").strip())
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
  .num{display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%;background:var(--pink);color:#fff;font-size:.95rem}
  .done .num{background:var(--ok)}
  label{display:block;font-weight:600;margin:14px 0 6px}
  .hint{font-weight:400;color:var(--muted);font-size:.9rem}
  input,select,textarea{width:100%;font:inherit;padding:11px 12px;border:1.5px solid var(--line);border-radius:10px;background:#fff;color:var(--ink)}
  input:focus,select:focus,textarea:focus{outline:none;border-color:var(--pink)}
  .row{display:flex;gap:10px}.row>*{flex:1}
  button{font:inherit;font-weight:700;border:0;border-radius:12px;padding:13px 20px;cursor:pointer}
  .go{background:var(--pink);color:#fff;width:100%;font-size:1.15rem;margin-top:18px}
  .go:hover{background:var(--pink-d)}
  .ghost{background:transparent;color:var(--pink-d);padding:6px 0;font-weight:600}
  .stop{background:#fff;color:var(--bad);border:2px solid var(--bad);width:100%;margin-top:14px}
  button:disabled{opacity:.5;cursor:default}
  .err{background:#fdecea;color:var(--bad);border-radius:10px;padding:10px 12px;margin-top:12px;display:none}
  .okmsg{color:var(--ok);font-weight:600}
  ol.steps{padding-left:20px;margin:6px 0}
  ol.steps li{margin-bottom:10px}
  .copy{display:flex;gap:6px;align-items:center;margin:4px 0}
  .copy code{flex:1;background:var(--soft);border:1px dashed var(--line);border-radius:8px;padding:6px 9px;font-size:.9rem;word-break:break-all}
  .copy button{padding:6px 10px;font-size:.85rem;background:var(--soft);color:var(--pink-d);border:1px solid var(--line)}
  a{color:var(--pink-d)}
  .bar{height:14px;background:var(--soft);border-radius:99px;overflow:hidden;border:1px solid var(--line)}
  .bar>div{height:100%;background:var(--pink);width:0;transition:width .4s}
  .big{font-size:1.25rem;font-weight:700;margin:10px 0 2px}
  .log{max-height:220px;overflow:auto;background:var(--soft);border-radius:10px;padding:8px 12px;margin-top:14px;font-size:.92rem}
  .log div{padding:2px 0}.log span{color:var(--muted);margin-right:8px}
  .warn{background:#fff8e6;border:1px solid #f3dfa8;border-radius:10px;padding:10px 12px;font-size:.92rem;margin-top:14px}
  details summary{cursor:pointer;color:var(--pink-d);font-weight:600;margin-top:14px}
  .hidden{display:none!important}
</style></head>
<body><main>
  <h1>🔁 Reblog Bot</h1>
  <p class="sub">Reblog your own post as many times as you like, on a timer.</p>

  <!-- STEP 1 -->
  <section class="card" id="connectCard">
    <h2><span class="num">1</span> Connect your Tumblr</h2>

    <div id="connected" class="hidden">
      <p class="okmsg">✓ Connected to Tumblr</p>
      <label for="blog">Post the reblogs on this blog</label>
      <select id="blog"></select>
      <button class="ghost" id="reconnect">Connect a different account</button>
    </div>

    <div id="needConnect" class="hidden">
      <p>You're nearly there. Click the button, log in to Tumblr if asked, then click <b>Allow</b>.</p>
      <button class="go" id="connectSaved">Connect to Tumblr</button>
      <button class="ghost" id="newKeys">Start over with new keys</button>
    </div>

    <div id="needKeys" class="hidden">
      <p>Tumblr makes everyone do this once. It takes about 2 minutes, and you never have to do it again.</p>
      <ol class="steps">
        <li><a href="https://www.tumblr.com/oauth/apps" target="_blank" rel="noopener"><b>Open Tumblr's “Register application” page</b></a> (log in if asked), and click <b>Register application</b>.</li>
        <li>Fill in the form. Use the copy buttons for the two web addresses:
          <div><b>Application name:</b> anything, e.g. <i>My reblog bot</i></div>
          <div><b>Application website:</b></div>
          <div class="copy"><code id="cWebsite"></code><button data-copy="cWebsite">Copy</button></div>
          <div class="hint">If Tumblr won't accept that, put your blog's address instead, e.g. https://yourblog.tumblr.com</div>
          <div><b>Application description:</b> anything, e.g. <i>Reblogs my own posts</i></div>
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
      <button class="go" id="connectKeys">Connect to Tumblr</button>
      <p class="hint">Next, Tumblr asks you to <b>Allow</b>. You come straight back here afterwards.</p>
    </div>
    <div class="err" id="connectErr"></div>
  </section>

  <!-- STEP 2 -->
  <section class="card" id="formCard">
    <h2><span class="num">2</span> Choose your reblogs</h2>
    <label for="post">Link to your post <span class="hint">(on the post, click ··· or the share arrow, then “Copy link”)</span></label>
    <input id="post" placeholder="https://www.tumblr.com/yourblog/123456789…" spellcheck="false">

    <label for="count">How many reblogs?</label>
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
      <input id="tags" placeholder="art, my art, oc">
      <label for="comment">Comment added to each reblog</label>
      <textarea id="comment" rows="2" placeholder="in case you missed it 💕"></textarea>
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
    <div class="warn" id="keepOpen">Keep this computer on and leave the <b>Reblog Bot window</b> (the black/white text window) open until it's finished. You can close this browser tab, though. To see progress again, double-click “Start Reblog Bot”.</div>
    <div class="log" id="log"></div>
  </section>
</main>
<script>
const $ = id => document.getElementById(id);
let S = null, formFilled = false;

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

function render() {
  if (!S) return;
  $("cWebsite").textContent = S.website; $("cCallback").textContent = S.callback;
  $("connected").classList.toggle("hidden", !S.connected);
  $("needConnect").classList.toggle("hidden", S.connected || !S.has_keys);
  $("needKeys").classList.toggle("hidden", S.connected || S.has_keys);
  $("connectCard").classList.toggle("done", S.connected);
  if (S.connect_error && !S.connected) showErr($("connectErr"), S.connect_error);
  const sel = $("blog");
  if (sel.dataset.v !== JSON.stringify(S.blogs) + S.blog) {
    sel.innerHTML = S.blogs.map(b => `<option>${b.replace(/[<&>"]/g, "")}</option>`).join("");
    sel.value = S.blog; sel.dataset.v = JSON.stringify(S.blogs) + S.blog;
  }
  if (!formFilled && S.last_form) {
    const f = S.last_form;
    for (const [id, k] of [["post","post_url"],["count","count"],["every","every"],["unit","unit"],["startMode","start_mode"],["startAfter","start_after"],["tags","tags"],["comment","comment"]])
      if (f[k] != null && f[k] !== "") $(id).value = f[k];
    formFilled = true; $("laterBox").classList.toggle("hidden", $("startMode").value !== "later"); preview();
  }
  const j = S.job || {};
  const busy = !!j.running;
  $("formCard").classList.toggle("hidden", busy);
  $("go").disabled = !S.connected;
  if ($("go").textContent !== "Checking your post…") $("go").textContent = S.connected ? "Go!" : "Connect your Tumblr first (step 1)";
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
    $("log").innerHTML = (j.log || []).slice().reverse()
      .map(l => `<div><span>${l.time}</span>${l.msg.replace(/[<&>]/g, c => ({"<":"&lt;","&":"&amp;",">":"&gt;"}[c]))}</div>`).join("");
  }
}

function preview() {
  const n = +$("count").value, every = +$("every").value * ($("unit").value === "hours" ? 3600 : 60);
  const wait = $("startMode").value === "later" ? +$("startAfter").value * 60 : 0;
  if (!(n >= 1) || !(every > 0)) { $("preview").textContent = ""; return; }
  const total = wait + every * (n - 1);
  const end = new Date(Date.now() + total * 1000);
  $("preview").textContent = n === 1
    ? `1 reblog${wait ? ", at " + fmtTime(end) : ", right away"}.`
    : `${n} reblogs, one every ${fmtDur(every)}. The last one goes out around ${end.toLocaleString([], {weekday: "short", hour: "numeric", minute: "2-digit"})}.`;
}

async function refresh() { try { S = await api("/api/state"); render(); } catch (e) {} }

async function connect(body) {
  showErr($("connectErr"), "");
  try { const r = await api("/api/connect", body); location.href = r.authorize_url; }
  catch (e) { showErr($("connectErr"), e.message); }
}
$("connectKeys").onclick = () => connect({consumer_key: $("ck").value, consumer_secret: $("cs").value});
$("connectSaved").onclick = () => connect({});
$("newKeys").onclick = $("reconnect").onclick = async () => {
  if (!confirm("Forget the saved Tumblr connection and set it up again?")) return;
  try { S = await api("/api/forget_keys", {}); render(); } catch (e) { showErr($("connectErr"), e.message); }
};
$("blog").onchange = async () => { S = await api("/api/blog", {blog: $("blog").value}); render(); };
$("startMode").onchange = () => { $("laterBox").classList.toggle("hidden", $("startMode").value !== "later"); preview(); };
for (const id of ["count", "every", "unit", "startAfter"]) $(id).oninput = preview;
document.querySelectorAll("[data-copy]").forEach(b => b.onclick = async () => {
  await navigator.clipboard.writeText($(b.dataset.copy).textContent); b.textContent = "Copied ✓";
  setTimeout(() => b.textContent = "Copy", 1500);
});
$("go").onclick = async () => {
  showErr($("formErr"), ""); $("go").disabled = true; $("go").textContent = "Checking your post…";
  try {
    S = await api("/api/start", {
      post_url: $("post").value, count: $("count").value, every: $("every").value, unit: $("unit").value,
      start_mode: $("startMode").value, start_after: $("startAfter").value,
      tags: $("tags").value, comment: $("comment").value, blog: $("blog").value});
    render();
  } catch (e) { showErr($("formErr"), e.message); }
  $("go").textContent = "Go!"; $("go").disabled = !(S && S.connected);
};
$("stop").onclick = async () => {
  if (confirm("Stop the remaining reblogs?")) { S = await api("/api/stop", {}); render(); }
};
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
    threading.Thread(target=check_connection, daemon=True).start()
    if not no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(ADDRESS)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye!")


if __name__ == "__main__":
    main()
