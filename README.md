# Capri

A personal AI assistant that runs on your own PC. Chat with it to manage tasks and reminders, watch for
internships and jobs, and get weather updates; it notifies you through Telegram. It can also outline,
proofread and summarize text (the Reports tab), and save the result as a PDF.

Python (FastAPI + Gemini) backend, React + TypeScript + Tailwind frontend, and a small desktop control panel.
There is no login, so run it on your own computer only; do not expose it to the internet.

## Setup (once)

You need Python 3.11+ and Node.js 20.19+ (or 22.12+). Commands are for Windows PowerShell, run from the main
`capri` folder.

**1. Backend packages**
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

**2. Frontend packages**
```powershell
cd frontend
npm install
cd ..
```

**3. Panel packages:** the control panel has its own environment (`panel/.venv`), separate from the backend's.
`panel\Start Capri Panel.bat` creates it and installs the packages the first time you open it, so you can skip this
step. To do it by hand:
```powershell
python -m venv panel\.venv
.\panel\.venv\Scripts\python.exe -m pip install -r panel\requirements.txt
```

**4. Settings:** copy the example file, then fill in your keys in `backend/.env` (it is git-ignored; never share it):
```powershell
Copy-Item backend\.env.example backend\.env
```

| Setting | Default | What it is for |
|---|---|---|
| `GEMINI_API_KEY` | empty | **Required** for chat and reports |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Which Gemini model to use |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | empty | **Required** for every notification and background check ([how to get them](#telegram-notifications-required)) |
| `APP_TIMEZONE` | `UTC` | Your time zone; set it, or reminders fire at the wrong hour |
| `DAY_OF_REMINDER_HOUR` | `8` | Hour of the "day of the event" reminder |
| `INTERNSHIP_CHECK_TIMES` | `08:00,20:00` | When searches are checked every day |
| `JOOBLE_API_KEY`, `JOOBLE_SITE` | empty, `jooble.org` | Optional: more internships, plus regular jobs ([details](#internship-and-job-watcher)) |
| `WEATHER_ENABLED`, `WEATHER_CITY`, `WEATHER_LANGUAGE` | `true`, `Istanbul`, `English` | The daily weather message |
| `WEATHER_REPORT_HOUR`, `WEATHER_REPORT_MINUTE` | `8`, `0` | When it is sent |
| `DATABASE_URL` | `sqlite:///./app.db` | Where data is stored (`backend/app.db`) |

The remaining settings are in `backend/app/core/config.py`. Restart Capri after changing `.env`.

## Run it

**With the control panel (easiest):** double-click `panel\Start Capri Panel.bat`, press **Start Capri**, then
**Open Capri**.

**With two terminals:**
```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```
```powershell
cd frontend
npm run dev
```
Capri is at http://localhost:5173 and the API docs are at http://localhost:8000/docs.

**With one server:** run `npm run build` in `frontend`, then start only the backend; it serves the built app at
http://localhost:8000. Build again after every frontend change.

## Control panel (start / stop / monitor)
A small desktop window that runs Capri for you: no terminals needed.

**Windows:** double-click `panel\Start Capri Panel.bat`. The first run creates its own Python environment and
installs `psutil` (needs Python 3.8+ with tkinter, which the normal python.org installer includes).
Elsewhere: `cd panel && pip install -r requirements.txt && python -m capri_panel`.

| Part | What it does |
|---|---|
| **Start Capri** | Starts the backend (port 8000) and frontend (port 5173) and waits until both answer. If something is wrong (missing packages, `npm install` not done, a port already taken) it tells you exactly what. |
| **Stop Capri** | Stops both, including every child process. |
| **Open Capri** | Opens http://127.0.0.1:5173 in your browser. |
| **Memory usage** | Live RAM of the backend, frontend and both together, a 2-minute chart, and the computer's total memory. |
| **Server health** | Whether each server answers (and how fast), plus what the backend reports about itself: database, Telegram, Gemini key and whether the reminder / internship / weather loops are alive. Problems are listed in plain words. |
| **Logs** | Both servers' output in one place, colour-coded, filterable by source / level / text. |

Notes:
- The servers run independently of the panel. Closing the panel asks whether to stop Capri or leave it running; opening it again picks the running servers up.
- Server logs are kept in `panel/logs/` (backend.log, frontend.log).
- The backend runs with the first virtual environment found: `backend/.venv`, `backend/venv`, `.venv`, `venv`. Code editors
  sometimes create an empty `.venv`; if the panel then says the Python packages are not installed, repeat setup step 1.
- `GET /health` returns `database`, `telegram`, `gemini`, `uptime_seconds` and the state of each background loop; it answers `"status": "degraded"` when the database is unreachable.

## Tests
Run each block from the main folder. No API keys or internet needed: Gemini, Telegram and the job and weather
services are faked.

Backend:
```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest
```
Panel (it has its own environment, created the first time you open it):
```powershell
cd panel
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest tests
```
Frontend (type check only):
```powershell
cd frontend
npm run typecheck
```

## Structure
```
backend/app/
  main.py            app factory, CORS, routers, serves frontend/dist, starts the background loops
  core/              settings (.env), DB engine/session
  models/            SQLAlchemy tables: Task, Reminder, Conversation, Message,
                     InternshipSearch, InternshipPosting, WeatherReport, WeatherPreference
  schemas/           Pydantic request/response models
  api/deps.py        provides the LLM, Telegram notifier, job sources and weather client to routes
  api/routes/        chat, tasks, reports, reminders, internships, weather  (HTTP only)
  services/          business logic (no FastAPI imports)
    llm/             LLMProvider interface + Gemini implementation
    chat_service.py, chat_tools.py   the chat turn, and the tools Gemini calls (tasks, searches)
    weather_tools.py   the weather tools Gemini calls
    task_service.py, reminder_service.py   tasks and their reminders (24h before + morning of)
    internship_service.py, internship_sources.py   searches, matching, Remotive/Arbeitnow/Jooble
    weather_service.py   Open-Meteo forecast -> facts -> the written morning message
    notifier.py, telegram_notifier.py   Telegram delivery
    scheduler.py     the three background loops (reminders, internships, weather)
    health.py        whether each background loop is alive (for /health)
    prompts.py       the chat and report prompts (the weather prompt is in weather_service.py)
backend/tests/       backend tests
frontend/src/
  types.ts           TS types mirroring the API schemas
  api/client.ts      typed fetch wrapper for every endpoint the UI uses
  components/        Chat, Tasks (with Calendar), Internships, Reports, Markdown, PriorityBadge (Tasks and Internships are read-only)
  pdf.ts             turns a report into a PDF file (loaded only when you click Download PDF)
  App.tsx, main.tsx  tab shell and entry point
panel/capri_panel/   the control panel: app.py (window), processes.py (start/stop), health.py, metrics.py,
                     logs.py, config.py (paths and ports)
panel/tests/         panel tests
```


## Chat-driven tasks and reminders

Everything is done by chatting with Capri. Say "I have a meeting in 3 days at 5 PM" and she:

1. calls her `create_task` tool (Gemini function calling) with the resolved date,
2. saves it, and schedules two reminders: **24 hours before** and **08:00 on the day**
   (change the hour with `DAY_OF_REMINDER_HOUR` in `.env`),
3. a background loop inside the backend sends you a **Telegram message** when each is due.

If a message fails (for example a 503 because Gemini is busy), press **Resend** or **Edit** under it. On a
message Capri already answered, these send a new message and keep the old one.

Other things she can do the same way: list, reschedule, rename, complete and delete tasks.
The Tasks tab is a read-only view (refreshes every 10 s): the task list, with a month calendar next to it.
A task gets a High label only if you tell Capri it is urgent or important; other tasks have no label.
Click a day in the calendar to see its events; tasks without a date appear only in the list.

**Important:** reminders fire only while the backend is running. If the PC was off at the
time, missed reminders are delivered on the next start, unless the event has already passed.

**Check notifications work:** with the server running, open `http://localhost:8000/docs`,
run `POST /api/reminders/test`, and a message should arrive in Telegram. If it fails, the response
says why (for example "chat not found").

Set `APP_TIMEZONE` in `.env` (e.g. `Europe/Istanbul`); event times and reminders use that clock.


## Telegram notifications (required)

Telegram is the **only** way Capri notifies you: task reminders, internship alerts and the
weather report all arrive as Telegram messages (the backend must be running).

1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
2. Open your new bot and press **Start** (a bot cannot message you before that).
3. Send the bot any message, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `message.chat.id`.
4. Put both in `backend/.env`:
   ```
   TELEGRAM_BOT_TOKEN=123456789:AAH...
   TELEGRAM_CHAT_ID=123456789
   ```
5. Restart the server and run `POST /api/reminders/test`.

**If Telegram is not configured**, the server says so in its log at startup and the background
loops stay off, so nothing is marked as delivered that was not. Everything that is due is sent
once you configure it and restart. `GET /health` shows `"telegram": true/false`.

**If Telegram is temporarily unreachable**, nothing is lost: a reminder stays pending and is retried
every 30 s, an internship alert is retried after 15 minutes (the findings are only recorded once
the alert was delivered), and the weather report is retried every 10 minutes.

A bot token is a secret; keep it in `.env` (already git-ignored), never in code.
Code: `app/services/telegram_notifier.py` (Bot API client) and `app/services/notifier.py`.


## Internship and job watcher

Tell Capri you want an internship or a job. **She asks which field; she never picks one for you.** Once
you name it (say, "data science"), she creates a standing search for that field and watches for
new openings in the background. One search covers both; regular jobs come only from Jooble.

- **First check** (within a minute or two): one summary notification with how many
  openings there are now and the top few. Existing postings are recorded silently, so you are not flooded.
- **After that** (every day at the times in `INTERNSHIP_CHECK_TIMES`, default `08:00,20:00`): you
  are notified only about postings you have not seen. Several new ones arrive as a single
  Telegram message. If the PC was off at a check time, the check runs when it starts.
- **Managing it by chat:** "what did you find?", "check now", "stop watching data science".
  The same field is never searched twice. Name a city or "remote" to narrow a search.
- The **Internship & Job** tab is a read-only view of your searches and what they found (jobs included).

**Sources** (all queried per search; one failing never blocks the others):

| Source | Key | Coverage |
|---|---|---|
| Remotive | none | remote jobs worldwide |
| Arbeitnow | none | mostly Germany / Europe |
| Jooble | free (`JOOBLE_API_KEY`) | internships ("intern", "stajyer") **and regular jobs** in your field, for the country of `JOOBLE_SITE` |

Jooble has one site per country: `jooble.org` (the default) returns US postings. For Istanbul-based
searches set `JOOBLE_SITE=tr.jooble.org` and use a key from https://tr.jooble.org/api/about (a key from
`jooble.org` was refused there). Regular jobs are marked `[Job]` in alerts and listed after internships.

LinkedIn, Kariyer.net and similar sites are deliberately not scraped (their terms forbid it and it breaks constantly). New sources are one small class in
`app/services/internship_sources.py`.

**Verify live sources from your own network:** with the server running, open
`http://localhost:8000/docs` and run `POST /api/internships/test-sources`. It shows, per source,
whether it answered and a sample of titles. `POST /api/internships/searches/{id}/run` runs one
search immediately and reports what happened. Matching ignores case and Turkish accents, so
"yazilim" finds "Yazılım" and "VERİ BİLİMİ" finds "veri bilimi".


## Weather

**Ask Capri in chat.** "What's the weather tomorrow?", "will it rain in Ankara today?", "text me
the weather", "send me the morning weather at 7:30 from now on", "stop the daily weather". She has three
weather tools: look up today/tomorrow for any city (in that city's own time zone, answered only from the
forecast), send it to your Telegram, and show/change the daily report (on/off, time, city). Changes are
stored in the database; the `WEATHER_*` values in `.env` are just the defaults.

### The daily message

Every day at 08:00 by default (local time, `WEATHER_REPORT_HOUR`/`WEATHER_REPORT_MINUTE`) Capri sends you a
short Telegram message about the day ahead: the temperature range, when rain or snow is expected,
and what to take with you (umbrella, warm clothes, sunscreen, a jacket, water...).

- **Not robotic:** the numbers come from the forecast, but the wording is written fresh each day by
  Gemini with a random tone/structure and the last few messages as "don't repeat these". The
  temperatures and rain hours in the text are checked against the forecast; if the text gets a fact wrong (twice), or
  Gemini is unavailable, a varied template writer produces the message instead, so it always arrives.
- **Data:** [Open-Meteo](https://open-meteo.com) (free for non-commercial use, no API key). The city
  in `WEATHER_CITY` is looked up once; set `WEATHER_LATITUDE`/`WEATHER_LONGITUDE` to skip that.
- **Reliable:** it is sent once per day (recorded in the database, so a restart never repeats it). If
  the PC starts after 08:00 it still sends, up to `WEATHER_CATCHUP_HOURS` (3) later. If there is no
  internet or Telegram is down it retries every `WEATHER_RETRY_MINUTES` (10).
- **Where:** Telegram (it is the only notification channel).
- Temperatures and rain hours describe the rest of the day from the report time to 22:00.

**Try it without waiting for 08:00:** with the server running, open `http://localhost:8000/docs`.
`GET /api/weather/preview` shows today's facts and a freshly written message (nothing is sent;
call it a few times to see the wording change). `POST /api/weather/send-now` sends one to Telegram.
