# SS Uploader (Personal TXT Leech & Archive Bot)

1. Push all files from this ZIP to your GitHub repository root (`Dockerfile`, `requirements.txt`, `app/`).
2. Create a Web Service on Render (Docker runtime) and set `BOT_TOKEN`, `OWNER_ID`, `API_ID`, `API_HASH`, `PYROGRAM_SESSION_STRING`.
3. Add `https://<your-render-url>.onrender.com/health` in UptimeRobot (5 min HTTP monitor) for 24/7 uptime.
