"""
Bug Condition Exploration Tests — Task 1

These tests are written BEFORE any fixes are applied.
They are EXPECTED TO FAIL on unfixed code — failure confirms the bug exists.
DO NOT modify bot.py or send_cat.py to make these pass.

Each test documents the counterexample found on unfixed code.
"""

import asyncio
import json
import os
import sys
import tempfile
import importlib
import inspect
import unittest
from unittest.mock import MagicMock, patch, AsyncMock

import pytest

# ---------------------------------------------------------------------------
# Helpers to import bot internals without actually starting the bot
# ---------------------------------------------------------------------------

# Prevent bot.py's top-level Config() from loading config.json side effects
# during import by temporarily pointing CONFIG_FILE at a temp file.
_tmp_cfg = tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False)
_tmp_cfg.write('{}')
_tmp_cfg.close()

import bot as _bot_module  # import happens once; config already loaded

# Patch CONFIG_FILE so subsequent saves don't touch the real config.json
_bot_module.CONFIG_FILE = _tmp_cfg.name

# Grab the objects we need
Config = _bot_module.Config
GeminiVerifier = _bot_module.GeminiVerifier
log = _bot_module.log


# ---------------------------------------------------------------------------
# Bug 1 & 8 — _regex_fallback count defaults to 1 instead of 0
# ---------------------------------------------------------------------------

class TestBug8RegexFallbackCount:
    """
    Bug 8 — _regex_fallback always returns count=1 when the count pattern
    is absent, instead of returning count=0 as a sentinel.

    Expected on UNFIXED code: count == 1  (defect — should be 0)
    """

    def test_regex_fallback_returns_one_when_no_count_phrase(self):
        """
        EXPLORATION: message without 'have X cats' → count should be 0.
        On unfixed code: returns 1. Counterexample documented below.
        """
        msg = "yathav cought Nice cat!!!!1!"
        result = GeminiVerifier._regex_fallback(msg)
        assert result is not None, "Expected a result dict, got None"

        # --- DEFECT CHECK ---
        # On unfixed code this assertion FAILS: result["count"] == 1 (not 0)
        # Counterexample: _regex_fallback("yathav cought Nice cat!!!!1!")["count"] == 1
        assert result["count"] == 0, (
            f"BUG 8 CONFIRMED: _regex_fallback returned count={result['count']} "
            "but expected 0 as a sentinel when no count phrase is present."
        )

    def test_regex_fallback_catalog_count_stuck_on_first_catch(self):
        """
        EXPLORATION: after two regex-path catches with no count phrase,
        the catalog count should be 2. On unfixed code it reaches 2 but via
        max(existing+1, 1) — so the sentinel issue is the real defect. The
        _regex_fallback still returns count=1, indistinguishable from a real
        parsed value of 1.
        """
        msg = "yathav cought Whiskers!!!!1!"
        result = GeminiVerifier._regex_fallback(msg)
        assert result is not None

        # Simulate catalog update logic (copy of on_message logic in bot.py):
        # config.catalog[cat_name]["count"] = max(existing + 1, count)
        count_from_fallback = result["count"]  # will be 1 on unfixed code

        catalog_entry = {"count": 0}
        # First catch
        catalog_entry["count"] = max(catalog_entry["count"] + 1, count_from_fallback)
        # Second catch
        catalog_entry["count"] = max(catalog_entry["count"] + 1, count_from_fallback)

        # After two catches: with sentinel=0 this is 2; with sentinel=1 this is also 2
        # The real sentinel defect is that count=1 is AMBIGUOUS (real parse vs default)
        # The definitive bug check is the one above (count != 0)
        # This test documents the catalog update path behaviour as-is.
        assert count_from_fallback == 0, (
            f"BUG 8 CONFIRMED via catalog update path: fallback count is {count_from_fallback}, "
            "should be 0 so caller can distinguish 'no data' from 'parsed as 1'."
        )


# ---------------------------------------------------------------------------
# Bug 2 — Race Condition / Dual Processing in on_message
# ---------------------------------------------------------------------------

class TestBug2RaceCondition:
    """
    Bug 2 — when a message has catch text AND embeds AND the catch result is
    None (or caught=False, e.g. parse failure), the on_message handler has no
    early return and falls through to the embed processing block.

    The catch-confirmation `if` block (section 2) only returns early when:
      - caught_by_me=True  (after CATaLOG update)
      - caught_by_me=False (via explicit `return` inside `if result and result.get("caught"):`)

    But when `result is None` or `result.get("caught") == False`, there is no
    return at all — execution falls through to section 3 (embed block).

    The correct behavior per the spec (Req 2.3, 2.4) is: any message that
    contains the catch confirmation trigger phrase SHOULD NOT reach the embed
    processing block, regardless of parse success.

    Expected on UNFIXED code: embed block IS entered (defect — falls through
    when catch result is None or caught=False).
    """

    @pytest.mark.asyncio
    async def test_embed_block_entered_when_catch_result_is_none(self):
        """
        EXPLORATION: catch message with embed, but verify_and_parse_catch returns None
        (simulating Gemini failure with no regex match). On unfixed code the embed
        block is entered because section 2 never returns when result is None.

        Counterexample: message with 'cought' in content AND embeds AND no parseable
        catch result → embed block runs (dual processing / fall-through defect).
        """
        logged_msgs = []
        original_log = _bot_module.log

        def capturing_log(msg):
            logged_msgs.append(msg)

        # Patch log BEFORE calling register_events so the closure captures it
        _bot_module.log = capturing_log

        # Re-register events on a fresh mock client
        mock_cli = MagicMock()
        mock_cli.user = MagicMock()
        mock_cli.user.name = "mybot"
        mock_cli.user.id = 999
        mock_cli.user.display_name = "mybot"
        mock_cli.is_ready = MagicMock(return_value=True)

        registered_handlers = {}

        def fake_event(func):
            registered_handlers[func.__name__] = func
            return func

        mock_cli.event = fake_event
        _bot_module.register_events(mock_cli)

        on_message_handler = registered_handlers.get("on_message")
        assert on_message_handler is not None, "on_message handler not registered"

        # Build channel/author matching spawner
        mock_channel = MagicMock()
        mock_channel.id = int(_bot_module.config.target_channel_id or "0")

        mock_author = MagicMock()
        mock_author.id = int(_bot_module.config.spawner_user_id or "0")
        mock_author.name = "cat bot"
        mock_author.bot = True

        # Embed that satisfies inventory check (contains "cats:" and "mybot")
        mock_embed = MagicMock()
        mock_embed.title = "mybot inventory"       # is_my_inventory=True
        mock_embed.description = "cats: 5"         # inventory keyword match
        mock_embed.author = MagicMock()
        mock_embed.author.name = "mybot"
        mock_embed.fields = []

        # Message has both catch trigger text AND an embed
        mock_message = MagicMock()
        mock_message.channel = mock_channel
        mock_message.author = mock_author
        mock_message.content = "yathav cought Whiskers!!!!1! you now have 3 cats"
        mock_message.embeds = [mock_embed]

        original_catalog = dict(_bot_module.config.catalog)
        original_enabled = _bot_module.config.enabled
        _bot_module.config.enabled = True
        _bot_module.config.catalog = {}

        try:
            # Return None from verify — simulates complete parse failure
            # This means `result is None` → `if result and result.get("caught"):` is False
            # → no return fires in section 2 → falls through to embed block
            with patch.object(GeminiVerifier, 'verify_and_parse_catch', new=AsyncMock(return_value=None)):
                with patch.object(_bot_module.config, 'save'):
                    await on_message_handler(mock_message)
        finally:
            _bot_module.log = original_log
            _bot_module.config.catalog = original_catalog
            _bot_module.config.enabled = original_enabled

        # On UNFIXED code: when result=None, section 2 has no return and falls
        # through to the embed block. The embed log shows "Inventory Sync".
        embed_log_entries = [m for m in logged_msgs if "Inventory Sync" in m or "CATaLOG synchronized" in m]

        # --- DEFECT CHECK ---
        # On unfixed code: embed_log_entries is NOT empty (embed block was entered — defect)
        assert len(embed_log_entries) == 0, (
            f"BUG 2 CONFIRMED: embed processing block was entered for a catch-trigger "
            f"message where verify_and_parse_catch returned None. "
            f"Section 2 has no early return when result is None, causing fall-through "
            f"to section 3 (embed block). Embed block log entries: {embed_log_entries}. "
            f"All logged messages: {logged_msgs}"
        )


# ---------------------------------------------------------------------------
# Bug 3 — send_cat.py Missing Intents
# ---------------------------------------------------------------------------

class TestBug3MissingIntents:
    """
    Bug 3 — send_cat.py creates discord.Client() without an intents argument.
    bot.py uses a `hasattr(discord, 'Intents')` guard; send_cat.py does not.

    This is a static / structural defect: the two files are inconsistent.
    The test uses source inspection — no runtime discord connection required.
    """

    def test_send_cat_lacks_intents_guard_inconsistent_with_bot_py(self):
        """
        EXPLORATION: static analysis confirms send_cat.py calls discord.Client()
        with no intents argument and no hasattr guard, while bot.py does.
        Counterexample: send_cat.py uses bare discord.Client() — inconsistent
        with bot.py which wraps client creation in a hasattr(discord,'Intents') guard.
        """
        send_cat_path = os.path.join(os.path.dirname(__file__), 'send_cat.py')
        bot_path = os.path.join(os.path.dirname(__file__), 'bot.py')

        with open(send_cat_path, 'r', encoding='utf-8') as f:
            send_cat_source = f.read()

        with open(bot_path, 'r', encoding='utf-8') as f:
            bot_source = f.read()

        # bot.py has the intents guard (correct reference implementation)
        bot_has_intents_guard = (
            'hasattr(discord' in bot_source and 'Intents' in bot_source
        )
        assert bot_has_intents_guard, (
            "Precondition failed: bot.py should have a hasattr(discord, 'Intents') guard."
        )

        # send_cat.py should ALSO have the guard — on unfixed code it does NOT
        send_cat_has_intents_guard = (
            'hasattr(discord' in send_cat_source and 'Intents' in send_cat_source
        )

        # --- DEFECT CHECK ---
        # On unfixed code: send_cat_has_intents_guard is False (defect)
        assert send_cat_has_intents_guard, (
            "BUG 3 CONFIRMED: send_cat.py calls discord.Client() without an intents guard. "
            "bot.py consistently uses hasattr(discord, 'Intents') before creating the client, "
            "but send_cat.py has no such guard and uses bare discord.Client(). "
            "The two files are inconsistent in their Discord client creation pattern."
        )


# ---------------------------------------------------------------------------
# Bug 4 — Log Slice Mismatch (Config.save persists logs[-40:] instead of logs[-60:])
# ---------------------------------------------------------------------------

class TestBug4LogSliceMismatch:
    """
    Bug 4 — Config.save() persists only logs[-40:] but the in-memory cap is 60.
    55 entries in memory → only 40 saved → 15 lost on restart.
    """

    def test_save_persists_only_40_logs_when_55_in_memory(self):
        """
        EXPLORATION: populate config.logs with 55 entries, call save(),
        reload from JSON — should have 55 but on unfixed code has 40.
        Counterexample: 15 log entries silently lost when in-memory has 55.
        """
        # Use a temp config so we don't corrupt the real config.json
        with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tf:
            tf.write('{}')
            tmp_path = tf.name

        try:
            original_cfg_file = _bot_module.CONFIG_FILE
            _bot_module.CONFIG_FILE = tmp_path

            # Reload config so it points at our temp file
            test_config = Config()
            test_config.logs = [f"log entry {i}" for i in range(55)]

            # Override save to use our temp path
            original_save = _bot_module.config.save

            # Call save directly on our test_config
            # We need to temporarily replace the module-level CONFIG_FILE
            test_config.save()

            # Reload from the temp JSON
            with open(tmp_path, 'r', encoding='utf-8') as f:
                saved_data = json.load(f)

            loaded_logs = saved_data.get('logs', [])

            # --- DEFECT CHECK ---
            # On unfixed code: len(loaded_logs) == 40 (defect — should be 55)
            assert len(loaded_logs) == 55, (
                f"BUG 4 CONFIRMED: Config.save() persisted only {len(loaded_logs)} log entries "
                f"out of 55 in memory. The save slice is logs[-40:] but should be logs[-60:]. "
                f"Silent data loss: {55 - len(loaded_logs)} entries lost."
            )
        finally:
            _bot_module.CONFIG_FILE = original_cfg_file
            os.unlink(tmp_path)


# ---------------------------------------------------------------------------
# Bug 5 — Credentials Exposed in HTML
# ---------------------------------------------------------------------------

class TestBug5CredentialsInHTML:
    """
    Bug 5 — handle_index interpolates user_token and gemini_api_key as raw
    plaintext into HTML value attributes.
    """

    @pytest.mark.asyncio
    async def test_token_visible_in_html_source(self):
        """
        EXPLORATION: render dashboard with known token values — they should
        NOT appear in the HTML. On unfixed code they ARE present (defect).
        Counterexample: raw token 'supersecrettoken123' visible in page source.
        """
        # Set known credential values
        original_token = _bot_module.config.user_token
        original_key = _bot_module.config.gemini_api_key

        _bot_module.config.user_token = "supersecrettoken123"
        _bot_module.config.gemini_api_key = "apisecretkey456"

        try:
            # Build a fake aiohttp Request (handle_index only uses config globals)
            mock_request = MagicMock()
            response = await _bot_module.handle_index(mock_request)
            html_body = response.text
        finally:
            _bot_module.config.user_token = original_token
            _bot_module.config.gemini_api_key = original_key

        # --- DEFECT CHECK (token) ---
        assert "supersecrettoken123" not in html_body, (
            "BUG 5 CONFIRMED: raw token 'supersecrettoken123' is visible in "
            "the rendered HTML source. Credentials are exposed."
        )

        # --- DEFECT CHECK (api key) ---
        assert "apisecretkey456" not in html_body, (
            "BUG 5 CONFIRMED: raw Gemini API key 'apisecretkey456' is visible "
            "in the rendered HTML source. Credentials are exposed."
        )


# ---------------------------------------------------------------------------
# Bug 6 — XSS via Unescaped User/Game Data in HTML
# ---------------------------------------------------------------------------

class TestBug6XSS:
    """
    Bug 6 — catalog cat names and log lines are interpolated into HTML without
    HTML-escaping, allowing XSS via <script> tags or other special characters.
    """

    @pytest.mark.asyncio
    async def test_script_tag_in_cat_name_appears_unescaped(self):
        """
        EXPLORATION: add catalog entry with an XSS payload as the name and a
        log entry with HTML special chars. On unfixed code the raw tags appear.
        Counterexample: <script>alert(1)</script> appears verbatim in HTML.
        """
        xss_name = "<script>alert(1)</script>"
        log_with_specials = "& > < \" '"

        original_catalog = dict(_bot_module.config.catalog)
        original_logs = list(_bot_module.config.logs)

        _bot_module.config.catalog = {
            xss_name: {
                "emoji": "🐱",
                "count": 1,
                "last_caught": "2024-01-01 00:00:00",
                "catch_times": [],
            }
        }
        _bot_module.config.logs = [log_with_specials]

        try:
            mock_request = MagicMock()
            response = await _bot_module.handle_index(mock_request)
            html_body = response.text
        finally:
            _bot_module.config.catalog = original_catalog
            _bot_module.config.logs = original_logs

        # --- DEFECT CHECK (XSS script tag) ---
        assert xss_name not in html_body, (
            "BUG 6 CONFIRMED: raw <script>alert(1)</script> found verbatim in "
            "rendered HTML. XSS vulnerability present — no HTML escaping applied."
        )

        # --- DEFECT CHECK (unescaped ampersand in log) ---
        # On unfixed code the raw '&' appears; after fix it should be '&amp;'
        assert "&amp;" in html_body or "& > < " not in html_body, (
            "BUG 6 CONFIRMED: raw '&' character from log entry appears unescaped "
            "in rendered HTML."
        )


# ---------------------------------------------------------------------------
# Bug 9 — Token "Bot " Prefix Stripped Without Warning
# ---------------------------------------------------------------------------

class TestBug9TokenWarning:
    """
    Bug 9 — when a token starts with "Bot ", it is stripped silently.
    No warning is logged to alert the operator of misconfiguration.
    """

    @pytest.mark.asyncio
    async def test_bot_prefix_token_stripped_without_warning_in_bot_py(self):
        """
        EXPLORATION: call start_discord_bot() with a "Bot " prefixed token,
        capture log output. On unfixed code: no warning is emitted (defect).
        Counterexample: "Bot faketoken123" stripped silently with no operator warning.
        """
        original_token = _bot_module.config.user_token
        _bot_module.config.user_token = "Bot faketoken123"

        logged_msgs = []

        def capturing_log(msg):
            logged_msgs.append(msg)
            # Also append to config.logs so normal flow isn't broken
            _bot_module.config.logs.append(msg)

        original_log = _bot_module.log
        _bot_module.log = capturing_log

        try:
            # Patch cli.start to avoid actual Discord connection
            with patch.object(_bot_module, 'get_client') as mock_get_client:
                mock_cli = MagicMock()
                mock_cli.is_ready = MagicMock(return_value=False)

                async def fake_start(token):
                    raise discord_LoginFailure_or_stop()

                # Just raise an exception immediately so start_discord_bot returns
                async def fake_start_raises(token):
                    raise Exception("test_stop")

                mock_cli.start = fake_start_raises
                mock_get_client.return_value = mock_cli

                try:
                    await _bot_module.start_discord_bot()
                except Exception:
                    pass
        finally:
            _bot_module.log = original_log
            _bot_module.config.user_token = original_token

        # Check if any warning about "Bot " prefix was emitted
        warning_msgs = [m for m in logged_msgs if "Bot " in m and ("warn" in m.lower() or "⚠️" in m)]

        # --- DEFECT CHECK ---
        # On unfixed code: warning_msgs is empty (no warning emitted — defect)
        assert len(warning_msgs) > 0, (
            f"BUG 9 CONFIRMED: token 'Bot faketoken123' was stripped with no warning. "
            f"All logged messages during start_discord_bot(): {logged_msgs}"
        )

    def test_send_cat_bot_prefix_stripped_without_warning(self):
        """
        EXPLORATION: inspect send_cat.py source to confirm no warning print
        exists before the 'Bot ' strip. Static analysis is sufficient.
        Counterexample: 'Bot faketoken' stripped silently in send_cat.py.
        """
        send_cat_path = os.path.join(os.path.dirname(__file__), 'send_cat.py')
        with open(send_cat_path, 'r', encoding='utf-8') as f:
            source = f.read()

        # Find the 'Bot ' stripping block
        has_bot_strip = 'startswith("Bot ")' in source
        assert has_bot_strip, "Expected 'Bot ' stripping logic in send_cat.py — not found."

        # On unfixed code there is NO print/warning before the strip
        # We check that a warning print exists adjacent to the Bot strip
        lines = source.splitlines()
        strip_line_idx = None
        for i, line in enumerate(lines):
            if 'startswith("Bot ")' in line:
                strip_line_idx = i
                break

        assert strip_line_idx is not None

        # Look at ±3 lines around the strip for any print/warning
        context_lines = lines[max(0, strip_line_idx - 3): strip_line_idx + 4]
        context_text = "\n".join(context_lines)

        has_warning = "print" in context_text and ("warn" in context_text.lower() or "Bot " in context_text)

        # --- DEFECT CHECK ---
        # On unfixed code: has_warning is False (no warning before strip — defect)
        assert has_warning, (
            f"BUG 9 CONFIRMED (send_cat.py): 'Bot ' prefix is stripped with no "
            f"warning print. Context around strip:\n{context_text}"
        )


# ---------------------------------------------------------------------------
# Helper import guard for discord LoginFailure
# ---------------------------------------------------------------------------
def discord_LoginFailure_or_stop():
    import discord
    return discord.errors.LoginFailure("test stop")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    pytest.main([__file__, "-v"])
