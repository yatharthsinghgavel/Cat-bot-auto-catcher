import asyncio
import json
import os
import random
import re
import subprocess
import sys
import time
import webbrowser
from typing import Dict, Any, Optional

# Ensure UTF-8 output on Windows console for emojis
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

import aiohttp
from aiohttp import web
import discord

CONFIG_FILE = "config.json"

# --- Configuration & Shared State Management ---
class Config:
    def __init__(self):
        self.enabled = True
        self.user_token = ""
        self.target_channel_id = ""
        self.test_channel_id = ""        # dedicated channel for function tests
        self.spawner_user_id = ""
        self.gemini_api_key = ""
        self.inventory_command_id = ""
        self.min_delay_ms = 1000.0
        self.max_delay_ms = 2500.0
        self.cats_caught_total = 0
        self.catalog: Dict[str, Dict[str, Any]] = {}
        self.logs = []
        self.load()

    def load(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.enabled = data.get("enabled", True)
                    self.user_token = data.get("user_token", "")
                    self.target_channel_id = str(data.get("target_channel_id", ""))
                    self.test_channel_id = str(data.get("test_channel_id", ""))
                    self.spawner_user_id = str(data.get("spawner_user_id", ""))
                    self.gemini_api_key = data.get("gemini_api_key", "")
                    self.inventory_command_id = str(data.get("inventory_command_id", ""))
                    self.min_delay_ms = float(data.get("min_delay_ms", 1000.0))
                    self.max_delay_ms = float(data.get("max_delay_ms", 2500.0))
                    self.cats_caught_total = int(data.get("cats_caught_total", 0))
                    self.catalog = data.get("catalog", {})
                    self.logs = data.get("logs", [])
            except Exception as e:
                print(f"[Config] Error loading config.json: {e}")

    def save(self):
        data = {
            "enabled": self.enabled,
            "user_token": self.user_token,
            "target_channel_id": self.target_channel_id,
            "test_channel_id": self.test_channel_id,
            "spawner_user_id": self.spawner_user_id,
            "gemini_api_key": self.gemini_api_key,
            "inventory_command_id": self.inventory_command_id,
            "min_delay_ms": self.min_delay_ms,
            "max_delay_ms": self.max_delay_ms,
            "cats_caught_total": self.cats_caught_total,
            "catalog": self.catalog,
            "logs": self.logs[-40:]
        }
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"[Config] Error saving config.json: {e}")

config = Config()

def log(msg: str):
    timestamp = time.strftime("%H:%M:%S")
    entry = f"[{timestamp}] {msg}"
    config.logs.append(entry)
    if len(config.logs) > 60:
        config.logs.pop(0)
    print(entry)
    config.save()

def clean_emoji(emoji_str: str) -> str:
    if not emoji_str:
        return "≡ƒÉ▒"
    emoji_str = emoji_str.strip()
    if emoji_str.startswith("<:") or emoji_str.startswith("<a:"):
        return "≡ƒÉ▒"
    return emoji_str

# --- Gemini API Verification Engine ---
class GeminiVerifier:
    @staticmethod
    async def verify_and_parse_catch(message_content: str, my_username: str = "", my_display_name: str = "") -> Optional[Dict[str, Any]]:
        """
        Uses Gemini API (with strict rate limits in mind) to verify catch success,
        check WHO caught the cat, and extract structured details.
        Falls back to Regex if API key is missing or fails.
        """
        if not config.gemini_api_key:
            return GeminiVerifier._regex_fallback(message_content, my_username, my_display_name)

        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash-latest:generateContent?key={config.gemini_api_key}"
        prompt = (
            "Analyze this Discord message from Cat Bot confirming a caught cat.\n"
            f"Target user account names: username='{my_username}', display_name='{my_display_name}'.\n"
            "Determine if someone caught a cat, WHO caught it, and check if the catcher matches the target user.\n"
            "Return JSON only with keys:\n"
            '{"caught": true/false, "caught_by_me": true/false, "catcher_name": str, "cat_name": str, "emoji": str, "count": int, "time_str": str}.\n'
            f"Message: \"{message_content}\""
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}]
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                    if resp.status == 200:
                        res_data = await resp.json()
                        text = res_data['candidates'][0]['content']['parts'][0]['text']
                        json_match = re.search(r'\{.*\}', text, re.DOTALL)
                        if json_match:
                            parsed = json.loads(json_match.group(0))
                            parsed["emoji"] = clean_emoji(parsed.get("emoji", ""))
                            log(f"≡ƒºá [Gemini AI Verification]: Catcher='{parsed.get('catcher_name')}', Cat='{parsed.get('cat_name')}', CaughtByMe={parsed.get('caught_by_me')}")
                            return parsed
                    else:
                        log(f"ΓÜá∩╕Å Gemini API status {resp.status}, falling back to regex.")
        except Exception as e:
            log(f"ΓÜá∩╕Å Gemini API skipped ({e}), falling back to regex.")

        return GeminiVerifier._regex_fallback(message_content, my_username, my_display_name)

    @staticmethod
    def _regex_fallback(content: str, my_username: str = "", my_display_name: str = "") -> Optional[Dict[str, Any]]:
        # Clean custom discord emojis <:name:id> or <a:name:id> out of content for clean parsing
        clean_content = re.sub(r'<a?:\w+:\d+>\s*', '', content)
        
        cought_match = re.search(r'(.+?)\s+cought\s+(.+?)!!!!1!', clean_content, re.IGNORECASE)
        count_match = re.search(r'have\s+(\d+)\s+cats', clean_content, re.IGNORECASE)
        time_match = re.search(r'cought in (.+?)!!!!', clean_content, re.IGNORECASE)

        if cought_match or "cought" in clean_content.lower():
            catcher_name = cought_match.group(1).strip() if cought_match else "User"
            cat_name = cought_match.group(2).strip() if cought_match else "Unknown Cat"
            count = int(count_match.group(1)) if count_match else 1
            time_str = time_match.group(1).strip() if time_match else "N/A"

            # Check if catcher matches our user names
            my_names = [n.lower() for n in [my_username, my_display_name] if n]
            caught_by_me = any(n in catcher_name.lower() or catcher_name.lower() in n for n in my_names) if my_names else True

            return {
                "caught": True,
                "caught_by_me": caught_by_me,
                "catcher_name": catcher_name,
                "cat_name": cat_name,
                "emoji": "≡ƒÉ▒",
                "count": count,
                "time_str": time_str
            }
        return None

# --- Discord Self-Bot Client ---
client_instance: Optional[discord.Client] = None
bot_task: Optional[asyncio.Task] = None

def get_client() -> discord.Client:
    global client_instance
    if client_instance is None or client_instance.is_closed():
        if hasattr(discord, 'Intents'):
            intents = discord.Intents.default()
            client_instance = discord.Client(intents=intents)
        else:
            client_instance = discord.Client()
        register_events(client_instance)
    return client_instance

def register_events(cli: discord.Client):
    @cli.event
    async def on_ready():
        log(f"≡ƒƒó Logged in successfully as {cli.user} (ID: {cli.user.id})")

    @cli.event
    async def on_message(message):
        if not config.enabled:
            return

        # Check channel ID
        if str(message.channel.id) != config.target_channel_id:
            return

        # Check if message is from the Spawner Bot (by ID or author name)
        author_id_str = str(message.author.id)
        author_name_lower = str(message.author.name).lower()
        is_spawner = (
            (config.spawner_user_id and author_id_str == config.spawner_user_id) or
            ("cat bot" in author_name_lower) or
            (message.author.bot and "cat" in author_name_lower)
        )

        if not is_spawner:
            return

        # 1. Cat Spawn Detection
        TRIGGER_PHRASE = 'has appeared! Type "cat" to catch it!'
        if TRIGGER_PHRASE in message.content:
            delay_sec = random.uniform(config.min_delay_ms / 1000.0, config.max_delay_ms / 1000.0)
            log(f"≡ƒÉ╛ Cat appeared in channel! Catching in {delay_sec * 1000:.0f} ms...")
            await asyncio.sleep(delay_sec)

            await message.channel.send("cat")
            log("Γ₧í∩╕Å Sent 'cat' message to channel")
            return

        # 2. Cat Catch Confirmation & CATaLOG Update
        if "cought" in message.content.lower() or "caught" in message.content.lower():
            log(f"≡ƒôÑ Received catch confirmation message: \"{message.content[:80]}...\"")
            
            my_username = cli.user.name if cli and cli.user else ""
            my_display_name = getattr(cli.user, 'display_name', my_username) if cli and cli.user else ""

            # Verify catch using Gemini API (with regex fallback)
            result = await GeminiVerifier.verify_and_parse_catch(message.content, my_username, my_display_name)
            
            if result and result.get("caught"):
                catcher = result.get("catcher_name", "Unknown")
                caught_by_me = result.get("caught_by_me", False)

                if not caught_by_me:
                    log(f"Γä╣∩╕Å Cat caught by another user ({catcher}). Skipping CATaLOG update.")
                    return

                cat_name = result.get("cat_name", "Mystery Cat")
                emoji = clean_emoji(result.get("emoji", "≡ƒÉ▒"))
                count = result.get("count", 1)
                time_taken = result.get("time_str", "")

                config.cats_caught_total += 1

                # Update CATaLOG for our user
                if cat_name not in config.catalog:
                    config.catalog[cat_name] = {
                        "emoji": emoji,
                        "count": count,
                        "last_caught": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "catch_times": [time_taken] if time_taken else []
                    }
                else:
                    config.catalog[cat_name]["count"] = max(config.catalog[cat_name].get("count", 0) + 1, count)
                    config.catalog[cat_name]["emoji"] = emoji
                    config.catalog[cat_name]["last_caught"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    if time_taken:
                        config.catalog[cat_name].setdefault("catch_times", []).append(time_taken)

                log(f"≡ƒÄë [CATaLOG Updated] You ({catcher}) caught {emoji} {cat_name}! Total of type: {config.catalog[cat_name]['count']} (Time: {time_taken})")
                config.save()

                # Auto-refresh inventory only every 20 catches
                if config.cats_caught_total > 0 and config.cats_caught_total % 20 == 0:
                    log(f"≡ƒöö Reached {config.cats_caught_total} total catches! Refreshing inventory...")
                    asyncio.create_task(trigger_inventory_refresh())

        # 3. Inventory Embed Response Parsing (Pure local deterministic logic, no AI API)
        if len(message.embeds) > 0:
            for embed in message.embeds:
                title = embed.title or ""
                description = embed.description or ""
                author_name = embed.author.name if embed.author else ""
                fields_text = "\n".join([f"{f.name}\n{f.value}" for f in embed.fields])
                
                full_embed_text = f"{title}\n{author_name}\n{description}\n{fields_text}"
                
                # Check if this embed is an inventory response for our user
                my_username = cli.user.name if cli and cli.user else ""
                my_display_name = getattr(cli.user, 'display_name', my_username) if cli and cli.user else ""
                my_names = [n.lower() for n in [my_username, my_display_name] if n]
                
                is_my_inventory = any(n in full_embed_text.lower() for n in my_names) if my_names else True
                
                if ("cats:" in full_embed_text.lower() or "prisms:" in full_embed_text.lower() or "cattlepass" in full_embed_text.lower()) and is_my_inventory:
                    log(f"≡ƒôª [Inventory Sync] Processing inventory embed for {my_username}...")
                    
                    lines = full_embed_text.split('\n')
                    skip_keywords = ['achievements', 'cats', 'value', 'prisms', 'cattlepass', 'fastest', 'slowest', 'unread', 'plush', 'level']
                    updated_count = 0
                    
                    for line in lines:
                        line_str = line.strip()
                        # Match lines: <:emoji:id> **CatName** count (e.g. <:nicecat:...> **Nice** 3)
                        m = re.search(r'^(?:<a?:\w+:\d+>|[^\w\s\d]+)?\s*\*?\*?([A-Za-z0-9\s_-]+?)\*?\*?\s+(\d+)\s*$', line_str)
                        if m:
                            raw_cat_name = m.group(1).strip()
                            count = int(m.group(2))
                            
                            # Filter out non-cat stats
                            if any(k in raw_cat_name.lower() for k in skip_keywords):
                                continue
                                
                            # Standardize cat name (e.g. 'Nice' -> 'Nice cat')
                            full_cat_name = raw_cat_name if 'cat' in raw_cat_name.lower() else f"{raw_cat_name} cat"
                            
                            config.catalog[full_cat_name] = {
                                "emoji": "≡ƒÉ▒",
                                "count": count,
                                "last_caught": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "catch_times": config.catalog.get(full_cat_name, {}).get("catch_times", [])
                            }
                            updated_count += 1

                    config.save()
                    log(f"Γ£à CATaLOG synchronized! Updated {updated_count} cat types from official inventory.")
                    return

async def trigger_inventory_refresh():
    cli = get_client()
    if not cli or not cli.is_ready():
        log("ΓÜá∩╕Å Cannot refresh inventory: Discord bot client is not connected.")
        return

    try:
        channel_id = int(config.target_channel_id)
        channel = cli.get_channel(channel_id)
        if not channel:
            channel = await cli.fetch_channel(channel_id)

        if channel:
            commands = await channel.application_commands()
            target_cmd = next((c for c in commands if str(c.id) == config.inventory_command_id), None)
            if target_cmd:
                await target_cmd(channel=channel)
                log(f"≡ƒöä Triggered inventory command ({config.inventory_command_id}) in channel")
            else:
                log(f"ΓÜá∩╕Å Inventory command ID {config.inventory_command_id} not found in channel commands.")
        else:
            log("ΓÜá∩╕Å Target channel not accessible.")
    except Exception as e:
        log(f"ΓÜá∩╕Å Inventory refresh error: {e}")

async def start_discord_bot():
    global bot_task, client_instance
    token = config.user_token.strip().strip('"').strip("'")
    if token.startswith("Bot "):
        token = token[4:].strip()

    if not token:
        log("ΓÅ╕∩╕Å No Discord user token configured. Please enter your user token in the Dashboard.")
        return

    cli = get_client()
    try:
        log("≡ƒÜÇ Starting Discord self-bot connection...")
        await cli.start(token)
    except discord.errors.LoginFailure:
        log("Γ¥î Discord Login Error: Improper token passed! Please check your user token in the Dashboard.")
    except Exception as e:
        log(f"Γ¥î Discord Connection Error: {e}")

def launch_discord_bot_in_background():
    global bot_task
    if bot_task is None or bot_task.done():
        bot_task = asyncio.create_task(start_discord_bot())

# --- Brave Browser Launcher ---
def launch_brave():
    brave_paths = [
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        os.path.expanduser(r"~\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe")
    ]
    for path in brave_paths:
        if os.path.exists(path):
            try:
                subprocess.Popen([path, "http://localhost:8080"])
                log(f"≡ƒªü Opened Dashboard in Brave Browser ({path})")
                return True
            except Exception as e:
                log(f"Failed launching Brave at {path}: {e}")
    
    webbrowser.open("http://localhost:8080")
    log("≡ƒîÉ Opened Dashboard in default web browser")
    return False

# --- Web Dashboard Server ---
async def handle_index(request):
    status_text = "ACTIVE" if config.enabled else "PAUSED"
    status_color = "#22c55e" if config.enabled else "#ef4444"
    bot_connected = client_instance.is_ready() if (client_instance and client_instance.is_ready()) else False
    conn_text = "CONNECTED" if bot_connected else "DISCONNECTED"
    conn_color = "#22c55e" if bot_connected else "#ef4444"

    # Build Console Logs HTML
    logs_html = "".join(f"<div class='log-line'>{l}</div>" for l in reversed(config.logs))

    # Build CATaLOG Cards HTML
    catalog_cards = ""
    if not config.catalog:
        catalog_cards = "<div class='empty-catalog'>No cats caught yet. Start auto-catcher to populate your CATaLOG! ≡ƒÉ╛</div>"
    else:
        for name, info in config.catalog.items():
            catalog_cards += f"""
            <div class="cat-card">
                <div class="cat-emoji">{info.get('emoji', '≡ƒÉ▒')}</div>
                <div class="cat-name">{name}</div>
                <div class="cat-count">Caught: <span>{info.get('count', 0)}</span></div>
                <div class="cat-time">Last: {info.get('last_caught', 'N/A')}</div>
            </div>
            """

    html = f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>≡ƒÉ▒ Cat Catcher & CATaLOG Dashboard</title>
        <meta http-equiv="refresh" content="4">
        <style>
            :root {{
                --bg-main: #0b0f19;
                --card-bg: #151c2c;
                --card-border: #232d42;
                --accent-blue: #3b82f6;
                --accent-green: #22c55e;
                --accent-red: #ef4444;
                --text-main: #f8fafc;
                --text-muted: #94a3b8;
            }}
            * {{ box-sizing: border-box; }}
            body {{
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
                background-color: var(--bg-main);
                color: var(--text-main);
                margin: 0;
                padding: 1.5rem;
            }}
            .header {{
                display: flex;
                align-items: center;
                justify-content: space-between;
                margin-bottom: 1.5rem;
                padding-bottom: 1rem;
                border-bottom: 1px solid var(--card-border);
            }}
            .header h1 {{ margin: 0; font-size: 1.6rem; display: flex; align-items: center; gap: 0.5rem; }}
            .header-actions {{ display: flex; gap: 0.75rem; }}

            .card {{
                background: var(--card-bg);
                border: 1px solid var(--card-border);
                border-radius: 12px;
                padding: 1.25rem;
                margin-bottom: 1.5rem;
                box-shadow: 0 4px 12px rgba(0, 0, 0, 0.25);
            }}
            .grid-stats {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
                gap: 1rem;
            }}
            .stat-box {{
                background: #0f172a;
                border-radius: 8px;
                padding: 1rem;
                border: 1px solid #1e293b;
            }}
            .stat-title {{ font-size: 0.85rem; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.5px; }}
            .stat-val {{ font-size: 1.8rem; font-weight: bold; margin-top: 0.4rem; }}
            
            .btn {{
                background: var(--accent-blue);
                color: white;
                border: none;
                padding: 0.6rem 1.2rem;
                border-radius: 8px;
                cursor: pointer;
                font-weight: 600;
                font-size: 0.9rem;
                transition: opacity 0.2s, transform 0.1s;
                display: inline-flex;
                align-items: center;
                gap: 0.4rem;
                text-decoration: none;
            }}
            .btn:hover {{ opacity: 0.9; transform: translateY(-1px); }}
            .btn-toggle {{ background: {'var(--accent-red)' if config.enabled else 'var(--accent-green)'}; }}
            .btn-secondary {{ background: #334155; }}
            
            .form-grid {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
                gap: 1.25rem;
            }}
            .form-group {{ display: flex; flex-direction: column; gap: 0.4rem; }}
            .form-group label {{ font-size: 0.85rem; font-weight: 600; color: var(--text-muted); }}
            input {{
                background: #0f172a;
                border: 1px solid #334155;
                color: white;
                padding: 0.6rem 0.8rem;
                border-radius: 6px;
                font-size: 0.9rem;
            }}
            input:focus {{ outline: none; border-color: var(--accent-blue); }}
            
            /* CATaLOG Grid */
            .catalog-grid {{
                display: grid;
                grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
                gap: 1rem;
                margin-top: 1rem;
            }}
            .cat-card {{
                background: #0f172a;
                border: 1px solid #1e293b;
                border-radius: 10px;
                padding: 1rem;
                text-align: center;
                transition: transform 0.2s;
            }}
            .cat-card:hover {{ transform: translateY(-2px); border-color: var(--accent-blue); }}
            .cat-emoji {{ font-size: 2.5rem; margin-bottom: 0.2rem; }}
            .cat-name {{ font-weight: bold; font-size: 1rem; color: #f1f5f9; }}
            .cat-count {{ margin-top: 0.4rem; font-size: 0.9rem; color: var(--text-muted); }}
            .cat-count span {{ color: var(--accent-green); font-weight: bold; font-size: 1.1rem; }}
            .cat-time {{ font-size: 0.75rem; color: #64748b; margin-top: 0.2rem; }}
            .empty-catalog {{ color: var(--text-muted); padding: 1.5rem 0; font-style: italic; }}

            /* Console Logs */
            .logs-container {{
                background: #020617;
                font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
                padding: 1rem;
                border-radius: 8px;
                height: 260px;
                overflow-y: auto;
                line-height: 1.6;
                color: #a7f3d0;
                border: 1px solid #1e293b;
                font-size: 0.85rem;
            }}
            .log-line {{ border-bottom: 1px dashed #0f172a; padding: 0.1rem 0; }}

            /* Testing section */
            .test-grid {{
                display: grid;
                grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
                gap: 0.75rem;
                margin-top: 1rem;
            }}
            .test-btn {{
                background: #1e3a5f;
                color: #93c5fd;
                border: 1px solid #2563eb;
                padding: 0.65rem 1rem;
                border-radius: 8px;
                cursor: pointer;
                font-weight: 600;
                font-size: 0.85rem;
                transition: background 0.15s, transform 0.1s;
                display: flex;
                align-items: center;
                gap: 0.4rem;
                width: 100%;
                justify-content: center;
            }}
            .test-btn:hover {{ background: #1d4ed8; color: white; transform: translateY(-1px); }}
            .test-channel-row {{ display: flex; gap: 0.75rem; align-items: flex-end; margin-bottom: 0.5rem; flex-wrap: wrap; }}
            .test-channel-row .form-group {{ flex: 1; min-width: 220px; }}
        </style>
    </head>
    <body>

        <div class="header">
            <h1>≡ƒÉ▒ Cat Catcher & CATaLOG Dashboard</h1>
            <div class="header-actions">
                <form action="/action" method="POST" style="display:inline;">
                    <button class="btn btn-secondary" type="submit" name="action" value="force_send_cat">
                        ΓÜí Send "cat" Now
                    </button>
                </form>
                <form action="/action" method="POST" style="display:inline;">
                    <button class="btn btn-secondary" type="submit" name="action" value="launch_brave">
                        ≡ƒªü Open in Brave
                    </button>
                </form>
                <form action="/action" method="POST" style="display:inline;">
                    <button class="btn btn-toggle" type="submit" name="action" value="toggle">
                        {'ΓÅ╕∩╕Å Pause Bot' if config.enabled else 'Γû╢∩╕Å Resume Bot'}
                    </button>
                </form>
            </div>
        </div>

        <!-- Status & High-level Stats -->
        <div class="card grid-stats">
            <div class="stat-box">
                <div class="stat-title">Auto-Catcher Status</div>
                <div class="stat-val" style="color: {status_color};">{status_text}</div>
            </div>
            <div class="stat-box">
                <div class="stat-title">Discord Connection</div>
                <div class="stat-val" style="color: {conn_color};">{conn_text}</div>
            </div>
            <div class="stat-box">
                <div class="stat-title">Total Cats Caught</div>
                <div class="stat-val">{config.cats_caught_total}</div>
            </div>
            <div class="stat-box">
                <div class="stat-title">Catch Delay Range</div>
                <div class="stat-val" style="font-size: 1.4rem;">{config.min_delay_ms:.0f} - {config.max_delay_ms:.0f} ms</div>
            </div>
        </div>

        <!-- Config & Credentials Controls -->
        <div class="card">
            <h3>ΓÜÖ∩╕Å Dynamic Bot & Channel Configuration</h3>
            <form action="/update_config" method="POST">
                <div class="form-grid">
                    <div class="form-group">
                        <label>Discord User Token</label>
                        <input type="password" name="user_token" value="{config.user_token}" placeholder="Paste raw user token">
                    </div>
                    <div class="form-group">
                        <label>Target Channel ID</label>
                        <input type="text" name="target_channel_id" value="{config.target_channel_id}" placeholder="e.g. 1528025671576584352">
                    </div>
                    <div class="form-group">
                        <label>Spawner Bot User ID</label>
                        <input type="text" name="spawner_user_id" value="{config.spawner_user_id}" placeholder="e.g. 966695034340663367">
                    </div>
                    <div class="form-group">
                        <label>Gemini API Key (for catch verification)</label>
                        <input type="password" name="gemini_api_key" value="{config.gemini_api_key}" placeholder="Paste Gemini API key">
                    </div>
                    <div class="form-group">
                        <label>Inventory Slash Command ID</label>
                        <input type="text" name="inventory_command_id" value="{config.inventory_command_id}" placeholder="1345374182094930045">
                    </div>
                    <div class="form-group">
                        <label>Min Delay (ms)</label>
                        <input type="number" name="min_delay_ms" value="{int(config.min_delay_ms)}" min="100" max="10000">
                    </div>
                    <div class="form-group">
                        <label>Max Delay (ms)</label>
                        <input type="number" name="max_delay_ms" value="{int(config.max_delay_ms)}" min="100" max="10000">
                    </div>
                </div>
                <div style="margin-top: 1.25rem; display: flex; justify-content: flex-end;">
                    <button class="btn" type="submit">≡ƒÆ╛ Save Settings & Restart Bot Connection</button>
                </div>
            </form>
        </div>

        <!-- Testing Panel -->
        <div class="card">
            <h3>≡ƒº¬ Function Testing</h3>
            <p style="color: var(--text-muted); font-size: 0.85rem; margin: 0 0 0.75rem;">
                All tests run in the test channel below ΓÇö never touches your catching channels.
            </p>
            <form action="/test_action" method="POST">
                <div class="test-channel-row">
                    <div class="form-group">
                        <label>Test Channel ID <span style="font-weight:400;color:#64748b;">(required)</span></label>
                        <input type="text" name="test_channel_id" value="{config.test_channel_id}"
                               placeholder="e.g. 1234567890123456789"
                               style="{'border-color:#ef4444;' if not config.test_channel_id else ''}">
                    </div>
                </div>
                {'<p style="color:#ef4444;font-size:0.8rem;margin:0 0 0.75rem;">ΓÜá∩╕Å Set a test channel ID first.</p>' if not config.test_channel_id else ''}
                <div class="test-grid">
                    <button class="test-btn" type="submit" name="action" value="test_send_cat">
                        ΓÜí Test: Send Cat
                        <span style="font-size:0.75rem;opacity:0.7;display:block;">sends one "cat" immediately</span>
                    </button>
                    <button class="test-btn" type="submit" name="action" value="test_delay">
                        ΓÅ▒∩╕Å Test: Delay Timer
                        <span style="font-size:0.75rem;opacity:0.7;display:block;">waits {int(config.min_delay_ms)}ΓÇô{int(config.max_delay_ms)} ms then sends</span>
                    </button>
                    <button class="test-btn" type="submit" name="action" value="test_burst">
                        ≡ƒÜ¿ Test: Priority Burst
                        <span style="font-size:0.75rem;opacity:0.7;display:block;">6 rapid "cat"s at 80 ms intervals</span>
                    </button>
                    <button class="test-btn" type="submit" name="action" value="test_inventory">
                        ≡ƒôª Test: Inventory Refresh
                        <span style="font-size:0.75rem;opacity:0.7;display:block;">triggers /inventory slash command</span>
                    </button>
                </div>
            </form>
        </div>

        <!-- Sarcastic CATaLOG -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 0.5rem;">
                <h3 style="margin: 0;">≡ƒôû CATaLOG (Caught Cats Collection)</h3>
                <div style="display: flex; gap: 0.5rem;">
                    <form action="/action" method="POST" style="display:inline;">
                        <button class="btn btn-secondary" type="submit" name="action" value="refresh_inventory">
                            ≡ƒöä Refresh Inventory
                        </button>
                    </form>
                    <form action="/action" method="POST" style="display:inline;" onsubmit="return confirm('Are you sure you want to clear your local CATaLOG collection data?');">
                        <button class="btn" type="submit" name="action" value="clear_catalog" style="background: #ef4444;">
                            ≡ƒùæ∩╕Å Clear CATaLOG
                        </button>
                    </form>
                </div>
            </div>
            <div class="catalog-grid">
                {catalog_cards}
            </div>
        </div>

        <!-- Live Activity Console Log -->
        <div class="card">
            <h3>≡ƒô£ Live Console Log</h3>
            <div class="logs-container">
                {logs_html}
            </div>
        </div>

    </body>
    </html>
    """
    return web.Response(text=html, content_type='text/html')

async def handle_update_config(request):
    data = await request.post()
    config.user_token = data.get('user_token', '').strip()
    config.target_channel_id = data.get('target_channel_id', '').strip()
    config.test_channel_id = data.get('test_channel_id', config.test_channel_id).strip()
    config.spawner_user_id = data.get('spawner_user_id', '').strip()
    config.gemini_api_key = data.get('gemini_api_key', '').strip()
    config.inventory_command_id = data.get('inventory_command_id', '').strip()

    try:
        config.min_delay_ms = float(data.get('min_delay_ms', 1000))
        config.max_delay_ms = float(data.get('max_delay_ms', 2500))
    except ValueError:
        pass

    config.save()
    log("≡ƒÆ╛ Configuration updated from Dashboard.")

    # Restart Discord bot client if token is provided
    global client_instance, bot_task
    if client_instance and client_instance.is_ready():
        log("≡ƒöä Closing existing Discord connection to apply new settings...")
        await client_instance.close()

    launch_discord_bot_in_background()

    return web.HTTPFound('/')

async def force_send_cat():
    cli = get_client()
    if not cli or not cli.is_ready():
        log("ΓÜá∩╕Å Cannot send 'cat': Discord bot client is not connected.")
        return
    try:
        channel_id = int(config.target_channel_id)
        channel = cli.get_channel(channel_id)
        if not channel:
            channel = await cli.fetch_channel(channel_id)
        if channel:
            await channel.send("cat")
            log("ΓÜí Force sent 'cat' to channel!")
        else:
            log("ΓÜá∩╕Å Target channel not accessible.")
    except Exception as e:
        log(f"ΓÜá∩╕Å Error sending 'cat': {e}")

async def get_test_channel():
    """Fetch the configured test channel, logging an error if not set up."""
    if not config.test_channel_id:
        log("ΓÜá∩╕Å [Test] No test channel configured. Set one in the Testing section.")
        return None
    cli = get_client()
    if not cli or not cli.is_ready():
        log("ΓÜá∩╕Å [Test] Discord bot is not connected.")
        return None
    try:
        ch = cli.get_channel(int(config.test_channel_id))
        if not ch:
            ch = await cli.fetch_channel(int(config.test_channel_id))
        return ch
    except Exception as e:
        log(f"ΓÜá∩╕Å [Test] Could not fetch test channel: {e}")
        return None

async def test_send_cat():
    ch = await get_test_channel()
    if not ch:
        return
    await ch.send("cat")
    log(f"≡ƒº¬ [Test] Sent 'cat' to #{getattr(ch, 'name', ch.id)}")

async def test_burst():
    ch = await get_test_channel()
    if not ch:
        return
    burst_count = 6
    label = getattr(ch, 'name', str(ch.id))
    log(f"≡ƒº¬ [Test] Starting priority burst ({burst_count} messages) in #{label}...")
    for i in range(1, burst_count + 1):
        await ch.send("cat")
        log(f"≡ƒº¬ [Test] Burst attempt {i}/{burst_count}")
        await asyncio.sleep(0.08)
    log(f"≡ƒº¬ [Test] Burst complete in #{label}")

async def test_delay():
    ch = await get_test_channel()
    if not ch:
        return
    delay_sec = random.uniform(config.min_delay_ms / 1000.0, config.max_delay_ms / 1000.0)
    label = getattr(ch, 'name', str(ch.id))
    log(f"≡ƒº¬ [Test] Simulating catch delay ({delay_sec * 1000:.0f} ms) then sending 'cat' to #{label}...")
    await asyncio.sleep(delay_sec)
    await ch.send("cat")
    log(f"≡ƒº¬ [Test] Delay test complete ΓÇö sent after {delay_sec * 1000:.0f} ms")

async def test_inventory():
    ch = await get_test_channel()
    if not ch:
        return
    label = getattr(ch, 'name', str(ch.id))
    log(f"≡ƒº¬ [Test] Triggering inventory refresh in #{label}...")
    cli = get_client()
    try:
        commands = await ch.application_commands()
        target_cmd = next((c for c in commands if str(c.id) == config.inventory_command_id), None)
        if target_cmd:
            await target_cmd(channel=ch)
            log(f"≡ƒº¬ [Test] Inventory command triggered in #{label}")
        else:
            log(f"≡ƒº¬ [Test] Inventory command ID {config.inventory_command_id} not found in #{label}")
    except Exception as e:
        log(f"≡ƒº¬ [Test] Inventory test error: {e}")

async def handle_test_action(request):
    data = await request.post()
    # Save test channel ID if submitted
    new_test_ch = data.get('test_channel_id', '').strip()
    if new_test_ch:
        config.test_channel_id = new_test_ch
        config.save()

    action = data.get('action', '')
    if not config.test_channel_id:
        log("ΓÜá∩╕Å [Test] Please set a test channel ID before running tests.")
        return web.HTTPFound('/')

    if action == 'test_send_cat':
        asyncio.create_task(test_send_cat())
    elif action == 'test_burst':
        asyncio.create_task(test_burst())
    elif action == 'test_delay':
        asyncio.create_task(test_delay())
    elif action == 'test_inventory':
        asyncio.create_task(test_inventory())

    return web.HTTPFound('/')

async def handle_action(request):
    data = await request.post()
    action = data.get('action')

    if action == 'toggle':
        config.enabled = not config.enabled
        log(f"Bot {'RESUMED' if config.enabled else 'PAUSED'} via Dashboard")
    elif action == 'refresh_inventory':
        log("≡ƒöä Manual inventory refresh requested...")
        asyncio.create_task(trigger_inventory_refresh())
    elif action == 'clear_catalog':
        config.catalog = {}
        config.cats_caught_total = 0
        config.save()
        log("≡ƒùæ∩╕Å CATaLOG data cleared. Fetching clean inventory from Discord...")
        asyncio.create_task(trigger_inventory_refresh())
    elif action == 'force_send_cat':
        log("ΓÜí Force 'cat' send requested...")
        asyncio.create_task(force_send_cat())
    elif action == 'launch_brave':
        launch_brave()

    return web.HTTPFound('/')

# --- Main Application Startup ---
async def main():
    log("==========================================")
    log("≡ƒÉ▒ Cat Catcher & CATaLOG Bot Starting...")
    log("==========================================")

    # 1. Setup local web dashboard server
    app = web.Application()
    app.router.add_get('/', handle_index)
    app.router.add_post('/update_config', handle_update_config)
    app.router.add_post('/action', handle_action)
    app.router.add_post('/test_action', handle_test_action)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 8080)
    await site.start()

    log("≡ƒîÉ Web Dashboard running at: http://localhost:8080")

    # 2. Launch Discord bot if token exists
    if config.user_token:
        launch_discord_bot_in_background()
    else:
        log("≡ƒÆí Please enter your Discord User Token in the dashboard at http://localhost:8080")

    # 3. Auto-open in browser/Brave if configured
    launch_brave()

    # Keep server running
    await asyncio.Event().wait()

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nShutting down bot...")
