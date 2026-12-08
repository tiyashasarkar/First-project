# 🔁 Reblog Bot

Have one or more Tumblr accounts reblog a post as many times as you want, with a gap
you choose (every 5 minutes, every hour…). The accounts take turns. You fill in a few
boxes and press **Go**.

## First time only (about 5 minutes)

**1. Install Python** (free, the "engine" the bot runs on)
- Go to <https://www.python.org/downloads/> and click the big yellow **Download** button.
- Open the file you downloaded and click through the installer.
  - **Windows:** on the first screen, tick **"Add python.exe to PATH"** before clicking Install.
- You never have to open Python yourself.

**2. Start the bot**
- **Mac:** double-click **`Start Reblog Bot (Mac).command`**.
  If your Mac says it "can't be opened", **right-click** it, choose **Open**, then click **Open** again.
- **Windows:** double-click **`Start Reblog Bot (Windows).bat`**.
  If a blue "Windows protected your PC" box appears, click **More info**, then **Run anyway**.

A text window opens (leave it open) and the bot opens in your web browser.

**3. Add the accounts that will reblog**: step 1 on the page walks you through it.
You make a free "app" on Tumblr's site once, paste its two keys into the boxes, then log in
as the reblogging account and click **Allow**. To add more accounts: log out on tumblr.com,
click **+ Add another Tumblr account**, log in as the next one, click **Allow**.
Passwords are only ever typed on Tumblr's own site, never into the bot.

*Mac tip:* if the Mac won't open the Start file, open **Terminal** and paste
`python3 ~/Downloads/tumblr-reblog-bot/app.py`, then press Enter.

## Every time after that

1. Double-click **Start Reblog Bot**.
2. Paste the post's link, tick which blogs should reblog it, pick how many reblogs
   and how often, then press **Go!**
3. Leave the text window open and the computer on until it says **All done! 🎉**

You can close the browser tab while it runs. Double-click Start Reblog Bot again to check
on it. Press **Stop** on the page to cancel the rest.

## Good to know
- **Closing the text window, shutting down, or letting the computer sleep stops the bot.**
  The bot keeps your computer from going to sleep while a schedule runs. Leave laptops plugged in.
- Tumblr allows about **250 posts a day**, and reblogs count. If Tumblr says "slow down",
  the bot waits and carries on by itself.
- Each account has its own daily limit. If one hits it, the others carry on.
- Tumblr's rules forbid spam and fake engagement, and may flag accounts that reblog the same
  post very often. A few times a day, with longer gaps, is safest.
- Your Tumblr connection is saved in `config.json` in this folder. Don't share that file.

---
*Comfortable with a terminal?* `reblog_bot.py` does the same from the command line:
`python3 reblog_bot.py setup`, then `python3 reblog_bot.py run POST_LINK -n 10 -i 5m`
(`--help` shows all options).
