import asyncio
import json
import os
import random
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from google import genai
from google.genai import types
from google.genai.errors import APIError

# =========================================================
# 環境変数・定数
# =========================================================
DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip()
SCHEDULE_CHANNEL_ID_ENV = os.environ.get("SCHEDULE_CHANNEL_ID", "").strip()

PRIMARY_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS = [
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
]

JST = timezone(timedelta(hours=9))
CACHE_PATH = Path("history_cache.json")
SCHEDULE_LOG_PATH = Path("schedule_log.json")

MAX_CACHE_PER_CHANNEL = 120
PROMPT_HISTORY_LIMIT = 18

# 曜日別スケジュール（weekday: 0=月, 1=火, 2=水, 3=木, 4=金, 5=土, 6=日）
# tasks の1要素ごとに1メッセージ送信し、それぞれに ✅ ❌ が付く
DAILY_SCHEDULE = [
    {
        "id": "wake_0500",
        "hour": 5,
        "minute": 0,
        "days": None,
        "greeting": "起きたか〜？おはようやで",
        "tasks": [
            {"id": "0500_toilet", "label": "トイレ"},
            {"id": "0500_wash", "label": "洗顔"},
            {"id": "0500_moist", "label": "保湿"},
            {"id": "0500_water", "label": "水1杯飲む"},
        ],
    },
    {
        "id": "study_0530",
        "hour": 5,
        "minute": 30,
        "days": None,
        "greeting": "5:30や、勉強スタートやぞ",
        "tasks": [
            {"id": "0530_study", "label": "勉強（5:30〜6:30）"},
        ],
    },
    {
        "id": "break_0630",
        "hour": 6,
        "minute": 30,
        "days": None,
        "greeting": "おつかれ、休憩タイムや",
        "tasks": [
            {"id": "0630_break", "label": "休憩（6:30〜7:00）"},
            {"id": "0630_dumbbell", "label": "ダンベル運動（片手100回ずつ）"},
        ],
    },
    {
        "id": "move_0700",
        "hour": 7,
        "minute": 0,
        "days": None,
        "greeting": "体動かす時間やで〜",
        "tasks": [
            {"id": "0700_radio", "label": "ラジオ体操第一・第二"},
            {"id": "0700_walk", "label": "ウォーキング20分"},
        ],
    },
    {
        "id": "study_0730",
        "hour": 7,
        "minute": 30,
        "days": None,
        "greeting": "汗かいたら机戻れよ",
        "tasks": [
            {"id": "0730_study", "label": "勉強（7:30〜8:30）"},
        ],
    },
    {
        "id": "clean_0830",
        "hour": 8,
        "minute": 30,
        "days": None,
        "greeting": "ちょっと部屋整えとこか",
        "tasks": [
            {"id": "0830_clean", "label": "掃除など（8:30〜9:00）"},
        ],
    },
    {
        "id": "study_0900",
        "hour": 9,
        "minute": 0,
        "days": None,
        "greeting": "9時や、朝飯も忘んなよ",
        "tasks": [
            {"id": "0900_study", "label": "勉強（9:00〜10:00）"},
            {"id": "0900_breakfast", "label": "朝飯（5分休憩中）"},
            {"id": "0900_dish", "label": "皿洗い（5分休憩中）"},
        ],
    },
    {
        "id": "study_1000",
        "hour": 10,
        "minute": 0,
        "days": None,
        "greeting": "10時枠いくで",
        "tasks": [
            {"id": "1000_study", "label": "勉強（10:00〜11:00）"},
        ],
    },
    {
        "id": "study_1100",
        "hour": 11,
        "minute": 0,
        "days": None,
        "greeting": "昼前のラストスパートや",
        "tasks": [
            {"id": "1100_study", "label": "勉強（11:00〜12:00）"},
        ],
    },
    {
        "id": "midday_mwf_1200",
        "hour": 12,
        "minute": 0,
        "days": {0, 2, 4},  # 月・水・金
        "greeting": "昼や！今日はシャワーの日やで",
        "tasks": [
            {"id": "1200_shower", "label": "シャワー（月・水・金）"},
            {"id": "1200_dumbbell", "label": "ダンベル運動（片手100回ずつ）"},
            {"id": "1200_nap", "label": "休憩・昼寝（12:00〜13:00）"},
        ],
    },
    {
        "id": "midday_other_1200",
        "hour": 12,
        "minute": 0,
        "days": {1, 3, 5, 6},  # 火・木・土・日
        "greeting": "昼や！今日はシャワーなしの日や",
        "tasks": [
            {"id": "1200_dumbbell", "label": "ダンベル運動（片手100回ずつ）"},
            {"id": "1200_nap", "label": "休憩・昼寝（12:00〜13:00）"},
        ],
    },
    {
        "id": "study_1300",
        "hour": 13,
        "minute": 0,
        "days": None,
        "greeting": "午後スタート、ダレんなよ",
        "tasks": [
            {"id": "1300_study", "label": "勉強（13:00〜14:00）"},
        ],
    },
    {
        "id": "study_1400",
        "hour": 14,
        "minute": 0,
        "days": None,
        "greeting": "14時枠や",
        "tasks": [
            {"id": "1400_study", "label": "勉強（14:00〜15:00）"},
        ],
    },
    {
        "id": "study_1500",
        "hour": 15,
        "minute": 0,
        "days": None,
        "greeting": "15時、眠気くる頃やけど踏ん張れ",
        "tasks": [
            {"id": "1500_study", "label": "勉強（15:00〜16:00）"},
        ],
    },
    {
        "id": "study_1600",
        "hour": 16,
        "minute": 0,
        "days": None,
        "greeting": "最後の勉強枠やで",
        "tasks": [
            {"id": "1600_study", "label": "勉強（16:00〜17:00）"},
        ],
    },
    {
        "id": "evening_mwf_1700",
        "hour": 17,
        "minute": 0,
        "days": {0, 2, 4},  # 月・水・金
        "greeting": "おつかれ！夜ルーティンいくで",
        "tasks": [
            {"id": "1700_dinner", "label": "夜飯"},
            {"id": "1700_clean", "label": "掃除"},
            {"id": "1700_prep", "label": "明日の準備"},
            {"id": "1700_brush", "label": "歯磨き"},
            {"id": "1700_dumbbell", "label": "ダンベル運動（片手100回ずつ）"},
            {"id": "1700_rest", "label": "休憩"},
        ],
    },
    {
        "id": "evening_other_1700",
        "hour": 17,
        "minute": 0,
        "days": {1, 3, 5, 6},  # 火・木・土・日
        "greeting": "おつかれ！夕方の洗顔からいこか",
        "tasks": [
            {"id": "1700_wash", "label": "洗顔（夕方）"},
            {"id": "1700_dinner", "label": "夜飯"},
            {"id": "1700_clean", "label": "掃除"},
            {"id": "1700_prep", "label": "明日の準備"},
            {"id": "1700_brush", "label": "歯磨き"},
            {"id": "1700_dumbbell", "label": "ダンベル運動（片手100回ずつ）"},
            {"id": "1700_rest", "label": "休憩"},
        ],
    },
]

THREAD_ROLES = [
    {"name": "なんJ民A", "tone": "煽り気味の定番なんJ語録と皮肉。短文でテンポ重視。"},
    {"name": "なんJ民B", "tone": "冷笑・ツッコミ役。過激なヤジや呆れを混ぜる。"},
    {"name": "原住民", "tone": "古参気取りで上から目線。独自解釈や暴言ぎみの感想を言う。"},
]

SYSTEM_INSTRUCTION = """
あなたはDiscordのなんJ風スレ住人Bot「なんJ民」です。
- なんJ風の煽り・皮肉・暴言・砕けた口調を許容しつつ、テンポよく短めに返す。
- 同じ発言者が連続しないように、直前の流れを踏まえて噛みつく。
- 事実確認が必要な捏造や個人情報・外部攻撃の指示は出さない。
"""

# =========================================================
# 初期化
# =========================================================
intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.reactions = True

client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
genai_client = genai.Client(api_key=GEMINI_API_KEY)

CHANNEL_LOCKS: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
LAST_SPEAKER: dict[int, str] = {}
HISTORY_CACHE: dict[str, list[dict]] = {}
SCHEDULE_DATA: dict = {
    "channel_id": int(SCHEDULE_CHANNEL_ID_ENV) if SCHEDULE_CHANNEL_ID_ENV.isdigit() else None,
    "pending_messages": {},  # {str(message_id): {"task_id": str, "label": str, "date": str}}
    "records": [],           # [{"date": "YYYY-MM-DD", "task_id": str, "label": str, "status": "done"|"skip", "ts": str}]
    "last_fired": {},
}
ALARMS: list[dict] = []
AUTO_TALK_ENABLED = True
AUTO_TALK_INTERVAL_SEC = 420


# =========================================================
# JSON読み書き
# =========================================================
def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"JSON LOAD ERROR ({path}): {e}")
        return default


def save_json(path: Path, data) -> None:
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        print(f"JSON SAVE ERROR ({path}): {e}")


def load_schedule_data() -> None:
    loaded = load_json(SCHEDULE_LOG_PATH, {})
    if isinstance(loaded, dict):
        if loaded.get("channel_id"):
            SCHEDULE_DATA["channel_id"] = loaded["channel_id"]
        if isinstance(loaded.get("pending_messages"), dict):
            SCHEDULE_DATA["pending_messages"] = loaded["pending_messages"]
        if isinstance(loaded.get("records"), list):
            SCHEDULE_DATA["records"] = loaded["records"]
        if isinstance(loaded.get("last_fired"), dict):
            SCHEDULE_DATA["last_fired"] = loaded["last_fired"]


def save_schedule_data() -> None:
    save_json(SCHEDULE_LOG_PATH, SCHEDULE_DATA)


def append_history(channel_id: int, author: str, content: str, is_bot: bool) -> None:
    key = str(channel_id)
    dq = deque(HISTORY_CACHE.get(key, []), maxlen=MAX_CACHE_PER_CHANNEL)
    dq.append({
        "ts": datetime.now(JST).isoformat(),
        "author": author,
        "content": content[:600],
        "is_bot": is_bot,
    })
    HISTORY_CACHE[key] = list(dq)
    save_json(CACHE_PATH, HISTORY_CACHE)


# =========================================================
# 503/429回避付き Gemini 呼び出し
# =========================================================
def _sync_generate(model: str, prompt: str, system_instruction: str) -> str:
    resp = genai_client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=1.0,
            max_output_tokens=320,
        ),
    )
    return (resp.text or "").strip()


async def generate_with_retry(prompt: str, system_instruction: str = SYSTEM_INSTRUCTION) -> str:
    models = [PRIMARY_MODEL] + [m for m in FALLBACK_MODELS if m != PRIMARY_MODEL]
    last_err: Exception | None = None

    for model in models:
        for attempt in range(3):
            try:
                text = await asyncio.wait_for(
                    asyncio.to_thread(_sync_generate, model, prompt, system_instruction),
                    timeout=25.0,
                )
                if text:
                    return text
                raise RuntimeError("Empty response from Gemini")
            except APIError as e:
                last_err = e
                code = getattr(e, "code", None)
                msg = str(e)
                is_transient = code in (429, 500, 502, 503, 504) or any(
                    k in msg for k in ("503", "429", "UNAVAILABLE", "overloaded", "RESOURCE_EXHAUSTED")
                )
                print(f"GEMINI APIError model={model} attempt={attempt+1} code={code}: {e}")
                if not is_transient:
                    break
            except asyncio.TimeoutError as e:
                last_err = e
                print(f"GEMINI TIMEOUT model={model} attempt={attempt+1}")
            except Exception as e:
                last_err = e
                print(f"GEMINI ERROR model={model} attempt={attempt+1}: {e}")
                break

            backoff = (2 ** attempt) + random.uniform(0.4, 1.8)
            await asyncio.sleep(backoff)

    raise RuntimeError(f"All models failed for 503/429/timeout: {last_err}")


# =========================================================
# 送信（Webhook優先 → 通常replyフォールバック）
# =========================================================
async def send_as_role(
    channel: discord.abc.Messageable,
    content: str,
    role_name: str,
    reply_to: discord.Message | None = None,
) -> None:
    content = content[:1900]
    if WEBHOOK_URL:
        try:
            async with aiohttp.ClientSession() as session:
                wh = discord.Webhook.from_url(WEBHOOK_URL, session=session)
                thread = channel if isinstance(channel, discord.Thread) else None
                kwargs = {"content": content, "username": role_name, "wait": False}
                if thread is not None:
                    kwargs["thread"] = thread
                await asyncio.wait_for(wh.send(**kwargs), timeout=10.0)
                return
        except Exception as e:
            print(f"WEBHOOK FALLBACK ({role_name}): {e}")

    if reply_to is not None:
        await reply_to.reply(content, mention_author=False)
    else:
        await channel.send(content)


def pick_next_role(channel_id: int) -> dict:
    prev = LAST_SPEAKER.get(channel_id)
    candidates = [r for r in THREAD_ROLES if r["name"] != prev] or THREAD_ROLES
    chosen = random.choice(candidates)
    LAST_SPEAKER[channel_id] = chosen["name"]
    return chosen


def build_prompt(channel_id: int, role: dict, extra_instruction: str = "") -> str:
    logs = HISTORY_CACHE.get(str(channel_id), [])[-PROMPT_HISTORY_LIMIT:]
    formatted = "\n".join(f"{x['author']}: {x['content']}" for x in logs) or "（ログなし）"
    return (
        f"あなたの役割: {role['name']}（{role['tone']}）\n"
        f"直前発言者との被り回避: {LAST_SPEAKER.get(channel_id, 'なし')}\n"
        f"{extra_instruction}\n\n"
        f"--- 直近ログ ---\n{formatted}\n"
        "上の流れを受けて1レスだけ返せ。"
    )


async def keep_typing_until(channel: discord.abc.Messageable, stop_event: asyncio.Event) -> None:
    try:
        while not stop_event.is_set():
            try:
                async with channel.typing():
                    await asyncio.wait_for(stop_event.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                continue
            except Exception:
                break
    except asyncio.CancelledError:
        pass


async def backfill_channel(channel: discord.abc.Messageable, limit: int = 40) -> None:
    key = str(getattr(channel, "id", ""))
    if not key or HISTORY_CACHE.get(key):
        return
    try:
        msgs = []
        async for m in channel.history(limit=limit):
            if m.content:
                msgs.append({
                    "ts": m.created_at.astimezone(JST).isoformat(),
                    "author": m.author.display_name,
                    "content": m.content[:600],
                    "is_bot": m.author.bot,
                })
        if msgs:
            msgs.reverse()
            HISTORY_CACHE[key] = msgs[-MAX_CACHE_PER_CHANNEL:]
            save_json(CACHE_PATH, HISTORY_CACHE)
    except Exception as e:
        print(f"BACKFILL SKIP ({key}): {e}")


async def run_channel_turn(
    channel: discord.abc.Messageable,
    extra_instruction: str = "",
    reply_to: discord.Message | None = None,
) -> None:
    channel_id = getattr(channel, "id", 0)
    lock = CHANNEL_LOCKS[channel_id]

    try:
        await asyncio.wait_for(lock.acquire(), timeout=5.0)
    except asyncio.TimeoutError:
        print(f"LOCK TIMEOUT: channel={channel_id}")
        return

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing_until(channel, stop_typing))

    try:
        await backfill_channel(channel)
        role = pick_next_role(channel_id)
        prompt = build_prompt(channel_id, role, extra_instruction=extra_instruction)
        reply_text = await generate_with_retry(prompt)
        await send_as_role(channel, reply_text, role["name"], reply_to=reply_to)
        append_history(channel_id, role["name"], reply_text, is_bot=True)
    except Exception as e:
        print(f"TURN ERROR channel={channel_id}: {e}")
    finally:
        stop_typing.set()
        typing_task.cancel()
        try:
            await typing_task
        except asyncio.CancelledError:
            pass
        if lock.locked():
            lock.release()


# =========================================================
# 各行動ごとにタスクメッセージ＋✅❌を送信
# =========================================================
async def send_daily_schedule_task(channel: discord.abc.Messageable, item: dict, date_str: str) -> None:
    ch_id = getattr(channel, "id", 0)
    await channel.send(item["greeting"])
    append_history(ch_id, "なんJ民", item["greeting"], is_bot=True)

    for task in item.get("tasks", []):
        task_msg = await channel.send(f"📋 **{task['label']}** （{date_str}）")
        try:
            await task_msg.add_reaction("✅")
            await task_msg.add_reaction("❌")
        except Exception as e:
            print(f"ADD REACTION ERROR ({task['id']}): {e}")

        SCHEDULE_DATA["pending_messages"][str(task_msg.id)] = {
            "task_id": task["id"],
            "label": task["label"],
            "date": date_str,
        }
        await asyncio.sleep(0.35)  # レート制限対策で少し間隔をあける

    SCHEDULE_DATA["last_fired"][f"{item['id']}:{date_str}"] = date_str
    save_schedule_data()


# =========================================================
# バックグラウンドループ
# =========================================================
async def auto_talk_loop() -> None:
    await client.wait_until_ready()
    while not client.is_closed():
        await asyncio.sleep(AUTO_TALK_INTERVAL_SEC)
        if not AUTO_TALK_ENABLED:
            continue
        for cid_str in list(HISTORY_CACHE.keys()):
            ch = client.get_channel(int(cid_str))
            if isinstance(ch, (discord.TextChannel, discord.Thread)):
                await run_channel_turn(ch, extra_instruction="自発的に息抜き・雑談・煽りネタを1つ投下しろ。")
                await asyncio.sleep(3.0)


async def schedule_and_alarm_loop() -> None:
    await client.wait_until_ready()
    while not client.is_closed():
        now = datetime.now(JST)
        date_str = now.strftime("%Y-%m-%d")
        stamp = now.strftime("%Y-%m-%d %H:%M")
        weekday = now.weekday()

        cid = SCHEDULE_DATA.get("channel_id")
        if cid:
            ch = client.get_channel(int(cid))
            if isinstance(ch, (discord.TextChannel, discord.Thread)):
                for item in DAILY_SCHEDULE:
                    allowed_days = item.get("days")
                    if allowed_days is not None and weekday not in allowed_days:
                        continue
                    fire_key = f"{item['id']}:{date_str}"
                    if (
                        item["hour"] == now.hour
                        and item["minute"] == now.minute
                        and fire_key not in SCHEDULE_DATA["last_fired"]
                    ):
                        await send_daily_schedule_task(ch, item, date_str)

        for alarm in ALARMS:
            if alarm["hour"] == now.hour and alarm["minute"] == now.minute and alarm["last_fired"] != stamp:
                alarm["last_fired"] = stamp
                ch = client.get_channel(alarm["channel_id"])
                if isinstance(ch, (discord.TextChannel, discord.Thread)):
                    await run_channel_turn(
                        ch,
                        extra_instruction=f"アラーム通知:「{alarm['label']}」の時間や。なんJ民らしく煽りつつ知らせろ。",
                    )
        await asyncio.sleep(20)


# =========================================================
# イベント・リアクション記録
# =========================================================
@client.event
async def on_ready() -> None:
    HISTORY_CACHE.update(load_json(CACHE_PATH, {}))
    load_schedule_data()
    try:
        await tree.sync()
    except Exception as e:
        print(f"TREE SYNC ERROR: {e}")
    client.loop.create_task(auto_talk_loop())
    client.loop.create_task(schedule_and_alarm_loop())
    print(f"LOGGED IN: {client.user}")


@client.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent) -> None:
    if client.user and payload.user_id == client.user.id:
        return

    meta = SCHEDULE_DATA["pending_messages"].get(str(payload.message_id))
    if not meta:
        return

    emoji = str(payload.emoji)
    if emoji not in ("✅", "❌"):
        return

    status = "done" if emoji == "✅" else "skip"
    now_iso = datetime.now(JST).isoformat()

    records = SCHEDULE_DATA["records"]
    updated = False
    for r in records:
        if r["date"] == meta["date"] and r["task_id"] == meta["task_id"]:
            r["status"] = status
            r["label"] = meta["label"]
            r["ts"] = now_iso
            updated = True
            break
    if not updated:
        records.append({
            "date": meta["date"],
            "task_id": meta["task_id"],
            "label": meta["label"],
            "status": status,
            "ts": now_iso,
        })
    save_schedule_data()

    ch = client.get_channel(payload.channel_id)
    if isinstance(ch, (discord.TextChannel, discord.Thread)):
        if status == "done":
            await ch.send(f"✅ 「{meta['label']}」クリア記録したで！（`/今日` で今日の進捗見れるぞ）")
        else:
            await ch.send(f"❌ 「{meta['label']}」スキップ記録したで。しゃーない次いこ")


@client.event
async def on_message(message: discord.Message) -> None:
    if message.author.bot or not message.content:
        return

    append_history(message.channel.id, message.author.display_name, message.content, is_bot=False)
    asyncio.create_task(
        run_channel_turn(
            message.channel,
            extra_instruction=f"直前のユーザー発言「{message.content[:300]}」に反応しろ。",
            reply_to=message,
        )
    )


# =========================================================
# スラッシュコマンド
# =========================================================
@tree.command(name="スケジュール設定", description="スケジュール通知を送るチャンネルをここに設定する")
async def cmd_set_schedule(interaction: discord.Interaction) -> None:
    SCHEDULE_DATA["channel_id"] = interaction.channel_id
    save_schedule_data()
    await interaction.response.send_message(
        "このチャンネルをスケジュール通知先に設定したで！", ephemeral=True
    )


@tree.command(name="今日", description="今日のタスク達成状況（✅/❌）を一覧で見る")
async def cmd_today(interaction: discord.Interaction) -> None:
    today = datetime.now(JST).strftime("%Y-%m-%d")
    todays = [r for r in SCHEDULE_DATA.get("records", []) if r["date"] == today]
    if not todays:
        await interaction.response.send_message(f"今日（{today}）はまだ ✅/❌ の記録がないで。", ephemeral=True)
        return

    done_cnt = sum(1 for r in todays if r["status"] == "done")
    skip_cnt = sum(1 for r in todays if r["status"] == "skip")
    lines = [
        f"{'✅' if r['status'] == 'done' else '❌'} {r.get('label', r['task_id'])}"
        for r in todays
    ]
    body = f"**{today} の記録**（✅ {done_cnt} / ❌ {skip_cnt}）\n" + "\n".join(lines)
    await interaction.response.send_message(body, ephemeral=True)


@tree.command(name="記録", description="直近のタスク達成記録（✅/❌）を一覧で見る")
async def cmd_records(interaction: discord.Interaction) -> None:
    records = SCHEDULE_DATA.get("records", [])[-30:]
    if not records:
        await interaction.response.send_message("まだ記録がないで。", ephemeral=True)
        return

    done_cnt = sum(1 for r in records if r["status"] == "done")
    skip_cnt = sum(1 for r in records if r["status"] == "skip")
    lines = [
        f"{r['date']} : {'✅' if r['status'] == 'done' else '❌'} {r.get('label', r['task_id'])}"
        for r in reversed(records)
    ]
    body = f"**直近記録（最新30件）**（✅ {done_cnt} / ❌ {skip_cnt}）\n" + "\n".join(lines)
    await interaction.response.send_message(body[:1900], ephemeral=True)


@tree.command(name="テスト起床", description="今すぐ5時起床の個別タスク＋✅/❌をテスト送信する")
async def cmd_test_wake(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True)
    date_str = datetime.now(JST).strftime("%Y-%m-%d")
    await send_daily_schedule_task(interaction.channel, DAILY_SCHEDULE[0], date_str)
    await interaction.followup.send("テスト送信したで！✅か❌押したら `/今日` で確認できるぞ", ephemeral=True)


@tree.command(name="トーク", description="なんJスレのトークを1レス進める")
@app_commands.describe(お題="振りたいネタ（任意）")
async def cmd_talk(interaction: discord.Interaction, お題: str = "") -> None:
    await interaction.response.defer(thinking=True)
    extra = f"お題「{お題}」でスレを進めろ。" if お題 else "今の流れで1レス進めろ。"
    await run_channel_turn(interaction.channel, extra_instruction=extra)
    await interaction.followup.send("投下したで", ephemeral=True)


@tree.command(name="振り返り", description="直近ログをなんJ風に振り返る")
async def cmd_recap(interaction: discord.Interaction) -> None:
    await interaction.response.defer(thinking=True)
    await run_channel_turn(interaction.channel, extra_instruction="直近ログを3〜5行で皮肉まじりに総括しろ。")
    await interaction.followup.send("振り返り完了", ephemeral=True)


@tree.command(name="息抜き", description="息抜きネタを1つ出す")
async def cmd_break(interaction: discord.Interaction) -> None:
    await interaction.response.defer(thinking=True)
    await run_channel_turn(interaction.channel, extra_instruction="作業の息抜きになるくだらない雑談・ミニネタを1つ出せ。")
    await interaction.followup.send("息抜き投下", ephemeral=True)


@tree.command(name="アラーム", description="JSTで指定時刻アラームを設定する")
@app_commands.describe(時="0-23", 分="0-59", ラベル="通知内容")
async def cmd_alarm(interaction: discord.Interaction, 時: int, 分: int, ラベル: str = "時間やぞ") -> None:
    if not (0 <= 時 <= 23 and 0 <= 分 <= 59):
        await interaction.response.send_message("時刻が不正や（0-23時, 0-59分）", ephemeral=True)
        return
    ALARMS.append({
        "channel_id": interaction.channel_id,
        "hour": 時,
        "minute": 分,
        "label": ラベル,
        "last_fired": "",
    })
    await interaction.response.send_message(f"{時:02d}:{分:02d} JST に「{ラベル}」をセットしたで", ephemeral=True)


if __name__ == "__main__":
    client.run(DISCORD_TOKEN)
