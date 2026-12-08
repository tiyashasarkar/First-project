#!/usr/bin/env python3
"""
Tumblr reblog bot — reblogs one of your posts N times, on a schedule you choose.

Uses only Python's standard library: nothing to pip install.

  python3 reblog_bot.py setup                      # one-time: connect your Tumblr account
  python3 reblog_bot.py run POST_URL -n 10 -i 5m   # reblog 10 times, every 5 minutes

Run `python3 reblog_bot.py run --help` for every option.
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

API = "https://api.tumblr.com/v2"
REQUEST_TOKEN_URL = "https://www.tumblr.com/oauth/request_token"
AUTHORIZE_URL = "https://www.tumblr.com/oauth/authorize"
ACCESS_TOKEN_URL = "https://www.tumblr.com/oauth/access_token"

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

MIN_INTERVAL_SECONDS = 60          # never post faster than once a minute
TUMBLR_DAILY_POST_LIMIT = 250      # Tumblr's published daily cap (reblogs count)


# --------------------------------------------------------------------------- #
#  OAuth 1.0a signing (HMAC-SHA1), as Tumblr's API requires
# --------------------------------------------------------------------------- #

def _pct(value):
    return urllib.parse.quote(str(value), safe="~-._")


def _oauth_header(method, url, consumer_key, consumer_secret,
                  token="", token_secret="", params=None, extra_oauth=None):
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_version": "1.0",
    }
    if token:
        oauth["oauth_token"] = token
    if extra_oauth:
        oauth.update(extra_oauth)

    all_params = dict(params or {})
    all_params.update(oauth)
    param_string = "&".join(
        f"{_pct(k)}={_pct(v)}" for k, v in sorted((str(k), str(v)) for k, v in all_params.items())
    )
    base = "&".join([method.upper(), _pct(url), _pct(param_string)])
    key = f"{_pct(consumer_secret)}&{_pct(token_secret)}"
    sig = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    oauth["oauth_signature"] = sig
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


class TumblrError(Exception):
    def __init__(self, status, message, retry_after=None):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.retry_after = retry_after


def _http(method, url, headers=None, body=None, timeout=30):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    req.add_header("User-Agent", "personal-reblog-bot/1.0")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        retry_after = e.headers.get("Retry-After")
        raise TumblrError(e.code, _error_text(text), retry_after) from None


def _error_text(text):
    try:
        data = json.loads(text)
        errs = data.get("errors") or []
        if errs and isinstance(errs, list):
            return "; ".join(e.get("detail") or e.get("title") or str(e) for e in errs)
        return data.get("meta", {}).get("msg") or text[:300]
    except (ValueError, AttributeError):
        return text[:300]


class Tumblr:
    def __init__(self, cfg):
        self.ck = cfg["consumer_key"]
        self.cs = cfg["consumer_secret"]
        self.tok = cfg["oauth_token"]
        self.ts = cfg["oauth_token_secret"]

    def _call(self, method, path, params=None):
        url = API + path
        params = {k: v for k, v in (params or {}).items() if v is not None}
        auth = _oauth_header(method, url, self.ck, self.cs, self.tok, self.ts, params)
        headers = {"Authorization": auth}
        if method == "GET":
            full = url + ("?" + urllib.parse.urlencode(params) if params else "")
            _, text = _http("GET", full, headers)
        else:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            _, text = _http(method, url, headers, urllib.parse.urlencode(params).encode())
        return json.loads(text).get("response", {})

    def user_info(self):
        return self._call("GET", "/user/info")

    def get_post(self, blog, post_id):
        resp = self._call("GET", f"/blog/{_blog_host(blog)}/posts", {"id": post_id})
        posts = resp.get("posts") or []
        if not posts:
            raise SystemExit(f"Couldn't find post {post_id} on {blog}.")
        return posts[0]

    def reblog(self, to_blog, post_id, reblog_key, comment=None, tags=None):
        return self._call("POST", f"/blog/{_blog_host(to_blog)}/post/reblog", {
            "id": post_id,
            "reblog_key": reblog_key,
            "comment": comment,
            "tags": tags,
        })


def _blog_host(blog):
    blog = blog.strip()
    return blog if "." in blog else f"{blog}.tumblr.com"


# --------------------------------------------------------------------------- #
#  Parsing helpers
# --------------------------------------------------------------------------- #

def parse_post_url(text, default_blog=None):
    """Return (blog, post_id) from a Tumblr post URL, or a bare id."""
    text = text.strip()
    if text.isdigit():
        if not default_blog:
            raise ValueError("Give the full post URL, or set --blog when using a bare post id.")
        return default_blog, text

    u = urllib.parse.urlparse(text if "://" in text else "https://" + text)
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]

    # https://www.tumblr.com/blogname/123456789/slug   or  tumblr.com/blog/view/blogname/123
    if host in ("tumblr.com", "www.tumblr.com"):
        if len(parts) >= 4 and parts[0] == "blog" and parts[1] == "view" and parts[3].isdigit():
            return parts[2], parts[3]
        if len(parts) >= 2 and parts[1].isdigit():
            return parts[0], parts[1]
    # https://blogname.tumblr.com/post/123456789/slug
    elif host.endswith(".tumblr.com"):
        if len(parts) >= 2 and parts[0] == "post" and parts[1].isdigit():
            return host[: -len(".tumblr.com")], parts[1]
    # Custom domain: https://example.com/post/123456789/slug
    elif len(parts) >= 2 and parts[0] == "post" and parts[1].isdigit():
        return host, parts[1]

    raise ValueError(f"That doesn't look like a Tumblr post link: {text}")


def parse_interval(text):
    """'30s', '5m', '1h30m', '2h', or a plain number (= minutes) -> seconds."""
    text = text.strip().lower().replace(" ", "")
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return int(float(text) * 60)
    units = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400}
    total, pos = 0, 0
    for m in re.finditer(r"(\d+(?:\.\d+)?)(sec|min|hr|s|m|h|d)", text):
        if m.start() != pos:
            break
        total += float(m.group(1)) * units[m.group(2)]
        pos = m.end()
    if pos != len(text) or total <= 0:
        raise ValueError(f"Can't understand the interval '{text}'. Try 5m, 30m, 1h, or 1h30m.")
    return int(total)


def human(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    out = []
    if h:
        out.append(f"{h}h")
    if m:
        out.append(f"{m}m")
    if s or not out:
        out.append(f"{s}s")
    return " ".join(out)


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# --------------------------------------------------------------------------- #
#  Config
# --------------------------------------------------------------------------- #

def load_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
    # Environment variables override the file (handy on servers).
    for key in ("consumer_key", "consumer_secret", "oauth_token", "oauth_token_secret", "blog"):
        env = os.environ.get("TUMBLR_" + key.upper())
        if env:
            cfg[key] = env
    missing = [k for k in ("consumer_key", "consumer_secret", "oauth_token", "oauth_token_secret")
               if not cfg.get(k)]
    if missing:
        raise SystemExit("Not connected to Tumblr yet. Run:  python3 reblog_bot.py setup")
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------- #
#  Commands
# --------------------------------------------------------------------------- #

def cmd_setup(_args):
    print(__doc__.strip().splitlines()[0])
    print("\nStep 1 — register an app at https://www.tumblr.com/oauth/apps")
    print("         (any name/description; for BOTH website and callback URL put: https://localhost/)")
    print("Step 2 — copy its 'OAuth Consumer Key' and 'Secret Key' here.\n")
    ck = input("OAuth Consumer Key: ").strip()
    cs = input("Secret Key: ").strip()
    if not ck or not cs:
        raise SystemExit("Both keys are needed.")

    callback = "https://localhost/"
    auth = _oauth_header("POST", REQUEST_TOKEN_URL, ck, cs,
                         extra_oauth={"oauth_callback": callback})
    _, text = _http("POST", REQUEST_TOKEN_URL, {"Authorization": auth}, b"")
    rt = dict(urllib.parse.parse_qsl(text))
    if "oauth_token" not in rt:
        raise SystemExit(f"Tumblr didn't accept those keys: {text[:200]}")

    print("\nStep 3 — open this link, log in, and click Allow:\n")
    print(f"  {AUTHORIZE_URL}?oauth_token={rt['oauth_token']}\n")
    print("Your browser will then go to a page that won't load (that's expected).")
    redirected = input("Copy the WHOLE address from the address bar and paste it here: ").strip()
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(redirected).query))
    verifier = q.get("oauth_verifier") or redirected
    verifier = verifier.split("#")[0]

    auth = _oauth_header("POST", ACCESS_TOKEN_URL, ck, cs, rt["oauth_token"],
                         rt.get("oauth_token_secret", ""),
                         extra_oauth={"oauth_verifier": verifier})
    _, text = _http("POST", ACCESS_TOKEN_URL, {"Authorization": auth}, b"")
    at = dict(urllib.parse.parse_qsl(text))
    if "oauth_token" not in at:
        raise SystemExit(f"Couldn't finish connecting: {text[:200]}")

    cfg = {"consumer_key": ck, "consumer_secret": cs,
           "oauth_token": at["oauth_token"], "oauth_token_secret": at["oauth_token_secret"]}
    info = Tumblr(cfg).user_info()
    blogs = [b["name"] for b in info.get("user", {}).get("blogs", [])]
    cfg["blog"] = blogs[0] if blogs else ""
    if len(blogs) > 1:
        print("\nYour blogs: " + ", ".join(blogs))
        choice = input(f"Which blog should the reblogs go to? [{blogs[0]}]: ").strip()
        if choice:
            cfg["blog"] = choice
    save_config(cfg)
    print(f"\nConnected! Reblogs will go to '{cfg['blog']}'. Settings saved to {CONFIG_PATH}")
    print("Keep that file private — it's your login.")


def cmd_run(args):
    cfg = load_config()
    to_blog = args.blog or cfg.get("blog")
    if not to_blog:
        raise SystemExit("Which blog should reblogs go to? Pass --blog yourblogname")

    try:
        src_blog, post_id = parse_post_url(args.post, default_blog=to_blog)
        interval = parse_interval(args.interval)
        start_delay = parse_interval(args.start_in) if args.start_in else 0
    except ValueError as e:
        raise SystemExit(str(e))

    if args.count < 1:
        raise SystemExit("--count must be at least 1.")
    if interval < MIN_INTERVAL_SECONDS:
        raise SystemExit(f"Interval must be at least {human(MIN_INTERVAL_SECONDS)} "
                         "(posting faster than that gets blogs flagged as spam).")

    per_day = 86400 / interval
    if args.count > TUMBLR_DAILY_POST_LIMIT and per_day > TUMBLR_DAILY_POST_LIMIT:
        log(f"Heads up: Tumblr allows about {TUMBLR_DAILY_POST_LIMIT} posts a day. "
            "If you hit it, the bot will pause and retry later.")

    tags = ",".join(t.strip().lstrip("#") for t in args.tags.split(",") if t.strip()) if args.tags else None

    client = Tumblr(cfg)
    post = client.get_post(src_blog, post_id)
    reblog_key = post["reblog_key"]
    summary = (post.get("summary") or post.get("slug") or "").replace("\n", " ")[:60]
    log(f"Found post {post_id} on {src_blog}: \"{summary}\"")

    finish = datetime.now() + timedelta(seconds=start_delay + interval * (args.count - 1))
    log(f"Plan: {args.count} reblog(s) to '{to_blog}', every {human(interval)}"
        f"{', starting in ' + human(start_delay) if start_delay else ''}. "
        f"Last one around {finish:%a %H:%M}.")
    if args.dry_run:
        log("Dry run — nothing will be posted. The schedule would be:")
        t = datetime.now() + timedelta(seconds=start_delay)
        for n in range(1, args.count + 1):
            print(f"    reblog {n}/{args.count} at {t:%a %d %b %H:%M:%S}")
            t += timedelta(seconds=interval)
        return

    stop = {"now": False}

    def _stop(*_):
        if stop["now"]:
            sys.exit(1)
        stop["now"] = True
        log("Stopping after this step… (press Ctrl+C again to quit immediately)")
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    def sleep(seconds):
        end = time.monotonic() + seconds
        while not stop["now"] and time.monotonic() < end:
            time.sleep(min(1, end - time.monotonic()))

    if start_delay:
        sleep(start_delay)

    done = 0
    while done < args.count and not stop["now"]:
        n = done + 1
        try:
            resp = client.reblog(to_blog, post_id, reblog_key, args.comment, tags)
            new_id = resp.get("id_string") or resp.get("id") or "?"
            log(f"[{n}/{args.count}] reblogged ✓ (new post id {new_id})")
            done += 1
        except TumblrError as e:
            if e.status == 429 or "limit" in str(e).lower():
                wait = int(e.retry_after) if (e.retry_after or "").isdigit() else 3600
                log(f"[{n}/{args.count}] Tumblr says slow down ({e}). Waiting {human(wait)}…")
                sleep(wait)
                continue
            if e.status in (401, 403):
                raise SystemExit(f"Tumblr refused ({e}). Try running setup again.")
            if e.status >= 500:
                log(f"[{n}/{args.count}] Tumblr hiccup ({e}); retrying in 1m")
                sleep(60)
                continue
            raise SystemExit(f"Reblog failed: {e}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            log(f"[{n}/{args.count}] Network problem ({e}); retrying in 1m")
            sleep(60)
            continue

        if done < args.count and not stop["now"]:
            nxt = datetime.now() + timedelta(seconds=interval)
            log(f"Next reblog at {nxt:%H:%M:%S}")
            sleep(interval)

    log(f"Finished: {done} of {args.count} reblog(s) done.")


def main(argv=None):
    p = argparse.ArgumentParser(description="Reblog one of your Tumblr posts on a schedule.")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("setup", help="connect your Tumblr account (one time)").set_defaults(func=cmd_setup)

    r = sub.add_parser("run", help="start reblogging a post",
                       formatter_class=argparse.RawDescriptionHelpFormatter,
                       epilog="Examples:\n"
                              "  run https://www.tumblr.com/myblog/1234567890 -n 10 -i 5m\n"
                              "  run https://myblog.tumblr.com/post/1234567890 -n 24 -i 1h --tags art,oc\n"
                              "  run https://www.tumblr.com/myblog/1234567890 -n 3 -i 2h --start-in 30m")
    r.add_argument("post", help="link to the original post (or just its number)")
    r.add_argument("-n", "--count", type=int, required=True, help="how many times to reblog")
    r.add_argument("-i", "--interval", required=True,
                   help="time between reblogs, e.g. 5m, 30m, 1h, 1h30m (plain number = minutes)")
    r.add_argument("--start-in", help="wait this long before the first reblog, e.g. 10m")
    r.add_argument("--comment", help="optional text to add to each reblog")
    r.add_argument("--tags", help="optional comma-separated tags, e.g. art,my art,oc")
    r.add_argument("--blog", help="blog to reblog onto (defaults to the one chosen in setup)")
    r.add_argument("--dry-run", action="store_true", help="show what would happen without posting")
    r.set_defaults(func=cmd_run)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
