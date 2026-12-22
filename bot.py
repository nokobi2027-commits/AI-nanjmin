import os
import asyncio
import aiohttp
import discord
from google import genai

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

# 任意：固定Webhookを使いたい場合だけURLを入れる（空欄なら発言チャンネルへ直接返信）
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip()

intents = discord.Intents.default()
intents.message_content = True

bot = discord.Client(intents=intents)
client = genai.Client(api_key=GEMINI_API_KEY)


async def generate_nanj_reply(prompt: str) -> str:
    system_instruction = (
        "あなたはなんJ民風のAIです。短めでテンポよく、煽りすぎず自然体で返答してください。"
    )
    response = await asyncio.to_thread(
        client.models.generate_content,
        model="gemini-3.5-flash-lite",
        contents=f"{system_instruction}\n\nユーザーの発言: {prompt}",
    )
    text = (response.text or "").strip()
    return text[:1900] if text else "なんや、うまく言葉が出てこんわ"


async def send_via_webhook(content: str, username: str | None = None) -> bool:
    if not WEBHOOK_URL:
        return False
    payload = {"content": content}
    if username:
        payload["username"] = username
    async with aiohttp.ClientSession() as session:
        async with session.post(WEBHOOK_URL, json=payload) as resp:
            return 200 <= resp.status < 300


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")


@bot.event
async def on_message(message: discord.Message):
    # Bot自身の投稿とWebhook投稿は無視（無限ループ防止）
    if message.author.bot or message.webhook_id is not None:
        return

    content = message.content.strip()
    if not content:
        return

    try:
        async with message.channel.typing():
            stop_typing = asyncio.Event()

            async def keep_typing():
                while not stop_typing.is_set():
                    try:
                        await asyncio.wait_for(stop_typing.wait(), timeout=8.0)
                    except asyncio.TimeoutError:
                        try:
                            await message.channel.typing()
                        except Exception:
                            break

            typing_task = asyncio.create_task(keep_typing())
            try:
                reply = await generate_nanj_reply(content)
            finally:
                stop_typing.set()
                await typing_task

        if WEBHOOK_URL:
            sent = await send_via_webhook(reply, username=bot.user.display_name if bot.user else None)
            if not sent:
                await message.channel.send(reply)
        else:
            await message.channel.send(reply)
    except Exception as e:
        print(f"REPLY ERROR: {e}")


async def main():
    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
