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
MEAL_LOG_PATH = Path("meal_log.json")

MAX_CACHE_PER_CHANNEL = 120
PROMPT_HISTORY_LIMIT = 18
MAX_TARGET_KCAL = 1000
TALK_LOOP_INTERVAL_RANGE = (12.0, 24.0)

# 曜日別スケジュール（weekday: 0=月, 1=火, 2=水, 3=木, 4=金, 5=土, 6=日）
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
            {"id": "0500_water", "label": "水1杯飲む（起床後・200ml）"},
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
    "sleep_mode": False,
    "pending_messages": {},
    "records": [],
    "last_fired": {},
}
MEAL_DATA: dict = {
    "target_kcal": MAX_TARGET_KCAL,
    "records": [],
}
ALARMS: list[dict] = []
ACTIVE_TALK_CHANNELS: set[int] = set()
AUTO_TALK_ENABLED = True
AUTO_TALK_INTERVAL_SEC = 420


# =========================================================
# ヘルパー（静粛・スリープ判定）
# =========================================================
def is_schedule_channel(channel_id: int) -> bool:
    scid = SCHEDULE_DATA.get("channel_id")
    return scid is not None and int(channel_id) == int(scid)


def is_sleeping() -> bool:
    return bool(SCHEDULE_DATA.get("sleep_mode", False))


# =========================================================
# JSON読み書き（破損・旧形式の自動修復付き）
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


def load_history_cache() -> None:
    loaded = load_json(CACHE_PATH, {})
    HISTORY_CACHE.clear()
    if not isinstance(loaded, dict):
        save_json(CACHE_PATH, {})
        return

    repaired = False
    for key, val in loaded.items():
        if not isinstance(val, list):
            repaired = True
            continue
        cleaned = []
        for item in val:
            if isinstance(item, dict) and "content" in item:
                cleaned.append({
                    "ts": str(item.get("ts", "")),
                    "author": str(item.get("author", "unknown")),
                    "content": str(item.get("content", ""))[:600],
                    "is_bot": bool(item.get("is_bot", False)),
                })
            elif isinstance(item, str):
                cleaned.append({
                    "ts": "",
                    "author": "log",
                    "content": item[:600],
                    "is_bot": False,
                })
                repaired = True
            else:
                repaired = True
        HISTORY_CACHE[str(key)] = cleaned[-MAX_CACHE_PER_CHANNEL:]

    if repaired:
        save_json(CACHE_PATH, HISTORY_CACHE)


def load_schedule_data() -> None:
    loaded = load_json(SCHEDULE_LOG_PATH, {})
    if isinstance(loaded, dict):
        if loaded.get("channel_id"):
            SCHEDULE_DATA["channel_id"] = int(loaded["channel_id"])
        if isinstance(loaded.get("sleep_mode"), bool):
            SCHEDULE_DATA["sleep_mode"] = loaded["sleep_mode"]
        if isinstance(loaded.get("pending_messages"), dict):
            SCHEDULE_DATA["pending_messages"] = loaded["pending_messages"]
        if isinstance(loaded.get("records"), list):
            SCHEDULE_DATA["records"] = loaded["records"]
        if isinstance(loaded.get("last_fired"), dict):
            SCHEDULE_DATA["last_fired"] = loaded["last_fired"]


def save_schedule_data() -> None:
    save_json(SCHEDULE_LOG_PATH, SCHEDULE_DATA)


def load_meal_data() -> None:
    loaded = load_json(MEAL_LOG_PATH, {})
    if isinstance(loaded, dict):
        tk = loaded.get("target_kcal")
        if isinstance(tk, int) and 0 < tk <= MAX_TARGET_KCAL:
            MEAL_DATA["target_kcal"] = tk
        if isinstance(loaded.get("records"), list):
            MEAL_DATA["records"] = loaded["records"]


def save_meal_data() -> None:
    save_json(MEAL_LOG_PATH, MEAL_DATA)


def append_history(channel_id: int, author: str, content: str, is_bot: bool) -> None:
    key = str(channel_id)
    existing = HISTORY_CACHE.get(key, [])
    if not isinstance(existing, list):
        existing = []
    dq = deque(existing, maxlen=MAX_CACHE_PER_CHANNEL)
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
# 送信（原住民だけWebhook、なんJ民A/BはBot本体で発言）
# =========================================================
async def send_as_role(
    channel: discord.abc.Messageable,
    content: str,
    role_name: str,
    reply_to: discord.Message | None = None,
) -> None:
    content = content[:1900]
    if role_name == "原住民" and WEBHOOK_URL:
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
    raw_logs = HISTORY_CACHE.get(str(channel_id), [])
    if not isinstance(raw_logs, list):
        raw_logs = []

    lines: list[str] = []
    for x in raw_logs[-PROMPT_HISTORY_LIMIT:]:
        if isinstance(x, dict):
            author = str(x.get("author", "unknown"))
            content = str(x.get("content", ""))
            lines.append(f"{author}: {content}")
        elif isinstance(x, str):
            lines.append(x)

    formatted = "\n".join(lines) or "（ログなし）"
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
        await asyncio.sleep(0.35)

    SCHEDULE_DATA["last_fired"][f"{item['id']}:{date_str}"] = date_str
    save_schedule_data()


# =========================================================
# バックグラウンドループ
# =========================================================
async def continuous_talk_loop() -> None:
    await client.wait_until_ready()
    while not client.is_closed():
        if is_sleeping() or not ACTIVE_TALK_CHANNELS:
            await asyncio.sleep(3.0)
            continue

        for cid in list(ACTIVE_TALK_CHANNELS):
            if is_sleeping() or cid not in ACTIVE_TALK_CHANNELS or is_schedule_channel(cid):
                continue
            ch = client.get_channel(cid)
            if isinstance(ch, (discord.TextChannel, discord.Thread)):
                await run_channel_turn(
                    ch,
                    extra_instruction="なんJ民同士の連続トーク中。直前のレスに煽り・皮肉・ツッコミで噛みつけ。",
                )
            await asyncio.sleep(random.uniform(*TALK_LOOP_INTERVAL_RANGE))


async def auto_talk_loop() -> None:
    await client.wait_until_ready()
    while not client.is_closed():
        await asyncio.sleep(AUTO_TALK_INTERVAL_SEC)
        if not AUTO_TALK_ENABLED or is_sleeping():
            continue
        for cid_str in list(HISTORY_CACHE.keys()):
            if not cid_str.isdigit():
                continue
            cid = int(cid_str)
            if cid in ACTIVE_TALK_CHANNELS or is_schedule_channel(cid):
                continue
            ch = client.get_channel(cid)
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
    load_history_cache()
    load_schedule_data()
    load_meal_data()
    try:
        await tree.sync()
    except Exception as e:
        print(f"TREE SYNC ERROR: {e}")
    client.loop.create_task(continuous_talk_loop())
    client.loop.create_task(auto_talk_loop())
    client.loop.create_task(schedule_and_alarm_loop())
    print(f"LOGGED IN: {client.user} (sleep_mode={is_sleeping()})")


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
            await ch.send(f"✅ 「{meta['label']}」クリア記録したで！")
        else:
            await ch.send(f"❌ 「{meta['label']}」スキップ記録したで。")


@client.event
async def on_message(message: discord.Message) -> None:
    if message.author.bot or not message.content:
        return

    # スケジュール設定チャンネルでは会話しない
    if is_schedule_channel(message.channel.id):
        return

    # スリープ中はログ保存だけして返信しない
    append_history(message.channel.id, message.author.display_name, message.content, is_bot=False)
    if is_sleeping():
        return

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
@tree.command(name="スリープ", description="Botの通常返信・自発トーク・連続トークを一括停止/再開する")
@app_commands.describe(操作="オン（静かにする） または オフ（再開する）")
@app_commands.choices(
    操作=[
        app_commands.Choice(name="オン", value="on"),
        app_commands.Choice(name="オフ", value="off"),
    ]
)
async def cmd_sleep(interaction: discord.Interaction, 操作: app_commands.Choice[str]) -> None:
    if 操作.value == "on":
        SCHEDULE_DATA["sleep_mode"] = True
        ACTIVE_TALK_CHANNELS.clear()
        save_schedule_data()
        await interaction.response.send_message(
            "スリープ**オン**にしたで。`/スリープ 操作:オフ` にするまで静かにしとくわ（スケジュール通知とコマンドは使える）。",
            ephemeral=True,
        )
    else:
        SCHEDULE_DATA["sleep_mode"] = False
        save_schedule_data()
        await interaction.response.send_message(
            "スリープ**オフ**にしたで。また喋り出すぞ。",
            ephemeral=True,
        )


@tree.command(name="トーク", description="なんJ民の連続トークを開始・終了する")
@app_commands.describe(操作="開始 または 終了 を選ぶ")
@app_commands.choices(
    操作=[
        app_commands.Choice(name="開始", value="start"),
        app_commands.Choice(name="終了", value="stop"),
    ]
)
async def cmd_talk(interaction: discord.Interaction, 操作: app_commands.Choice[str]) -> None:
    ch = interaction.channel
    if not isinstance(ch, (discord.TextChannel, discord.Thread)):
        await interaction.response.send_message("テキストチャンネルで使ってくれ。", ephemeral=True)
        return

    if 操作.value == "start":
        if is_schedule_channel(ch.id):
            await interaction.response.send_message(
                "ここはスケジュール専用チャンネルやからトークはできへんで。",
                ephemeral=True,
            )
            return
        if is_sleeping():
            await interaction.response.send_message(
                "今スリープ中やから、先に `/スリープ 操作:オフ` にしてくれ。",
                ephemeral=True,
            )
            return
        if ch.id in ACTIVE_TALK_CHANNELS:
            await interaction.response.send_message(
                "もうこのチャンネルで連続トーク中やで（`/トーク 操作:終了` で止められる）。",
                ephemeral=True,
            )
            return
        ACTIVE_TALK_CHANNELS.add(ch.id)
        await interaction.response.send_message(
            "連続トーク開始や！止めたいときは `/トーク 操作:終了` を押せ。",
            ephemeral=True,
        )
        asyncio.create_task(
            run_channel_turn(
                ch,
                extra_instruction="連続トーク開始の1発目。適当な煽りネタでスレを温めろ。",
            )
        )
    else:
        ACTIVE_TALK_CHANNELS.discard(ch.id)
        await interaction.response.send_message("連続トーク終了したで。", ephemeral=True)


@tree.command(name="振り返り", description="直近ログをなんJ民風に振り返る")
async def cmd_review(interaction: discord.Interaction) -> None:
    await interaction.response.defer()
    ch = interaction.channel
    if not isinstance(ch, (discord.TextChannel, discord.Thread)):
        await interaction.followup.send("テキストチャンネルで使ってくれ。", ephemeral=True)
        return

    await backfill_channel(ch)
    raw_logs = HISTORY_CACHE.get(str(ch.id), [])
    lines = [
        f"{x.get('author', '?')}: {x.get('content', '')}"
        for x in raw_logs[-20:]
        if isinstance(x, dict)
    ]
    log_text = "\n".join(lines) or "（ログなし）"
    prompt = (
        "次の直近ログをなんJ民らしく煽り・皮肉・総括を交えて短く振り返れ。\n"
        f"{log_text}"
    )
    try:
        summary = await generate_with_retry(prompt)
    except Exception as e:
        await interaction.followup.send(f"振り返り失敗や: {e}", ephemeral=True)
        return

    await send_as_role(ch, f"📜 **直近振り返り**\n{summary}", "原住民")
    await interaction.followup.send("振り返り投下したで", ephemeral=True)


@tree.command(name="記録", description="今日のタスク達成状況とカロリーをまとめて見る")
async def cmd_record(interaction: discord.Interaction) -> None:
    today = datetime.now(JST).strftime("%Y-%m-%d")
    task_recs = [r for r in SCHEDULE_DATA.get("records", []) if r.get("date") == today]
    done_cnt = sum(1 for r in task_recs if r.get("status") == "done")
    skip_cnt = sum(1 for r in task_recs if r.get("status") == "skip")

    meals = [r for r in MEAL_DATA.get("records", []) if r.get("date") == today]
    target = min(MEAL_DATA.get("target_kcal", MAX_TARGET_KCAL), MAX_TARGET_KCAL)
    total_kcal = sum(r.get("kcal", 0) for r in meals)
    remain = target - total_kcal
    kcal_status = f"残り {remain} kcal" if remain >= 0 else f"{abs(remain)} kcal オーバー"

    task_lines = [
        f"{'✅' if r.get('status') == 'done' else '❌'} {r.get('label', '')}"
        for r in task_recs[-15:]
    ] or ["（今日のタスク記録なし）"]

    body = (
        f"**{today} 記録まとめ**\n"
        f"タスク: ✅ {done_cnt} / ❌ {skip_cnt}\n"
        + "\n".join(f"・{line}" for line in task_lines)
        + f"\n\nカロリー: **`{total_kcal} kcal`** / 目標 `{target} kcal`（{kcal_status}）"
    )
    await interaction.response.send_message(body, ephemeral=True)


@tree.command(name="息抜き", description="息抜き・雑談ネタを1つ投下する")
async def cmd_break_talk(interaction: discord.Interaction) -> None:
    ch = interaction.channel
    if not isinstance(ch, (discord.TextChannel, discord.Thread)):
        await interaction.response.send_message("テキストチャンネルで使ってくれ。", ephemeral=True)
        return
    if is_schedule_channel(ch.id):
        await interaction.response.send_message("スケジュール専用チャンネルでは投げへんで。", ephemeral=True)
        return
    if is_sleeping():
        await interaction.response.send_message("スリープ中やで（`/スリープ 操作:オフ` で解除）。", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    await run_channel_turn(
        ch,
        extra_instruction="息抜き雑談かくだらない煽りネタを1つ投下しろ。",
    )
    await interaction.followup.send("息抜き投下したで", ephemeral=True)


@tree.command(name="スケジュール設定", description="毎日のタスク通知チャンネルをここに設定する")
async def cmd_schedule_set(interaction: discord.Interaction) -> None:
    ch = interaction.channel
    if not isinstance(ch, (discord.TextChannel, discord.Thread)):
        await interaction.response.send_message("テキストチャンネルで使ってくれ。", ephemeral=True)
        return

    SCHEDULE_DATA["channel_id"] = ch.id
    ACTIVE_TALK_CHANNELS.discard(ch.id)
    save_schedule_data()
    await interaction.response.send_message(
        f"通知チャンネルを <#{ch.id}> に設定したで（このチャンネルでは通常の雑談コメントはせえへんようになる）。",
        ephemeral=True,
    )


@tree.command(name="食事", description="食べたものとカロリーを記録する（空欄ならAI推定）")
@app_commands.describe(食べたもの="例: 卵かけご飯", カロリー="分かれば数字で入力（空欄OK）")
async def cmd_meal(interaction: discord.Interaction, 食べたもの: str, カロリー: int | None = None) -> None:
    await interaction.response.defer()
    today = datetime.now(JST).strftime("%Y-%m-%d")
    estimated = False

    if カロリー is None:
        estimated = True
        est_prompt = (
            f"次の食べ物の一般的なおおよそのカロリー（kcal）を半角数字の整数1つだけで答えろ。"
            f"単位や説明は一切書くな。\n食べ物: {食べたもの}"
        )
        try:
            raw = await generate_with_retry(
                est_prompt,
                system_instruction="あなたは栄養計算機です。数値のみ返してください。",
            )
            digits = "".join(ch for ch in raw if ch.isdigit())
            kcal = int(digits) if digits else 0
        except Exception as e:
            print(f"KCAL EST ERROR: {e}")
            kcal = 0
    else:
        kcal = max(0, カロリー)

    MEAL_DATA["records"].append({
        "date": today,
        "item": 食べたもの,
        "kcal": kcal,
        "ts": datetime.now(JST).isoformat(),
    })
    save_meal_data()

    target = min(MEAL_DATA.get("target_kcal", MAX_TARGET_KCAL), MAX_TARGET_KCAL)
    today_total = sum(r["kcal"] for r in MEAL_DATA["records"] if r["date"] == today)
    remain = target - today_total
    est_note = "（AI推定）" if estimated else ""

    if remain >= 0:
        status = f"あと **{remain} kcal**"
    else:
        status = f"**{abs(remain)} kcal オーバー**やぞw"

    await interaction.followup.send(
        f"🍚 **{食べたもの}** : `{kcal} kcal` {est_note}\n"
        f"今日合計: **`{today_total} kcal`** ／ 目標 `{target} kcal`（{status}）"
    )


@tree.command(name="カロリー", description="今日の食事一覧と合計カロリーを見る")
async def cmd_calorie(interaction: discord.Interaction) -> None:
    today = datetime.now(JST).strftime("%Y-%m-%d")
    todays = [r for r in MEAL_DATA.get("records", []) if r["date"] == today]
    target = min(MEAL_DATA.get("target_kcal", MAX_TARGET_KCAL), MAX_TARGET_KCAL)

    if not todays:
        await interaction.response.send_message(
            f"今日（{today}）はまだ食事記録がないで（目標: `{target} kcal`）。",
            ephemeral=True,
        )
        return

    total = sum(r["kcal"] for r in todays)
    remain = target - total
    lines = [f"・{r['item']}：`{r['kcal']} kcal`" for r in todays]
    status = f"残り **{remain} kcal**" if remain >= 0 else f"**{abs(remain)} kcal オーバー**"

    body = (
        f"**{today} の食事**\n"
        + "\n".join(lines)
        + f"\n\n合計: **`{total} kcal`** ／ 目標 `{target} kcal`（{status}）"
    )
    await interaction.response.send_message(body, ephemeral=True)


if __name__ == "__main__":
    client.run(DISCORD_TOKEN)
