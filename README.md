# 😼 Cat Bot Auto-Catcher & CATaLOG Dashboard

A Discord selfbot that automatically catches cats in the **Cat Bot** Discord game. It monitors a channel for cat spawns, sends the catch command with a human-like random delay, tracks every cat you've caught in a live **CATaLOG**, and exposes a local web dashboard for configuration and monitoring.

---

## Features

- **Auto-catch** — detects cat spawn messages and sends `cat` automatically with a configurable random delay
- **CATaLOG tracking** — keeps a persistent record of every cat type caught, including count and last-caught timestamp
- **Live web dashboard** — view stats, logs, and your collection at `http://localhost:8080`; no config file editing required
- **Gemini AI verification** — uses the Gemini 1.5 Flash API to confirm catches and identify the catcher; falls back to regex if the key is missing or the API fails
- **Configurable delay** — set `min_delay_ms` and `max_delay_ms` to mimic human response time
- **Inventory sync** — parses the Cat Bot `/inventory` embed every 20 catches to keep counts authoritative
- **Force-send button** — instantly send `cat` to the target channel from the dashboard or via `send_cat.bat`

---

## Prerequisites

- **Python 3.8+** — [python.org](https://www.python.org/downloads/)
- A **Discord user account token** — this is your personal account token, **not** a bot token (see Discord's client settings or network inspector)
- *(Optional)* A **Gemini API key** for AI-powered catch verification — [Google AI Studio](https://aistudio.google.com/app/apikey)

---

## Setup

1. **Clone the repository**
   ```
   git clone https://github.com/yatharthsinghgavel/Cat-bot-auto-catcher.git
   cd "Cat-bot-auto-catcher"
   ```

2. **Run first-time setup**

   Double-click `setup.bat`, or run manually:
   ```
   python -m venv venv
   .\venv\Scripts\pip install -r requirements.txt
   ```

3. **Start the bot**

   Double-click `run.bat` (or `start.bat`). A console window will open.

4. **Open the dashboard**

   Navigate to `http://localhost:8080` in your browser. It opens automatically in Brave if installed.

5. **Enter your Discord user token**

   Paste your token into the **Discord User Token** field on the dashboard and click **Save Settings & Restart Bot Connection**. The bot connects immediately — no restart needed.

---

## Configuration

All fields are editable live from the dashboard. They are persisted to `config.json` (which is gitignored and never committed).

| Field | Description |
|---|---|
| `user_token` | Your Discord user account token. Required to connect. |
| `target_channel_id` | ID of the Discord channel where Cat Bot operates. |
| `spawner_user_id` | User ID of the Cat Bot spawner account. Used to filter messages. |
| `gemini_api_key` | Gemini API key for AI catch verification. Leave blank to use regex fallback. |
| `inventory_command_id` | Slash command ID of the `/inventory` command in the target channel. |
| `min_delay_ms` | Minimum catch delay in milliseconds (default: 1000). |
| `max_delay_ms` | Maximum catch delay in milliseconds (default: 2500). |

---

## Usage

| Action | How |
|---|---|
| Start the bot | Double-click `run.bat` |
| Open the dashboard | `http://localhost:8080` |
| Force-send `cat` | Click **⚡ Send "cat" Now** on the dashboard, or double-click `send_cat.bat` |
| Pause / resume | Click the **Pause Bot** / **Resume Bot** toggle on the dashboard |
| Refresh inventory | Click **🔄 Refresh Inventory** on the dashboard, or it triggers automatically every 20 catches |

---

## Project Structure

```
cat bot/
├── bot.py              # Main bot + web dashboard server (aiohttp + discord.py-self)
├── send_cat.py         # Standalone script to force-send "cat" once
├── run.bat             # Double-click launcher (uses venv Python)
├── start.bat           # Alternate launcher
├── send_cat.bat        # Launcher for send_cat.py
├── setup.bat           # First-time setup: creates venv and installs dependencies
├── requirements.txt    # Python dependencies (discord.py-self, aiohttp)
├── config.json         # Runtime config — gitignored, never committed
└── test_exploration.py # Property-based exploration tests
```

---

## ⚠️ Disclaimer

**Selfbots violate Discord's Terms of Service.** Using a user account token to automate actions can result in your account being permanently banned. This project is provided for **educational purposes only**. Use at your own risk. The author takes no responsibility for any account actions taken by Discord.

---

## Known Issues

The following issues are known and currently in progress:

- **Count logic** — the `cats_caught_total` counter and per-cat counts can become inconsistent when catch confirmation arrives out of order or inventory sync overrides local counts
- **XSS vulnerability** — cat names and log entries from Discord messages are rendered unescaped into the dashboard HTML, allowing potential cross-site scripting if the Cat Bot sends crafted messages
- **Credential exposure** — the user token and Gemini API key are rendered into dashboard HTML form fields and may be visible in browser developer tools or page source
