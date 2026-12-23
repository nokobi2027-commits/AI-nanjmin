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
GENJUMIN_CALL_KEYWORD = "原住民"
GENJUMIN_AVATAR_URL = os.environ.get("GENJUMIN_AVATAR_URL", "").strip()

# 交互追加の最大回数（0=原住民1回のみ、1=Bot→Webhook→Bot→Webhookの最大1往復追加）
EXTRA_ALTERNATE_ROUNDS = int(os.environ.get("EXTRA_ALTERNATE_ROUNDS", "0"))

# 自主発言の間隔（分）
AUTO_TALK_MIN_MINUTES = int(os.environ.get("AUTO_TALK_MIN_MINUTES", "45"))
AUTO_TALK_MAX_MINUTES = int(os.environ.get("AUTO_TALK_MAX_MINUTES", "120"))
AUTO_TALK_QUIET_START = int(os.environ.get("AUTO_TALK_QUIET_START", "-1"))
AUTO_TALK_QUIET_END = int(os.environ.get("AUTO_TALK_QUIET_END", "-1"))

# /トーク モードの会話間隔（秒）
TALK_MIN_SECONDS = int(os.environ.get("TALK_MIN_SECONDS", "15"))
TALK_MAX_SECONDS = int(os.environ.get("TALK_MAX_SECONDS", "30"))

# スレの「別の住人」っぽいノリ一覧（毎回ランダムに選ぶ）
THREAD_ROLES = [
    ("煽り・いじり", "少し雑に茶化す・いじる。「〜すぎて草」「〜やんけ」系。ガチギレや過度な暴言はしない。"),
    ("素直に褒める", "普通に感心して軽く褒める。「偉すぎやろ」「ガチですごいやん」系。"),
    ("現実的ツッコミ", "冷静でちょっと冷めた現実的なツッコミを1行で入れる。「そもそも〜やん」系。"),
    ("案出し・提案", "軽いアイデアや改善案を1つだけボソッと投げる。「〜してみるとか？」系。"),
    ("脱力・相槌", "力抜けた短い相槌や共感だけ。「せやな」「まあええか」「ほーん」系。"),
]

SHORT_AIZUCHI = [
    "おん",
    "ほーん",
    "ふーん",
    "まあな",
    "わかる",
    "それな",
    "たしかに",
    "せやな",
    "草",
    "まあええか",
    "ねむ",
    "はえー",
]

MAX_MESSAGES_PER_CHANNEL = int(os.environ.get("MAX_HISTORY_PER_CHANNEL", "2000"))
MAX_PROMPT_LOG_CHARS = int(os.environ.get("MAX_PROMPT_LOG_CHARS", "12000"))
CACHE_FILE = "history_cache.json"

intents = discord.Intents.default()
intents.message_content = True

bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)
client = genai.Client(api_key=GEMINI_API_KEY)

ALARM_TASKS: dict[int, asyncio.Task] = {}
TALK_TASKS: dict[int, asyncio.Task] = {}
CHANNEL_LOCKS: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
ALL_LOGS: dict[int, deque[str]] = defaultdict(lambda: deque(maxlen=MAX_MESSAGES_PER_CHANNEL))
LAST_SPEAKER: dict[int, str] = {}  # "bot" or "webhook"
LAST_ACTIVE_CHANNEL_ID: int | None = None
LAST_MESSAGE_TIME: float = 0.0

HISTORY_READY = False
BACKFILL_TASK: asyncio.Task | None = None
AUTO_TALK_TASK: asyncio.Task | None = None


def wants_long_reply(text: str) -> bool:
    return ("長文" in text) or ("具体的に" in text)


def is_quiet_hour(now: datetime) -> bool:
    if AUTO_TALK_QUIET_START < 0 or AUTO_TALK_QUIET_END < 0:
        return False
    h = now.hour
    if AUTO_TALK_QUIET_START < AUTO_TALK_QUIET_END:
        return AUTO_TALK_QUIET_START <= h < AUTO_TALK_QUIET_END
    return h >= AUTO_TALK_QUIET_START or h < AUTO_TALK_QUIET_END


def get_time_label(now: datetime) -> str:
    h = now.hour
    if 5 <= h < 10:
        return "朝"
    if 10 <= h < 15:
        return "昼"
    if 15 <= h < 18:
        return "夕方"
    if 18 <= h < 23:
        return "夜"
    return "深夜"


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
    global HISTORY_READY, LAST_ACTIVE_CHANNEL_ID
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

            if LAST_ACTIVE_CHANNEL_ID is None and isinstance(ch, discord.TextChannel):
                LAST_ACTIVE_CHANNEL_ID = ch.id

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
    style: str = "5ch/なんJスレの住人らしく雑で短く自然体",
    force_long: bool = False,
) -> str:
    length_rule = (
        "今回は「長文」または「具体的に」と求められているので、詳しく丁寧に説明して。"
        if force_long
        else (
            "必ず1行（10〜35文字くらい）で返せ。"
            "AIっぽい丁寧語・優等生な励まし・前置き・解説は禁止。"
            "なんJスレのレスみたいに、ちょっと雑でリアルな口調で。"
        )
    )
    system_instruction = (
        f"あなたは5ch・なんJスレにいる「{speaker}」です。"
        f"今回のノリ・役回り: {style}。"
        f"{length_rule}"
        "渡された過去ログの文脈やノリを踏まえつつ、不自然に過去を捏造しないでください。"
    )
    parts = [system_instruction]
    if context_logs:
        parts.append(f"【このスレ（チャンネル）の過去ログ】\n{context_logs}")
    parts.append(f"【今回の入力】\n{prompt}")

    response = await asyncio.to_thread(
        client.models.generate_content,
        model="gemini-3.5-flash-lite",
        contents="\n\n".join(parts),
    )
    text = (response.text or "").strip()
    return text[:1900] if text else "草"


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

    if GENJUMIN_AVATAR_URL:
        fallback_payload = {"content": content, "username": GENJUMIN_NAME}
        async with aiohttp.ClientSession() as session:
            async with session.post(WEBHOOK_URL, json=fallback_payload) as resp:
                if 200 <= resp.status < 300:
                    return True
                body = await resp.text()
                print(f"WEBHOOK FALLBACK ERROR ({resp.status}): {body[:200]}")
    return False


async def send_alternate_message(
    channel: discord.abc.Messageable,
    channel_id: int,
    side: str,
    content: str,
    use_typing: bool = False,
) -> bool:
    """直前と同じアカウントが連投しないように制御して送信する。"""
    if LAST_SPEAKER.get(channel_id) == side:
        return False

    if side == "bot":
        if use_typing:
            await run_with_typing(channel, channel.send(content))
        else:
            await channel.send(content)
        LAST_SPEAKER[channel_id] = "bot"
        ALL_LOGS[channel_id].append(f"なんJ民: {content[:300]}")
        return True

    if side == "webhook":
        sent = await send_genjumin_webhook(content)
        if sent:
            LAST_SPEAKER[channel_id] = "webhook"
            ALL_LOGS[channel_id].append(f"{GENJUMIN_NAME}: {content[:300]}")
        return sent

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


async def talk_mode_loop(channel: discord.TextChannel | discord.Thread):
    channel_id = channel.id
    try:
        while not bot.is_closed():
            lock = CHANNEL_LOCKS[channel_id]
            if not lock.locked():
                async with lock:
                    try:
                        ctx = build_channel_context(channel_id)
                        now = datetime.now(JST)
                        time_label = get_time_label(now)
                        use_short = random.random() < 0.35

                        # 必ず直前と逆の側が喋る
                        next_side = "webhook" if (LAST_SPEAKER.get(channel_id) == "bot" and WEBHOOK_URL) else "bot"

                        if next_side == "bot":
                            if use_short:
                                text = random.choice(SHORT_AIZUCHI)
                            else:
                                role_name, role_desc = random.choice(THREAD_ROLES)
                                text = await run_with_typing(
                                    channel,
                                    generate_text(
                                        f"今は{time_label}の{now.strftime('%H:%M')}頃。"
                                        "スレの流れを拾うか、ゆるい話題を1行でボソッと投げて。",
                                        context_logs=ctx,
                                        speaker="なんJ民",
                                        style=f"{role_name}: {role_desc}",
                                    ),
                                )
                            await send_alternate_message(channel, channel_id, "bot", text)
                            save_cache()
                        else:
                            if use_short:
                                text = random.choice(SHORT_AIZUCHI)
                            else:
                                role_name, role_desc = random.choice(THREAD_ROLES)
                                text = await generate_text(
                                    "直前のレスに対して、スレの別の住人として1行で反応して。",
                                    context_logs=ctx,
                                    speaker=GENJUMIN_NAME,
                                    style=f"{role_name}: {role_desc}",
                                )
                            await send_alternate_message(channel, channel_id, "webhook", text)
                            save_cache()
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        print(f"TALK MODE ERROR: {e}")

            wait_sec = random.randint(
                max(5, TALK_MIN_SECONDS),
                max(TALK_MIN_SECONDS, TALK_MAX_SECONDS),
            )
            await asyncio.sleep(wait_sec)
    except asyncio.CancelledError:
        pass


def stop_talk_mode(channel_id: int) -> bool:
    task = TALK_TASKS.pop(channel_id, None)
    if task and not task.done():
        task.cancel()
        return True
    return False


async def auto_talk_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        min_sec = max(60, AUTO_TALK_MIN_MINUTES * 60)
        max_sec = max(min_sec, AUTO_TALK_MAX_MINUTES * 60)
        wait_sec = random.randint(min_sec, max_sec)
        await asyncio.sleep(wait_sec)

        now = datetime.now(JST)
        if is_quiet_hour(now):
            continue

        channel_id = LAST_ACTIVE_CHANNEL_ID
        if channel_id is None:
            continue

        active_talk = TALK_TASKS.get(channel_id)
        if active_talk and not active_talk.done():
            continue

        channel = bot.get_channel(channel_id)
        if channel is None or not isinstance(channel, (discord.TextChannel, discord.Thread)):
            continue

        lock = CHANNEL_LOCKS[channel_id]
        if lock.locked():
            continue

        async with lock:
            try:
                time_label = get_time_label(now)
                ctx = build_channel_context(channel_id)
                role_name, role_desc = random.choice(THREAD_ROLES)

                nanj_text = await run_with_typing(
                    channel,
                    generate_text(
                        f"今は{time_label}の{now.strftime('%H:%M')}頃。"
                        "誰も喋ってないスレに、日常のボヤきか軽い話題を1行で投げて。",
                        context_logs=ctx,
                        speaker="なんJ民",
                        style=f"{role_name}: {role_desc}",
                    ),
                )
                sent_bot = await send_alternate_message(channel, channel_id, "bot", nanj_text)

                if sent_bot and WEBHOOK_URL and random.random() < 0.65:
                    await asyncio.sleep(random.uniform(1.0, 2.5))
                    r_name, r_desc = random.choice(THREAD_ROLES)
                    gen_text = await generate_text(
                        f"直前のレス「{nanj_text}」に対して、スレの別の住人として1行で反応して。",
                        context_logs=build_channel_context(channel_id),
                        speaker=GENJUMIN_NAME,
                        style=f"{r_name}: {r_desc}",
                    )
                    await send_alternate_message(channel, channel_id, "webhook", gen_text)

                save_cache()
            except Exception as e:
                print(f"AUTO TALK ERROR: {e}")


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


@tree.command(name="トーク", description="なんJ民と原住民の自動トークを開始・終了する")
@app_commands.describe(操作="開始 または 終了")
@app_commands.choices(
    操作=[
        app_commands.Choice(name="開始", value="start"),
        app_commands.Choice(name="終了", value="stop"),
    ]
)
async def talk_command(
    interaction: discord.Interaction,
    操作: app_commands.Choice[str],
):
    channel = interaction.channel
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        await interaction.response.send_message(
            "テキストチャンネルかスレッドで使ってな。", ephemeral=True
        )
        return

    channel_id = channel.id
    if 操作.value == "stop":
        stopped = stop_talk_mode(channel_id)
        if stopped:
            await interaction.response.send_message("🛑 トーク終了や。また呼んでな。")
        else:
            await interaction.response.send_message("今トーク中ちゃうで。", ephemeral=True)
        return

    stop_talk_mode(channel_id)
    await interaction.response.send_message(
        "🎙️ トーク開始やで！止めるときは `/トーク 終了` か「トーク終了」って言ってな。"
    )
    TALK_TASKS[channel_id] = asyncio.create_task(talk_mode_loop(channel))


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
            "作業や勉強の合間の息抜きを1つだけ提案して。伸び・水分補給・小ネタ・軽いお題のどれかを短く1行で。",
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
    global BACKFILL_TASK, AUTO_TALK_TASK
    print(
        f"WEBHOOK_URL set: {bool(WEBHOOK_URL)} | "
        f"EXTRA_ALTERNATE_ROUNDS={EXTRA_ALTERNATE_ROUNDS} | "
        f"AUTO_TALK={AUTO_TALK_MIN_MINUTES}-{AUTO_TALK_MAX_MINUTES}min | "
        f"TALK_INTERVAL={TALK_MIN_SECONDS}-{TALK_MAX_SECONDS}s"
    )
    try:
        synced = await tree.sync()
        print(f"Logged in as {bot.user} | Synced {len(synced)} slash commands")
    except Exception as e:
        print(f"COMMAND SYNC ERROR: {e}")
        print(f"Logged in as {bot.user}")

    if BACKFILL_TASK is None or BACKFILL_TASK.done():
        BACKFILL_TASK = asyncio.create_task(backfill_all_logs())

    if AUTO_TALK_TASK is None or AUTO_TALK_TASK.done():
        AUTO_TALK_TASK = asyncio.create_task(auto_talk_loop())


@bot.event
async def on_message(message: discord.Message):
    global LAST_ACTIVE_CHANNEL_ID, LAST_MESSAGE_TIME
    if message.author.bot or message.webhook_id is not None:
        return

    content = message.content.strip()
    if not content:
        return

    channel_id = message.channel.id
    LAST_ACTIVE_CHANNEL_ID = channel_id
    LAST_MESSAGE_TIME = asyncio.get_running_loop().time()

    if content in ("トーク終了", "トークストップ", "終了"):
        if stop_talk_mode(channel_id):
            await message.channel.send("🛑 トーク終了や。また呼んでな。")
            return

    author_line = f"{message.author.display_name}: {content[:300]}"
    ALL_LOGS[channel_id].append(author_line)

    lock = CHANNEL_LOCKS[channel_id]
    if lock.locked():
        return

    is_long = wants_long_reply(content)

    async with lock:
        try:
            # 1. なんJ民（Bot本体）が1レス
            ctx = build_channel_context(channel_id)
            r1_name, r1_desc = random.choice(THREAD_ROLES)
            nanj_reply = await run_with_typing(
                message.channel,
                generate_text(
                    f"スレ主の発言: {content}",
                    context_logs=ctx,
                    speaker="なんJ民",
                    style=f"{r1_name}: {r1_desc}",
                    force_long=is_long,
                ),
            )
            sent_bot = await send_alternate_message(
                message.channel, channel_id, "bot", nanj_reply
            )

            # 2. 原住民（Webhook）が1レス（交互）
            if sent_bot and WEBHOOK_URL and not is_long:
                await asyncio.sleep(random.uniform(1.0, 2.2))
                r2_name, r2_desc = random.choice(THREAD_ROLES)
                gen_reply = await generate_text(
                    f"スレ主の発言「{content}」と直前のレス「{nanj_reply}」への別レスとして1行で反応して。",
                    context_logs=build_channel_context(channel_id),
                    speaker=GENJUMIN_NAME,
                    style=f"{r2_name}: {r2_desc}",
                )
                sent_wh = await send_alternate_message(
                    message.channel, channel_id, "webhook", gen_reply
                )

                # 3. 任意で交互に1往復だけ追加（Bot→Webhookの順で連投なし）
                if sent_wh and EXTRA_ALTERNATE_ROUNDS > 0:
                    for _ in range(EXTRA_ALTERNATE_ROUNDS):
                        await asyncio.sleep(random.uniform(1.2, 2.5))
                        r3_name, r3_desc = random.choice(THREAD_ROLES)
                        bot_extra = await generate_text(
                            f"スレの続きとして1行で軽く反応して。",
                            context_logs=build_channel_context(channel_id),
                            speaker="なんJ民",
                            style=f"{r3_name}: {r3_desc}",
                        )
                        if not await send_alternate_message(
                            message.channel, channel_id, "bot", bot_extra
                        ):
                            break
                        await asyncio.sleep(random.uniform(1.2, 2.5))
                        r4_name, r4_desc = random.choice(THREAD_ROLES)
                        wh_extra = await generate_text(
                            f"直前のレス「{bot_extra}」に1行で軽く返して。",
                            context_logs=build_channel_context(channel_id),
                            speaker=GENJUMIN_NAME,
                            style=f"{r4_name}: {r4_desc}",
                        )
                        if not await send_alternate_message(
                            message.channel, channel_id, "webhook", wh_extra
                        ):
                            break

            save_cache()
        except Exception as e:
            print(f"REPLY ERROR: {e}")


async def main():
    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
