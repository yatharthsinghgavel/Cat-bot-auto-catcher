import asyncio
import sys
import discord
from bot import config

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

async def main():
    token = config.user_token.strip().strip('"').strip("'")
    if token.startswith("Bot "):
        token = token[4:].strip()

    if not token or not config.target_channel_id:
        print("❌ Error: Discord user_token or target_channel_id missing in config.json!")
        return

    client = discord.Client()

    @client.event
    async def on_ready():
        try:
            channel_id = int(config.target_channel_id)
            channel = client.get_channel(channel_id)
            if not channel:
                channel = await client.fetch_channel(channel_id)
            
            if channel:
                await channel.send("cat")
                print(f"✅ Successfully sent 'cat' to channel {channel_id} as {client.user}!")
            else:
                print(f"❌ Error: Channel {channel_id} not found.")
        except Exception as e:
            print(f"❌ Error sending 'cat': {e}")
        finally:
            await client.close()

    try:
        await client.start(token)
    except Exception as e:
        print(f"❌ Login Error: {e}")

if __name__ == '__main__':
    asyncio.run(main())
