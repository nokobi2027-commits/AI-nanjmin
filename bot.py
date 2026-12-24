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
            SCHEDULE_DATA["channel_id"] = loaded["channel_id"]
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
                is_transient = code in (429, 500, 5）
