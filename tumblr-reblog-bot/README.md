# Tumblr reblog bot 🔁

Reblogs **your original post** as many times as you choose, with whatever gap you choose
between reblogs (every 5 minutes, every hour, every 1h30m…). It always reblogs the
*original* post, so you don't end up with a growing chain of reblogs of reblogs.

You only need Python 3 (already on Mac/Linux; on Windows get it from python.org).
There's nothing else to install.

## 1. Connect your Tumblr account (one time)

1. Go to <https://www.tumblr.com/oauth/apps> and click **Register application**.
   - Name / description / email: anything you like
   - **Application Website** and **Default callback URL**: `https://localhost/`
2. Open a terminal in this folder and run:

   ```
   python3 reblog_bot.py setup
   ```

3. Paste the **OAuth Consumer Key** and **Secret Key** from the app page when asked.
4. It gives you a link. Open it, click **Allow**. Your browser goes to a page that
   doesn't load. That's expected. Copy the whole address from the address bar and paste it back.
5. If you have more than one blog, pick which one the reblogs go to.

Your login is saved in `config.json` next to the script. Don't share that file.

## 2. Run it

Copy the link to your post (the "Copy link" option on the post) and run:

```
python3 reblog_bot.py run LINK --count 10 --interval 5m
```

That reblogs the post 10 times, one every 5 minutes. The first reblog happens right away.

| Option | What it does | Example |
|---|---|---|
| `-n`, `--count` | how many reblogs | `-n 10` |
| `-i`, `--interval` | time between reblogs: `30m`, `1h`, `1h30m`, `2h`. A plain number means minutes. Minimum `1m` | `-i 5m` |
| `--start-in` | wait before the first reblog | `--start-in 30m` |
| `--tags` | tags added to each reblog | `--tags "art,my art,oc"` |
| `--comment` | text added to each reblog | `--comment "in case you missed it!"` |
| `--blog` | send reblogs to a different blog of yours | `--blog mysideblog` |
| `--dry-run` | list the times it would post, without posting anything | |

Examples:

```
python3 reblog_bot.py run https://www.tumblr.com/myblog/1234567890 -n 24 -i 1h --tags "art,oc"
python3 reblog_bot.py run https://myblog.tumblr.com/post/1234567890 -n 3 -i 8h --start-in 2h
python3 reblog_bot.py run https://www.tumblr.com/myblog/1234567890 -n 6 -i 5m --dry-run
```

Press **Ctrl+C** to stop early.

## Good to know

- **Your computer has to stay on** with the terminal open while the bot runs. If it
  sleeps, the bot pauses and carries on when it wakes up. For long runs, use a machine
  that stays on, or keep the laptop plugged in with sleep turned off.
- **Tumblr limits you to about 250 posts a day**, and reblogs count. If Tumblr says
  you're going too fast, the bot waits and tries again on its own.
- Reblogging the same post very often can look like spam to Tumblr and to your
  followers. A few times a day, at different times, usually works best.
- Network blips and Tumblr outages are retried every minute automatically.
- On a server you can skip `config.json` and set `TUMBLR_CONSUMER_KEY`,
  `TUMBLR_CONSUMER_SECRET`, `TUMBLR_OAUTH_TOKEN`, `TUMBLR_OAUTH_TOKEN_SECRET` and
  `TUMBLR_BLOG` as environment variables.
