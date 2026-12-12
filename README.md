# abdo-bot

Telegram bot front-end for the Python runner site (https://abdomahmoud.pythonanywhere.com).

The bot itself does not store anything: it signs in to the site with the site password
and calls the site API to list scripts, upload, run, stop, read logs and download source.

## Environment variables

- `SITE_URL` - https://abdomahmoud.pythonanywhere.com
- `SITE_PASSWORD` - site login password
- `TELEGRAM_BOT_TOKEN` - token from BotFather
- `BOT_OWNER_ID` - Telegram user id allowed to use the bot
- `BOT_WEBHOOK_SECRET` - random string used in the webhook path

## Run (Render)

- Build: `pip install -r requirements.txt`
- Start: `gunicorn --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:$PORT bot_service:app`
