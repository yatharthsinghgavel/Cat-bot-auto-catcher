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
        self.target_channel_ids: list = []  # multi-channel list
        self.spawner_user_id = ""
        self.gemini_api_key = ""
        self.inventory_command_id = ""
        self.min_delay_ms = 1000.0
        self.max_delay_ms = 2500.0
        self.cats_caught_total = 0
        self.catalog: Dict[str, Dict[str, Any]] = {}
        self.logs = []
        self.load()

    @property
    def target_channel_id(self) -> str:
        """Backward-compat: return the first channel ID as a string."""
        return self.target_channel_ids[0] if self.target_channel_ids else ""

    def load(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.enabled = data.get("enabled", True)
                    self.user_token = data.get("user_token", "")

                    # Support both old single-ID and new list format
                    if "target_channel_ids" in data:
                        self.target_channel_ids = [str(c) for c in data["target_channel_ids"] if str(c).strip()]
                    elif "target_channel_id" in data:
                        old = str(data["target_channel_id"]).strip()
                        self.target_channel_ids = [old] if old else []
                    else:
                        self.target_channel_ids = []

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
            "target_channel_ids": self.target_channel_ids,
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

# --- Priority Cat Tiers ---
# ONLY these cats trigger aggressive burst mode
PRIORITY_CATS = {
    "professor",
    "divine",
    "real",
    "ultimate",
    "egirl",
}

PRIORITY_BURST_COUNT = 6       # total "cat" messages to send
PRIORITY_RETRY_DELAY = 0.08    # 80 ms between each — just above Discord rate limit

def get_cat_priority(spawn_message: str) -> bool:
    """Return True if this spawn message is a priority cat."""
    lower = spawn_message.lower()
    return any(name in lower for name in PRIORITY_CATS)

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
        return "🐱"
    emoji_str = emoji_str.strip()
    if emoji_str.startswith("<:") or emoji_str.startswith("<a:"):
        return "🐱"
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
                            log(f"🧠 [Gemini AI Verification]: Catcher='{parsed.get('catcher_name')}', Cat='{parsed.get('cat_name')}', CaughtByMe={parsed.get('caught_by_me')}")
                            return parsed
                    else:
                        log(f"⚠️ Gemini API status {resp.status}, falling back to regex.")
        except Exception as e:
            log(f"⚠️ Gemini API skipped ({e}), falling back to regex.")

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
                "emoji": "🐱",
                "count": count,
                "time_str": time_str
            }
        return None

# --- Discord Self-Bot Client ---
client_instance: Optional[discord.Client] = None
bot_task: Optional[asyncio.Task] = None

# Per-channel pending-catch tracking: {channel_id_str: asyncio.Task}
# A task is stored here after we send "cat" and cancelled/cleared when our
# confirmation arrives. If the task fires it means no confirmation came → retry.
_pending_catch_tasks: Dict[str, asyncio.Task] = {}

# Track the message ID of the last "cat" we sent per channel: {channel_id_str: message_id_int}
# Used by on_raw_reaction_add to detect Cat Bot reacting to our message without
# sending a catch confirmation.
_sent_cat_message_ids: Dict[str, int] = {}

def get_client() -> discord.Client:
    global client_instance
    if client_instance is None or client_instance.is_closed():
        if hasattr(discord, 'Intents'):
            intents = discord.Intents.default()
            intents.reactions = True   # needed for on_raw_reaction_add
            client_instance = discord.Client(intents=intents)
        else:
            client_instance = discord.Client()
        register_events(client_instance)
    return client_instance

def register_events(cli: discord.Client):
    @cli.event
    async def on_ready():
        log(f"🟢 Logged in successfully as {cli.user} (ID: {cli.user.id})")

    @cli.event
    async def on_message(message):
        if not config.enabled:
            return

        # Check channel ID — must be one of the configured catching channels
        if str(message.channel.id) not in config.target_channel_ids:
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

        channel_id_str = str(message.channel.id)
        channel_label = getattr(message.channel, 'name', channel_id_str)

        async def send_cat_with_delay(delay_sec: float, reason: str = "", arm_retry: bool = True):
            """Send 'cat' after delay_sec, then optionally arm a retry timer."""
            await asyncio.sleep(delay_sec)
            sent_msg = await message.channel.send("cat")
            # Remember this message ID so on_raw_reaction_add can match it
            _sent_cat_message_ids[channel_id_str] = sent_msg.id
            log(f"➡️ Sent 'cat' to #{channel_label}{(' (' + reason + ')') if reason else ''}")

            if not arm_retry:
                return

            # Arm retry: if our confirmation doesn't arrive within half the delay +
            # a 5 s buffer, send one more "cat" (half the original delay).
            half_delay = delay_sec / 2.0

            async def retry_if_no_confirmation():
                # Wait 3 seconds — enough for a real confirmation to arrive
                await asyncio.sleep(3.0)
                if _pending_catch_tasks.get(channel_id_str) is asyncio.current_task():
                    log(f"⚠️ No catch confirmation received for #{channel_label} after 3s. Retrying immediately...")
                    await message.channel.send("cat")
                    log(f"🔁 Retry 'cat' sent to #{channel_label}")
                    _pending_catch_tasks.pop(channel_id_str, None)

            retry_task = asyncio.create_task(retry_if_no_confirmation())
            _pending_catch_tasks[channel_id_str] = retry_task

        # 1. Cat Spawn Detection
        TRIGGER_PHRASE = 'has appeared! Type "cat" to catch it!'
        if TRIGGER_PHRASE in message.content:
            is_priority = get_cat_priority(message.content)

            if is_priority:
                # --- PRIORITY MODE: burst immediately ---
                log(f"🚨 PRIORITY cat in #{channel_label}! Firing {PRIORITY_BURST_COUNT} rapid attempts NOW...")

                # Cancel any existing pending retry
                old_task = _pending_catch_tasks.pop(channel_id_str, None)
                if old_task and not old_task.done():
                    old_task.cancel()

                # Send the FIRST "cat" right now, synchronously — fastest possible
                sent_msg = await message.channel.send("cat")
                _sent_cat_message_ids[channel_id_str] = sent_msg.id
                log(f"⚡ Priority attempt 1/{PRIORITY_BURST_COUNT} in #{channel_label}")

                # Fire remaining attempts in the background
                async def priority_burst():
                    for attempt in range(2, PRIORITY_BURST_COUNT + 1):
                        await asyncio.sleep(PRIORITY_RETRY_DELAY)
                        # Stop if confirmation already received (sentinel -1)
                        if _sent_cat_message_ids.get(channel_id_str) == -1:
                            log(f"✅ Priority burst stopped early — already caught in #{channel_label}")
                            break
                        sent = await message.channel.send("cat")
                        _sent_cat_message_ids[channel_id_str] = sent.id
                        log(f"⚡ Priority attempt {attempt}/{PRIORITY_BURST_COUNT} in #{channel_label}")

                asyncio.create_task(priority_burst())
            else:
                # --- NORMAL MODE ---
                delay_sec = random.uniform(config.min_delay_ms / 1000.0, config.max_delay_ms / 1000.0)
                log(f"🐾 Cat appeared in #{channel_label}! Catching in {delay_sec * 1000:.0f} ms...")
                await send_cat_with_delay(delay_sec)
            return

        # 2. Cat Catch Confirmation & CATaLOG Update
        if "cought" in message.content.lower() or "caught" in message.content.lower():
            # Ignore "Late catchers" consolation messages — they are not real catch events
            if "late" in message.content.lower() and "catchers" in message.content.lower():
                log(f"⏭️ Ignoring late-catchers consolation message in #{channel_label}")
                return

            log(f"📥 Received catch confirmation message: \"{message.content[:80]}...\"")

            my_username = cli.user.name if cli and cli.user else ""
            my_display_name = getattr(cli.user, 'display_name', my_username) if cli and cli.user else ""

            # Verify catch using Gemini API (with regex fallback)
            result = await GeminiVerifier.verify_and_parse_catch(message.content, my_username, my_display_name)

            if result and result.get("caught"):
                catcher = result.get("catcher_name", "Unknown")
                caught_by_me = result.get("caught_by_me", False)

                if not caught_by_me:
                    log(f"ℹ️ Cat caught by another user ({catcher}). Sending 'cat' in #{channel_label}...")

                    # Cancel any existing pending retry for this channel (the previous
                    # cat was caught by someone else, a new cat will spawn soon anyway)
                    old_task = _pending_catch_tasks.pop(channel_id_str, None)
                    if old_task and not old_task.done():
                        old_task.cancel()

                    # Send "cat" with normal delay — no retry needed, we're just
                    # pre-positioning for the next spawn, not trying to catch this one.
                    delay_sec = random.uniform(config.min_delay_ms / 1000.0, config.max_delay_ms / 1000.0)
                    await send_cat_with_delay(delay_sec, reason="other user caught", arm_retry=False)
                    return

                # --- Caught by me: clear the pending retry and update CATaLOG ---
                old_task = _pending_catch_tasks.pop(channel_id_str, None)
                if old_task and not old_task.done():
                    old_task.cancel()
                # Sentinel -1 signals priority_catch() to stop its burst loop
                _sent_cat_message_ids[channel_id_str] = -1

                cat_name = result.get("cat_name", "Mystery Cat")
                emoji = clean_emoji(result.get("emoji", "🐱"))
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

                log(f"🎉 [CATaLOG Updated] You ({catcher}) caught {emoji} {cat_name}! Total of type: {config.catalog[cat_name]['count']} (Time: {time_taken})")
                config.save()

                # Auto-refresh inventory only every 20 catches
                if config.cats_caught_total > 0 and config.cats_caught_total % 20 == 0:
                    log(f"🔔 Reached {config.cats_caught_total} total catches! Refreshing inventory...")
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
                    log(f"📦 [Inventory Sync] Processing inventory embed for {my_username}...")
                    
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
                                "emoji": "🐱",
                                "count": count,
                                "last_caught": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "catch_times": config.catalog.get(full_cat_name, {}).get("catch_times", [])
                            }
                            updated_count += 1

                    config.save()
                    log(f"✅ CATaLOG synchronized! Updated {updated_count} cat types from official inventory.")
                    return

    @cli.event
    async def on_raw_reaction_add(payload):
        """
        Fires whenever any reaction is added to any message.
        If Cat Bot reacts to the last 'cat' message we sent in a catching channel,
        but we never received a catch confirmation, it means Cat Bot saw our message
        but the cat was already gone — retry with half the normal delay.
        """
        if not config.enabled:
            return

        channel_id_str = str(payload.channel_id)

        # Only care about our catching channels
        if channel_id_str not in config.target_channel_ids:
            return

        # Only care about reactions from Cat Bot (spawner)
        reactor_id_str = str(payload.user_id)
        is_cat_bot_reaction = (
            config.spawner_user_id and reactor_id_str == config.spawner_user_id
        )
        if not is_cat_bot_reaction:
            return

        # Only care if it's reacting to our last sent "cat" message
        our_msg_id = _sent_cat_message_ids.get(channel_id_str)
        if not our_msg_id or payload.message_id != our_msg_id:
            return

        # If a pending retry task is already armed, let it handle things
        existing_task = _pending_catch_tasks.get(channel_id_str)
        if existing_task and not existing_task.done():
            return

        # Cat Bot reacted to our "cat" but sent no confirmation — retry now
        channel_label = channel_id_str
        try:
            cli2 = get_client()
            ch = cli2.get_channel(payload.channel_id)
            if not ch:
                ch = await cli2.fetch_channel(payload.channel_id)
            if ch:
                channel_label = getattr(ch, 'name', channel_id_str)
                # Send immediately — just a 50ms buffer for any in-flight confirmation
                log(f"👀 Cat Bot reacted to our 'cat' in #{channel_label} but no confirmation — retrying immediately...")
                await asyncio.sleep(0.05)
                # Only send if still no confirmation arrived during the sleep
                if _sent_cat_message_ids.get(channel_id_str) == our_msg_id:
                    sent_msg = await ch.send("cat")
                    _sent_cat_message_ids[channel_id_str] = sent_msg.id
                    log(f"🔁 Retry 'cat' sent to #{channel_label} (reaction-triggered)")
        except Exception as e:
            log(f"⚠️ Reaction-triggered retry error for channel {channel_id_str}: {e}")

async def trigger_inventory_refresh():
    """Trigger the inventory slash command in every configured catching channel."""
    cli = get_client()
    if not cli or not cli.is_ready():
        log("⚠️ Cannot refresh inventory: Discord bot client is not connected.")
        return

    if not config.target_channel_ids:
        log("⚠️ No catching channels configured.")
        return

    for ch_id_str in config.target_channel_ids:
        try:
            channel_id = int(ch_id_str)
            channel = cli.get_channel(channel_id)
            if not channel:
                channel = await cli.fetch_channel(channel_id)

            if channel:
                channel_label = getattr(channel, 'name', ch_id_str)
                commands = await channel.application_commands()
                target_cmd = next((c for c in commands if str(c.id) == config.inventory_command_id), None)
                if target_cmd:
                    await target_cmd(channel=channel)
                    log(f"🔄 Triggered inventory command in #{channel_label}")
                else:
                    log(f"⚠️ Inventory command ID {config.inventory_command_id} not found in #{channel_label}.")
            else:
                log(f"⚠️ Channel {ch_id_str} not accessible.")
        except Exception as e:
            log(f"⚠️ Inventory refresh error for channel {ch_id_str}: {e}")

async def start_discord_bot():
    global bot_task, client_instance
    token = config.user_token.strip().strip('"').strip("'")
    if token.startswith("Bot "):
        token = token[4:].strip()

    if not token:
        log("⏸️ No Discord user token configured. Please enter your user token in the Dashboard.")
        return

    cli = get_client()
    try:
        log("🚀 Starting Discord self-bot connection...")
        await cli.start(token)
    except discord.errors.LoginFailure:
        log("❌ Discord Login Error: Improper token passed! Please check your user token in the Dashboard.")
    except Exception as e:
        log(f"❌ Discord Connection Error: {e}")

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
                log(f"🦁 Opened Dashboard in Brave Browser ({path})")
                return True
            except Exception as e:
                log(f"Failed launching Brave at {path}: {e}")
    
    webbrowser.open("http://localhost:8080")
    log("🌐 Opened Dashboard in default web browser")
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

    # Build channel rows HTML for multi-channel manager
    channel_rows_html = ""
    channel_list = config.target_channel_ids if config.target_channel_ids else [""]
    for ch_id in channel_list:
        channel_rows_html += f"""
        <div class="channel-row">
            <input type="text" name="target_channel_ids" value="{ch_id}"
                   placeholder="e.g. 1528025671576584352" class="channel-input">
            <button type="button" class="btn btn-remove-channel" onclick="removeChannelRow(this)" title="Remove channel">✕</button>
        </div>"""

    # Build CATaLOG Cards HTML
    catalog_cards = ""
    if not config.catalog:
        catalog_cards = "<div class='empty-catalog'>No cats caught yet. Start auto-catcher to populate your CATaLOG! 🐾</div>"
    else:
        for name, info in config.catalog.items():
            catalog_cards += f"""
            <div class="cat-card">
                <div class="cat-emoji">{info.get('emoji', '🐱')}</div>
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
        <title>🐱 Cat Catcher & CATaLOG Dashboard</title>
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

            /* Multi-channel manager */
            .channel-manager {{ display: flex; flex-direction: column; gap: 0.5rem; }}
            .channel-row {{ display: flex; gap: 0.5rem; align-items: center; }}
            .channel-input {{ flex: 1; }}
            .btn-remove-channel {{
                background: #7f1d1d;
                color: white;
                border: none;
                padding: 0.4rem 0.7rem;
                border-radius: 6px;
                cursor: pointer;
                font-size: 0.9rem;
                line-height: 1;
                transition: background 0.15s;
            }}
            .btn-remove-channel:hover {{ background: var(--accent-red); }}
            .btn-add-channel {{
                background: #14532d;
                color: white;
                border: none;
                padding: 0.45rem 0.9rem;
                border-radius: 6px;
                cursor: pointer;
                font-size: 0.85rem;
                font-weight: 600;
                transition: background 0.15s;
                align-self: flex-start;
                margin-top: 0.25rem;
            }}
            .btn-add-channel:hover {{ background: var(--accent-green); color: #000; }}
            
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
        </style>
    </head>
    <body>

        <div class="header">
            <h1>🐱 Cat Catcher & CATaLOG Dashboard</h1>
            <div class="header-actions">
                <form action="/action" method="POST" style="display:inline;">
                    <button class="btn btn-secondary" type="submit" name="action" value="force_send_cat">
                        ⚡ Send "cat" Now
                    </button>
                </form>
                <form action="/action" method="POST" style="display:inline;">
                    <button class="btn btn-secondary" type="submit" name="action" value="launch_brave">
                        🦁 Open in Brave
                    </button>
                </form>
                <form action="/action" method="POST" style="display:inline;">
                    <button class="btn btn-toggle" type="submit" name="action" value="toggle">
                        {'⏸️ Pause Bot' if config.enabled else '▶️ Resume Bot'}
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
            <h3>⚙️ Dynamic Bot & Channel Configuration</h3>
            <form action="/update_config" method="POST">
                <div class="form-grid">
                    <div class="form-group">
                        <label>Discord User Token</label>
                        <input type="password" name="user_token" value="{config.user_token}" placeholder="Paste raw user token">
                    </div>
                    <div class="form-group" style="grid-column: 1 / -1;">
                        <label>Catching Channel IDs <span style="font-weight:400;color:#64748b;">(add as many as you like)</span></label>
                        <div class="channel-manager" id="channelManager">
                            {channel_rows_html}
                        </div>
                        <button type="button" class="btn-add-channel" onclick="addChannelRow()">＋ Add Channel</button>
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
                    <button class="btn" type="submit">💾 Save Settings & Restart Bot Connection</button>
                </div>
            </form>
        </div>

        <!-- Sarcastic CATaLOG -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 0.5rem;">
                <h3 style="margin: 0;">📖 CATaLOG (Caught Cats Collection)</h3>
                <div style="display: flex; gap: 0.5rem;">
                    <form action="/action" method="POST" style="display:inline;">
                        <button class="btn btn-secondary" type="submit" name="action" value="refresh_inventory">
                            🔄 Refresh Inventory
                        </button>
                    </form>
                    <form action="/action" method="POST" style="display:inline;" onsubmit="return confirm('Are you sure you want to clear your local CATaLOG collection data?');">
                        <button class="btn" type="submit" name="action" value="clear_catalog" style="background: #ef4444;">
                            🗑️ Clear CATaLOG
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
            <h3>📜 Live Console Log</h3>
            <div class="logs-container">
                {logs_html}
            </div>
        </div>

        <script>
            function addChannelRow() {{
                const mgr = document.getElementById('channelManager');
                const row = document.createElement('div');
                row.className = 'channel-row';
                row.innerHTML = '<input type="text" name="target_channel_ids" placeholder="e.g. 1528025671576584352" class="channel-input">'
                              + '<button type="button" class="btn-remove-channel" onclick="removeChannelRow(this)" title="Remove channel">✕</button>';
                mgr.appendChild(row);
                row.querySelector('input').focus();
            }}
            function removeChannelRow(btn) {{
                const mgr = document.getElementById('channelManager');
                if (mgr.children.length > 1) {{
                    btn.parentElement.remove();
                }} else {{
                    // Keep at least one row but clear its value
                    btn.previousElementSibling.value = '';
                }}
            }}
        </script>
    </body>
    </html>
    """
    return web.Response(text=html, content_type='text/html')

async def handle_update_config(request):
    data = await request.post()
    config.user_token = data.get('user_token', '').strip()
    # Read all submitted channel IDs, drop blanks
    config.target_channel_ids = [c.strip() for c in data.getall('target_channel_ids', []) if c.strip()]
    config.spawner_user_id = data.get('spawner_user_id', '').strip()
    config.gemini_api_key = data.get('gemini_api_key', '').strip()
    config.inventory_command_id = data.get('inventory_command_id', '').strip()

    try:
        config.min_delay_ms = float(data.get('min_delay_ms', 1000))
        config.max_delay_ms = float(data.get('max_delay_ms', 2500))
    except ValueError:
        pass

    config.save()
    log("💾 Configuration updated from Dashboard.")

    # Restart Discord bot client if token is provided
    global client_instance, bot_task
    if client_instance and client_instance.is_ready():
        log("🔄 Closing existing Discord connection to apply new settings...")
        await client_instance.close()

    launch_discord_bot_in_background()

    return web.HTTPFound('/')

async def force_send_cat():
    """Send 'cat' to every configured catching channel."""
    cli = get_client()
    if not cli or not cli.is_ready():
        log("⚠️ Cannot send 'cat': Discord bot client is not connected.")
        return

    if not config.target_channel_ids:
        log("⚠️ No catching channels configured.")
        return

    for ch_id_str in config.target_channel_ids:
        try:
            channel_id = int(ch_id_str)
            channel = cli.get_channel(channel_id)
            if not channel:
                channel = await cli.fetch_channel(channel_id)
            if channel:
                channel_label = getattr(channel, 'name', ch_id_str)
                await channel.send("cat")
                log(f"⚡ Force sent 'cat' to #{channel_label}!")
            else:
                log(f"⚠️ Channel {ch_id_str} not accessible.")
        except Exception as e:
            log(f"⚠️ Error sending 'cat' to channel {ch_id_str}: {e}")

async def handle_action(request):
    data = await request.post()
    action = data.get('action')

    if action == 'toggle':
        config.enabled = not config.enabled
        log(f"Bot {'RESUMED' if config.enabled else 'PAUSED'} via Dashboard")
    elif action == 'refresh_inventory':
        log("🔄 Manual inventory refresh requested...")
        asyncio.create_task(trigger_inventory_refresh())
    elif action == 'clear_catalog':
        config.catalog = {}
        config.cats_caught_total = 0
        config.save()
        log("🗑️ CATaLOG data cleared. Fetching clean inventory from Discord...")
        asyncio.create_task(trigger_inventory_refresh())
    elif action == 'force_send_cat':
        log("⚡ Force 'cat' send requested...")
        asyncio.create_task(force_send_cat())
    elif action == 'launch_brave':
        launch_brave()

    return web.HTTPFound('/')

# --- Main Application Startup ---
async def main():
    log("==========================================")
    log("🐱 Cat Catcher & CATaLOG Bot Starting...")
    log("==========================================")

    # 1. Setup local web dashboard server
    app = web.Application()
    app.router.add_get('/', handle_index)
    app.router.add_post('/update_config', handle_update_config)
    app.router.add_post('/action', handle_action)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 8080)
    await site.start()

    log("🌐 Web Dashboard running at: http://localhost:8080")

    # 2. Launch Discord bot if token exists
    if config.user_token:
        launch_discord_bot_in_background()
    else:
        log("💡 Please enter your Discord User Token in the dashboard at http://localhost:8080")

    # 3. Auto-open in browser/Brave if configured
    launch_brave()

    # Keep server running
    await asyncio.Event().wait()

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nShutting down bot...")
