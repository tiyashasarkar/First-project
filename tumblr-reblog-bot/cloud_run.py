#!/usr/bin/env python3
"""
Runs Reblog Bot inside GitHub Actions (the online version).

Settings come from the "Run workflow" form (environment variables INPUT_*),
Tumblr keys come from the repository's Actions secrets (TUMBLR_*).

A GitHub job may run for at most 6 hours, so a long schedule works in
~5-hour stretches: when a stretch ends, this script starts a fresh run of
the same workflow for the reblogs still to do, timed so the gap stays exact.
"""

import json
import os
import sys
import threading
import urllib.request
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reblog_bot as rb  # noqa: E402

STRETCH_SECONDS = int(os.environ.get("STRETCH_SECONDS", 5 * 3600))   # under GitHub's 6h limit


def inp(name, default=""):
    return (os.environ.get("INPUT_" + name.upper()) or default).strip()


def fail(msg):
    print(f"::error::{msg}")
    sys.exit(1)


def summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def continue_later(remaining, wait_seconds, form):
    """Start a new run of this workflow for the reblogs that are left."""
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"]
    workflow = os.environ.get("WORKFLOW_FILE", "reblog.yml")
    ref = os.environ.get("GITHUB_REF_NAME", "main")
    inputs = dict(form, count=str(remaining), start_in_minutes=f"{max(wait_seconds, 0) / 60:.2f}")
    req = urllib.request.Request(
        f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{repo}/actions/workflows/{workflow}/dispatches",
        data=json.dumps({"ref": ref, "inputs": inputs}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status >= 300:
            fail(f"Couldn't schedule the next stretch (HTTP {r.status}).")


def unpack_keys():
    """TUMBLR_KEYS: all four codes in one secret, separated by spaces or new lines."""
    packed = os.environ.get("TUMBLR_KEYS", "").split()
    if len(packed) == 4:
        for name, value in zip(("CONSUMER_KEY", "CONSUMER_SECRET", "OAUTH_TOKEN", "OAUTH_TOKEN_SECRET"), packed):
            os.environ.setdefault("TUMBLR_" + name, value)
    elif packed:
        fail("The TUMBLR_KEYS secret should hold exactly four codes separated by spaces.")


def main():
    unpack_keys()
    try:
        cfg = rb.load_config()
    except SystemExit:
        fail("Tumblr keys are missing. Add the TUMBLR_KEYS secret in the repository's "
             "Settings → Secrets and variables → Actions (see tumblr-reblog-bot/ONLINE.md).")

    form = {k: inp(k) for k in ("post_url", "count", "every_minutes", "start_in_minutes", "blog", "tags", "comment")}
    try:
        count = int(float(form["count"] or 0))
        every = float(form["every_minutes"] or 0)
        start_in = float(form["start_in_minutes"] or 0)
    except ValueError:
        fail("'How many reblogs', 'Every how many minutes' and 'Wait before starting' must be numbers.")
    interval = int(every * 60)
    if count < 1:
        fail("'How many reblogs' must be at least 1.")
    if interval < rb.MIN_INTERVAL_SECONDS:
        fail("'Every how many minutes' must be at least 1.")
    if not form["post_url"]:
        fail("Paste the link to the post.")

    client = rb.Tumblr(cfg)
    try:
        user = client.user_info().get("user", {})
    except rb.TumblrError as e:
        fail(f"Tumblr didn't accept the keys in your secrets ({e}). Check all four TUMBLR_ secrets.")
    blogs = [b["name"] for b in user.get("blogs", [])]
    blog = form["blog"].replace(".tumblr.com", "").strip("@ /") or (blogs[0] if blogs else "")
    if blog not in blogs:
        fail(f"The connected account ({user.get('name')}) has no blog called '{blog}'. Its blogs: {', '.join(blogs)}")

    try:
        src_blog, post_id = rb.parse_post_url(form["post_url"])
        post = client.get_post(src_blog, post_id)
    except (ValueError, LookupError) as e:
        fail(str(e))
    except rb.TumblrError as e:
        fail(f"Couldn't find that post ({e}). Check the link, and that the post isn't private.")

    label = (post.get("summary") or post.get("slug") or post_id).replace("\n", " ")[:80]
    tags = ",".join(t.strip().lstrip("#") for t in form["tags"].split(",") if t.strip()) or None
    rb.log(f"{count} reblog(s) of “{label}” by {blog}, every {rb.human(interval)}.")

    stop = threading.Event()
    timer = threading.Timer(STRETCH_SECONDS, stop.set)
    timer.daemon = True
    timer.start()
    progress = {"next": None}

    try:
        done = rb.reblog_loop(client, blog, post_id, post["reblog_key"], count, interval,
                              comment=form["comment"] or None, tags=tags,
                              start_delay=int(start_in * 60), stop=stop, log=rb.log,
                              on_progress=lambda d, n: progress.update(next=n))
    except rb.TumblrError as e:
        fail(str(e))
    timer.cancel()

    remaining = count - done
    if remaining > 0:
        nxt = progress["next"] or datetime.now()
        wait = (nxt - datetime.now()).total_seconds() - 60   # a new run takes about a minute to start
        continue_later(remaining, wait, form)
        rb.log(f"{done} done in this stretch. {remaining} to go: a new run takes over automatically.")
        summary(f"✅ {done} reblogs posted by **{blog}**. **{remaining} more** continue in the next run.")
    else:
        rb.log(f"All done! {done} reblogs posted. 🎉")
        summary(f"🎉 All done: {done} reblogs of “{label}” posted by **{blog}**.")


if __name__ == "__main__":
    main()
