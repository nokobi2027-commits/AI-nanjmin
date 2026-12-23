import os
import json
import asyncio
import random
from collections import defaultdict, deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import aiohttp
import discord
from discord import app_commands
from google import genai

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip()

JST = ZoneInfo("Asia/Tokyo")

# 原住民の名前（固定）
GENJUMIN_NAME = "原住民"
# 呼び出し語
GENJUMIN_CALL_KEYWORD = "原住民"
# 通常の会話で、なんJ民と一緒に原住民も出てくる確率（0.0〜1.0、既定30%）
GENJUMIN_PROBABILITY = float(os.environ.get("GENJUMIN_PROBABILITY", "0.30"))

# WebhookアイコンURL（Webhook設定側のアイコンを使う場合は空でもOK）
GENJUMIN_AVATAR_URL = os.environ.get("GENJUMIN_AVATAR_URL", "").strip()

MAX_MESSAGES_PER_CHANNEL = int(os.environ.get("MAX_HISTORY_PER_CHANNEL", "2000"))
MAX_PROMPT_LOG_CHARS = int(os.environ.get("MAX_PROMPT_LOG_CHARS", "12000"))
CACHE_FILE = "history_cache.json"

intents = discord.Intents.default()
intents.message_content = True

bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)
client = genai.Client(api_key=GEMINI_API_KEY)

ALARM_TASKS: dict[int, asyncio.Task] = {}
CHANNEL_LOCKS: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
ALL_LOGS: dict[int, deque[str]] = defaultdict(lambda: deque(maxlen=MAX_MESSAGES_PER_CHANNEL))
HISTORY_READY = False
BACKFILL_TASK: asyncio.Task | None = None


def wants_long_reply(text: str) -> bool:
    return ("長文" in text) or ("具体的に" in text)


def save_cache():
    try:
        payload = {str(cid): list(msgs) for cid, msgs in ALL_LOGS.items()}
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception as e:
        print(f"CACHE SAVE ERROR: {e}")


def load_cache():
    if not os.path.exists(CACHE_FILE):
        return
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
        for cid_str, msgs in payload.items():
            cid = int(cid_str)
            dq = deque(maxlen=MAX_MESSAGES_PER_CHANNEL)
            for line in msgs[-MAX_MESSAGES_PER_CHANNEL:]:
                dq.append(line)
            ALL_LOGS[cid] = dq
        print(f"Loaded cache for {len(ALL_LOGS)} channels")
    except Exception as e:
        print(f"CACHE LOAD ERROR: {e}")


def build_channel_context(channel_id: int) -> str:
    msgs = list(ALL_LOGS.get(channel_id, ()))
    if not msgs:
        return ""
    picked: list[str] = []
    total = 0
    for line in reversed(msgs):
        if total + len(line) + 1 > MAX_PROMPT_LOG_CHARS:
            break
        picked.append(line)
        total += len(line) + 1
    picked.reverse()
    return "\n".join(picked)


async def backfill_all_logs():
    global HISTORY_READY
    load_cache()
    total_channels = 0
    total_msgs = 0

    for guild in bot.guilds:
        targets: list[discord.abc.Messageable] = list(guild.text_channels)
        for thread in guild.threads:
            targets.append(thread)

        for ch in targets:
            me = guild.me
            perms = ch.permissions_for(me) if (me and hasattr(ch, "permissions_for")) else None
            if perms and not (perms.read_messages and perms.read_message_history):
                continue

            lines: list[str] = []
            try:
                async for msg in ch.history(limit=MAX_MESSAGES_PER_CHANNEL):
                    text = (msg.content or "").strip()
                    if not text:
                        continue
                    if msg.webhook_id is not None:
                        author = msg.author.display_name or GENJUMIN_NAME
                    elif msg.author.bot:
                        author = "なんJ民"
                    else:
                        author = msg.author.display_name
                    lines.append(f"{author}: {text[:300]}")
                lines.reverse()
                if lines:
                    dq = deque(maxlen=MAX_MESSAGES_PER_CHANNEL)
                    for line in lines:
                        dq.append(line)
                    ALL_LOGS[ch.id] = dq
                    total_channels += 1
                    total_msgs += len(lines)
                await asyncio.sleep(0.25)
            except Exception as e:
                print(f"BACKFILL SKIP ({getattr(ch, 'name', ch.id)}): {e}")

    save_cache()
    HISTORY_READY = True
    print(f"Backfill complete: {total_channels} channels, {total_msgs} messages")


async def generate_text(
    prompt: str,
    context_logs: str = "",
    speaker: str = "なんJ民",
    style: str = "短めでテンポよく、自然体",
    force_long: bool = False,
) -> str:
    length_rule = (
        "今回は「長文」または「具体的に」と求められているので、詳しく丁寧に説明して。"
        if force_long
        else "基本は1〜2行の超短文で返せ。前置きや説教は省き、テンポ重視で。"
    )
    system_instruction = (
        f"あなたは「{speaker}」というなんJ風のAIです。"
        f"口調・キャラの方向性: {style}。"
        f"{length_rule}"
        "渡された過去ログの文脈やノリを踏まえつつ、不自然に過去を捏造しないでください。"
    )
    parts = [system_instruction]
    if context_logs:
        parts.append(f"【このチャンネルの過去ログ（新しい順の抜粋）】\n{context_logs}")
    parts.append(f"【今回の入力】\n{prompt}")

    response = await asyncio.to_thread(
        client.models.generate_content,
        model="gemini-3.5-flash-lite",
        contents="\n\n".join(parts),
    )
    text = (response.text or "").strip()
    return text[:1900] if text else "なんや、うまく言葉が出てこんわ"


async def send_genjumin_webhook(content: str) -> bool:
    if not WEBHOOK_URL:
        print("WEBHOOK SKIP: WEBHOOK_URL is empty")
        return False

    payload: dict[str, str] = {
        "content": content,
        "username": GENJUMIN_NAME,
    }
    if GENJUMIN_AVATAR_URL:
        payload["avatar_url"] = GENJUMIN_AVATAR_URL

    async with aiohttp.ClientSession() as session:
        async with session.post(WEBHOOK_URL, json=payload) as resp:
            if 200 <= resp.status < 300:
                return True
            body = await resp.text()
            print(f"WEBHOOK ERROR ({resp.status}): {body[:200]}")

    # avatar_url が弾かれた場合だけアイコンなしで再試行
    if GENJUMIN_AVATAR_URL:
        fallback_payload = {"content": content, "username": GENJUMIN_NAME}
        async with aiohttp.ClientSession() as session:
            async with session.post(WEBHOOK_URL, json=fallback_payload) as resp:
                if 200 <= resp.status < 300:
                    return True
                body = await resp.text()
                print(f"WEBHOOK FALLBACK ERROR ({resp.status}): {body[:200]}")
    return False


async def run_with_typing(channel: discord.abc.Messageable, coro):
    async with channel.typing():
        stop_typing = asyncio.Event()

        async def keep_typing():
            while not stop_typing.is_set():
                try:
                    await asyncio.wait_for(stop_typing.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    try:
                        await channel.typing()
                    except Exception:
                        break

        typing_task = asyncio.create_task(keep_typing())
        try:
            return await coro
        finally:
            stop_typing.set()
            await typing_task


def parse_hhmm(time_str: str) -> tuple[int, int] | None:
    parts = time_str.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


@tree.command(name="アラーム", description="指定した時刻（JST・HH:MM）にアラームを鳴らす")
@app_commands.describe(時刻="例: 07:30 や 23:00", メモ="アラーム内容（任意）")
async def alarm_command(
    interaction: discord.Interaction, 時刻: str, メモ: str = "時間やで"
):
    parsed = parse_hhmm(時刻)
    if parsed is None:
        await interaction.response.send_message(
            "時刻は `07:30` みたいに24時間表記で入れてな。", ephemeral=True
        )
        return

    channel = interaction.channel
    if channel is None:
        await interaction.response.send_message(
            "このチャンネルではアラームを設定できんわ。", ephemeral=True
        )
        return

    hour, minute = parsed
    now = datetime.now(JST)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)

    channel_id = interaction.channel_id or 0
    old_task = ALARM_TASKS.get(channel_id)
    if old_task and not old_task.done():
        old_task.cancel()

    async def alarm_worker():
        try:
            delay = (target - datetime.now(JST)).total_seconds()
            if delay > 0:
                await asyncio.sleep(delay)
            await channel.send(f"⏰ アラームや！ **{target.strftime('%H:%M')}** — {メモ}")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"ALARM ERROR: {e}")

    ALARM_TASKS[channel_id] = asyncio.create_task(alarm_worker())
    await interaction.response.send_message(
        f"⏰ {target.strftime('%m/%d %H:%M')}（JST）にセットしたで: {メモ}",
        ephemeral=True,
    )


@tree.command(name="振り返り", description="このチャンネルの直近ログをなんJ風にまとめる")
@app_commands.describe(件数="読み込む直近メッセージ数（10〜100、既定40）")
async def recap_command(
    interaction: discord.Interaction,
    件数: app_commands.Range[int, 10, 100] = 40,
):
    channel = interaction.channel
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        await interaction.response.send_message(
            "テキストチャンネルかスレッドで使ってな。", ephemeral=True
        )
        return

    await interaction.response.defer(thinking=True)

    try:
        cached = list(ALL_LOGS.get(channel.id, ()))
        if cached:
            lines = cached[-件数:]
        else:
            lines = []
            async for msg in channel.history(limit=件数):
                text = (msg.content or "").strip()
                if not text:
                    continue
                author = "なんJ民" if msg.author.bot else msg.author.display_name
                lines.append(f"{author}: {text[:200]}")
            lines.reverse()

        if not lines:
            await interaction.followup.send("振り返れるログがまだないで。")
            return

        log_text = "\n".join(lines)
        summary = await run_with_typing(
            channel,
            generate_text(
                f"以下のチャットログを3〜5行でサクッと振り返って。説教くさくせず、要点と軽いツッコミだけにして。\n\n{log_text}",
                speaker="なんJ民",
                force_long=True,
            ),
        )
        await interaction.followup.send(f"📝 **直近{len(lines)}件の振り返り**\n{summary}")
    except discord.Forbidden:
        await interaction.followup.send("履歴を読む権限が足りへんわ。チャンネル権限を確認してな。")
    except Exception as e:
        print(f"RECAP ERROR: {e}")
        await interaction.followup.send("振り返りの生成に失敗したわ。")


@tree.command(name="息抜き", description="短い気分転換・お題・ストレッチを1つ投げる")
async def break_command(interaction: discord.Interaction):
    channel = interaction.channel
    await interaction.response.defer(thinking=True)

    try:
        ctx = build_channel_context(interaction.channel_id or 0)
        coro = generate_text(
            "作業や勉強の合間の息抜きを1つだけ提案して。伸び・水分補給・小ネタ・軽いお題のどれかを短く1〜2行で。",
            context_logs=ctx,
            speaker="なんJ民",
        )
        if channel is not None:
            idea = await run_with_typing(channel, coro)
        else:
            idea = await coro
        await interaction.followup.send(f"🍵 {idea}")
    except Exception as e:
        print(f"BREAK ERROR: {e}")
        await interaction.followup.send("息抜きのネタ出しに失敗したわ。とりあえず伸びしとけ。")


@bot.event
async def on_ready():
    global BACKFILL_TASK
    print(f"WEBHOOK_URL set: {bool(WEBHOOK_URL)} | GENJUMIN_PROBABILITY={GENJUMIN_PROBABILITY}")
    try:
        synced = await tree.sync()
        print(f"Logged in as {bot.user} | Synced {len(synced)} slash commands")
    except Exception as e:
        print(f"COMMAND SYNC ERROR: {e}")
        print(f"Logged in as {bot.user}")

    if BACKFILL_TASK is None or BACKFILL_TASK.done():
        BACKFILL_TASK = asyncio.create_task(backfill_all_logs())


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.webhook_id is not None:
        return

    content = message.content.strip()
    if not content:
        return

    channel_id = message.channel.id
    author_line = f"{message.author.display_name}: {content[:300]}"
    ALL_LOGS[channel_id].append(author_line)

    lock = CHANNEL_LOCKS[channel_id]
    if lock.locked():
        return

    is_long = wants_long_reply(content)
    called_genjumin = GENJUMIN_CALL_KEYWORD in content
    spawn_genjumin = called_genjumin or (random.random() < GENJUMIN_PROBABILITY)

    async with lock:
        try:
            # 1. デフォのなんJ民（Bot本体）が毎回すぐ返信
            ctx = build_channel_context(channel_id)
            nanj_reply = await run_with_typing(
                message.channel,
                generate_text(
                    f"ユーザーの発言: {content}",
                    context_logs=ctx,
                    speaker="なんJ民",
                    style="短めでテンポよく、自然体",
                    force_long=is_long,
                ),
            )
            await message.channel.send(nanj_reply)
            ALL_LOGS[channel_id].append(f"なんJ民: {nanj_reply[:300]}")

            # 2. 「原住民」と呼ばれたとき、またはランダム確率で原住民も出てくる
            if spawn_genjumin and WEBHOOK_URL:
                await asyncio.sleep(random.uniform(0.6, 1.4))
                ctx_with_nanj = build_channel_context(channel_id)
                genjumin_reply = await generate_text(
                    f"ユーザーの発言「{content}」と、直前のなんJ民の返信「{nanj_reply}」に対して、横から1〜2行で軽く乗っかかツッコミを入れて。",
                    context_logs=ctx_with_nanj,
                    speaker=GENJUMIN_NAME,
                    style="ひと言ツッコミや相槌が得意な別のなんJ民",
                    force_long=is_long,
                )
                sent = await send_genjumin_webhook(genjumin_reply)
                if sent:
                    ALL_LOGS[channel_id].append(f"{GENJUMIN_NAME}: {genjumin_reply[:300]}")

            save_cache()
        except Exception as e:
            print(f"REPLY ERROR: {e}")


async def main():
    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
