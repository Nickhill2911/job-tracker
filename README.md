# Job Application Tracker

A small app you run on your own computer. **Every 5 minutes** (and whenever you click **Refresh**) it:

1. Reads your Gmail (**read-only** — it never sends, deletes, or marks anything as read)
2. Sorts each new email as *applied / screening / interview / offer / rejected / not a job email*, **for free on your Mac**:
   - **Rules** handle the obvious ones instantly: job alerts, "jobs you may like", newsletters, LinkedIn "application sent"
   - **Ollama** (a local AI model) reads only the rest, and the rules double-check its answers. For example, a rejection that starts with "Thank you for applying" is still counted as a rejection.
3. Merges everything into **one row per company + role**, with no duplicates
4. Updates the dashboard at **http://localhost:8080**

Each email is sorted only once. The app remembers where it left off in your mailbox, so a refresh only looks at mail that arrived since the last check. When nothing is new, a refresh takes a second or two. When something is new, the dashboard updates on its own: there's no page reload, and your filters and the open side panel stay as they are.

---

## Setup (about 10 minutes, once)

### 1. Install Python
You need Python 3.10 or newer. Check with `python3 --version` (on Windows: `python --version`).

### 2. Create a Gmail App Password
Your normal Gmail password won't work here. You need an App Password:
1. Turn on **2-Step Verification**: https://myaccount.google.com/security
2. Go to https://myaccount.google.com/apppasswords
3. Name it "Job Tracker" and click **Create**
4. Copy the 16-character password

> If you don't see the App passwords page, 2-Step Verification is still off, or your account (for example, a school or work account) doesn't allow App Passwords.

### 3. Install Ollama (free local AI)
1. Download it from https://ollama.com/download, open it, and look for the llama icon in your menu bar.
2. Download a model once, in Terminal:
   ```bash
   ollama pull qwen2.5:7b      # Mac with 16 GB of memory or more (best accuracy)
   # or
   ollama pull llama3.2        # Mac with 8 GB
   ```
   If you use `llama3.2`, set `OLLAMA_MODEL=llama3.2` in `.env`. If the model in `.env` isn't downloaded, the app uses whichever model you do have and tells you so in the Terminal.

> No Claude API key is needed. To use Claude instead, set `CLASSIFIER=claude` and add `ANTHROPIC_API_KEY` in `.env`.

### 4. Install and configure
```bash
cd job-tracker
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
```
Open `.env` in any text editor and fill in:
```
GMAIL_ADDRESS=yourname@gmail.com
GMAIL_APP_PASSWORD=abcd efgh ijkl mnop
CLASSIFIER=ollama
OLLAMA_MODEL=qwen2.5:7b
START_DATE=2026-08-01      # how far back to look
SYNC_INTERVAL_MINUTES=5    # how often to check Gmail
```

### 5. Run it
```bash
python app.py
```
You'll see:
```
Auto-refresh every 5 minutes (first check now)
Dashboard: http://localhost:8080   (Ctrl+C to stop)
```
Open **http://localhost:8080** in your browser. The first check starts right away. Only that first check has to go through all your past emails, so it may take a few minutes. After that, every check only looks at new mail.

---

## AI summaries in the side panel

When you click an application, the side panel shows an **AI summary** of all its emails: current status, what happened when, next steps and deadlines, and recruiter contacts. It's written by the same Ollama model on your Mac. Each summary is saved after it's written, and a new one is created when new emails arrive for that application or when you click **Regenerate**.

---

## Everyday use

| You want to… | Do this |
|---|---|
| See your numbers | Open http://localhost:8080 |
| Check for new emails right now | Click **Refresh** (it also checks by itself every 5 minutes and whenever you come back to the tab) |
| Filter | Click a number tile, a funnel stage, a weekly bar, or a Source in the table. Click it again (or the ✕ on the tag) to undo. |
| See one application in detail | Click its row to open the side panel with the AI summary, every email, and Open in Gmail links |
| Run one refresh without the server | `python app.py --sync-once` |
| Check more or less often | Set `SYNC_INTERVAL_MINUTES` in `.env` (1 = every minute) and restart |
| Start over from scratch | Stop the app, delete the `data/` folder, and start it again |

**Auto-refresh only runs while `python app.py` is running**, so leave the terminal open. If your Mac sleeps, the app checks again as soon as it wakes up.

### Optional: keep it running in the background
- **macOS / Linux:** `nohup python app.py > tracker.log 2>&1 &`. Stop it with `pkill -f "python app.py"`.
- **Windows:** create a Task Scheduler task with the trigger "At log on" and the action `pythonw app.py`, with the job-tracker folder as the "Start in" folder.

---

## How it avoids wrong counts and duplicates

- **Only job emails count.** Rules filter out job alerts, recommendations and newsletters instantly. The AI model sorts the rest, and low-confidence answers are ignored. The rules are in `tracker/rules.py`, and you can add your own senders or subjects there.
- **Each email is counted once.** Every email has Gmail's permanent message ID, and the database stores each ID only once.
- **Each application is counted once.** Emails are grouped by company + job title. "Amazon.com Services LLC" and "Amazon" count as the same company, and "Data Analyst (Remote) R12345" and "Data Analyst" count as the same role. Emails in the same Gmail thread always belong to the same application. Follow-ups that don't mention the role (an assessment or a rejection, for example) attach to your most recent open application at that company.
- **Stages count cumulatively.** "Screenings" = applications that got a screening step *or went further*. "Interviews" = applications that got an interview *or went further*.

The rules are in `tracker/builder.py`. If you change them, run `python app.py --rebuild` to recount without contacting Gmail or Claude again.

## Privacy & cost
- **Free.** Gmail over IMAP is free, and so are the rules and Ollama. Nothing is billed.
- **Private.** Your emails are read on your Mac and never sent to an AI company. Your Gmail app password stays in `.env`, and the dashboard is only reachable from your own computer (127.0.0.1).
- **Speed.** An everyday refresh takes about 1–2 seconds when there's no new mail. Rules sort alerts instantly, and Ollama takes about 1–3 seconds per real job email. Only the very first scan of all your past mail is slow, possibly 5–15 minutes depending on your Mac and how many emails you have.
- If you set `CLASSIFIER=claude`, the emails the rules don't settle are sent to the Anthropic API, which is paid but faster on the first scan.

## Troubleshooting
- **The dashboard or the Mac feels slow:** it's almost always Ollama sorting a big batch of emails, usually the very first scan. The Terminal shows progress like `Sorted 50/300…`, and the dashboard fills in as it goes. When it finishes, refreshes drop back to 1–2 seconds. To make the Mac more responsive, keep `OLLAMA_CONCURRENCY=1` and use `OLLAMA_MODEL=llama3.2`, the fastest option. `ollama ps` shows whether the model is loaded and whether it's using the GPU.
- **Not sure which settings are being used?** Run `python app.py --check`. It shows the `.env` file it reads, every setting, and whether Ollama and your model are ready. Settings in `.env` always win over anything set in the Terminal. After editing `.env`, restart the app.
- **`AUTHENTICATIONFAILED` / login error:** use the App Password, not your normal password. Also check that IMAP is on: Gmail → Settings → See all settings → Forwarding and POP/IMAP.
- **"Ollama isn't running":** open the Ollama app, or run `ollama serve`, then restart the tracker.
- **"model … is not downloaded":** run `ollama pull qwen2.5:7b`, or set `OLLAMA_MODEL` to a model you have. `ollama list` shows which ones you have.
- **The first scan is slow:** that's normal with a local model. Later refreshes only read new mail. `llama3.2` is faster than `qwen2.5:7b` but less accurate.
- **Port already in use:** set `PORT=8090` in `.env`.
- **An email was sorted wrong:** the reason Claude gave for every email is stored in `data/tracker.db` (table `emails`, column `reason`). You can open it with any SQLite viewer.
# job-tracker
