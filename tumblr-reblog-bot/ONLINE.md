# 🔁 Reblog Bot online (works from your iPhone)

The bot runs on GitHub's computers, so your phone and Mac can be off.

## One-time setup (about 10 minutes)

### A. Make a Tumblr "app" for the bot account
1. In Safari, log in to **tumblr.com as the bot account**.
2. Go to **tumblr.com/oauth/apps** and tap **Register application**.
3. Fill in:
   - Application name: `My reblog bot`
   - Application website: `https://www.tumblr.com`
   - Application description: `Reblogs posts on a timer`
   - Administrative contact email: your email
   - Default callback URL: `https://www.tumblr.com`
   - Tick "I'm not a robot", then tap **Register**.

### B. Get the four codes
1. Go to **api.tumblr.com/console/calls/user/info**.
2. Paste the app's **OAuth Consumer Key** and **Secret Key** (on the apps page, tap
   "Show secret key"), then tap **Authenticate** and **Allow**.
3. At the top of the console page, tap **Show keys**. It lists four codes:
   Consumer Key, Consumer Secret, Token, Token Secret. Leave this tab open.

### C. Save them in GitHub
Go to **github.com/tiyashasarkar/First-project/settings/secrets/actions/new**.
Add four secrets, one at a time. Type each **Name** exactly as written, paste the code
as the **Secret**, then tap **Add secret**:

| Name | Paste this code |
|---|---|
| `TUMBLR_CONSUMER_KEY` | Consumer Key |
| `TUMBLR_CONSUMER_SECRET` | Consumer Secret |
| `TUMBLR_OAUTH_TOKEN` | Token |
| `TUMBLR_OAUTH_TOKEN_SECRET` | Token Secret |

Secrets stay hidden. Nobody can read them, not even you.

## Every time: start reblogging
1. Go to **github.com/tiyashasarkar/First-project/actions/workflows/reblog.yml**
   (or in the GitHub app: your repository → **Actions** → **Reblog Bot**).
2. Tap **Run workflow** and fill in the boxes: the post link, how many reblogs, every how many minutes.
3. Tap the green **Run workflow** button. Done!

Tap the run to watch it. A ✅ means it finished.
**To stop it early:** open the run and tap **Cancel workflow run**.

## Good to know
- Long schedules work too. The bot restarts itself every 5 hours until it's done.
- The run's log (which blog, which post) can be seen by anyone viewing the repository,
  because the repository is public. Your Tumblr codes are never shown.
- Tumblr allows about 250 posts a day per account, and may flag accounts that reblog the
  same post very often. Longer gaps are safer.
