import asyncio
import os
import random
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord.ext import commands, tasks
from flask import Flask
import nest_asyncio
from google import genai

nest_asyncio.apply()

# =====================
# 環境変数 / 直書き設定
# =====================
DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]          # RenderのEnvironmentに残す
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]        # RenderのEnvironmentに残す

WEBHOOK_URL = "ここにWebhookのURLを貼る"
TARGET_CHANNEL_ID = 123456789012345678               # 数字のみ（クォーテーション不要）
OWNER_ID = 0                                         # メンションしたければ自分のIDを数字で

JST = ZoneInfo("Asia/Tokyo")

# =====================
# キャラ設定（あとで名前・アイコンURLを書き換え）
# =====================
CHARACTERS = [
    {
        "name": "妖怪イッチ（仮）",
        "avatar_url": "",  # 例: "https://..."
        "role": "7年風呂なし・15年引きこもりの反面教師枠。サボりそうな時に危機感を煽る。",
    },
    {
        "name": "リアルガチ民（仮）",
        "avatar_url": "",
        "role": "まずは顔洗え・お湯かぶれ・30cm四方だけ片付けろとハードルを極限まで下げる現実派。",
    },
    {
        "name": "逆転J民（仮）",
        "avatar_url": "",
        "role": "底辺からの這い上がり狙い。勉強や運動に便乗して向上心を焚きつける。",
    },
    {
        "name": "古参ストッパー（仮）",
        "avatar_url": "",
        "role": "またお前か、でも生きとるだけで偉い。張り切りすぎを止める冷笑見守り枠。",
    },
]

MOB_NAMES = [
    "風吹けば名無し",
    "風吹けば名無し",
    "風吹けば名無し",
    "ID:nanj_mob",
    "名無しさん",
]

# =====================
# アラーム初期設定（HH:MM -> 文言）
# =====================
ALARMS: dict[str, str] = {
    "07:30": "ラジオ体操の時間やで！体動かすんご",
    "11:00": "水飲んだか？1.2L目標やぞ。ちょっとだけでも動け",
    "16:00": "勉強10分だけでも開くか。1ページ進めたら勝ちや",
    "23:30": "そろそろ寝る準備やで。夜更かしすると明日ワイみたいになるぞ",
}
fired_today: set[str] = set()
last_alarm_date: str = ""

# =====================
# 初期化
# =====================
client_genai = genai.Client(api_key=GEMINI_API_KEY)

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)

# Render Web Service 用ヘルスチェック
app = Flask(__name__)


@app.route("/")
def health():
    return "OK", 200


async def send_webhook(content: str, username: str, avatar_url: str | None = None):
    if not WEBHOOK_URL or "ここにWebhookのURL" in WEBHOOK_URL:
        return
    payload = {"content": content[:2000], "username": username[:80]}
    if avatar_url:
        payload["avatar_url"] = avatar_url
    async with aiohttp.ClientSession() as session:
        async with session.post(WEBHOOK_URL, json=payload) as resp:
            if resp.status >= 400:
                text = await resp.text()
                print(f"[Webhook Error] {resp.status}: {text}")


def format_2ch_line(res_no: int, text: str) -> str:
    clean = text.strip().replace("\n", " ")
    return f"{res_no} ：**{clean}**"


async def generate_reply(persona_desc: str, context_text: str, is_mob: bool) -> str:
    style_hint = (
        "2ch/なんJのモブ住民として、短く1〜2行で相槌・草・ツッコミ・軽い共感を返せ。"
        "陰湿な人格攻撃や過度な煽りは禁止。"
    ) if is_mob else (
        f"あなたは次のなんJ民キャラだ: {persona_desc}\n"
        "2ch/なんJ口調で短く（1〜3行）レスを返せ。底辺からの自分磨きや生活改善を後押しする温度感にすること。"
        "過激な誹謗中傷や自傷を連想させる表現は禁止。"
    )
    prompt = f"{style_hint}\n\n直近のやり取り:\n{context_text}"

    def _call():
        res = client_genai.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        return res.text or "草"

    return await asyncio.to_thread(_call)


# =====================
# イベント
# =====================
@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    if not auto_thread_loop.is_running():
        auto_thread_loop.start()
    if not alarm_loop.is_running():
        alarm_loop.start()


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or message.webhook_id is not None:
        return
    if TARGET_CHANNEL_ID and message.channel.id != TARGET_CHANNEL_ID:
        return

    # コマンドは先に処理
    if message.content.startswith("!"):
        await bot.process_commands(message)
        return

    # 自分が喋ったら数レス反応（2〜4人）
    reply_count = random.randint(2, 4)
    base_res = random.randint(12, 400)

    # 個性派とモブを混ぜる
    pool = [("char", c) for c in CHARACTERS] + [("mob", None)] * 3
    chosen = random.sample(pool, k=min(reply_count, len(pool)))

    for i, (kind, char_obj) in enumerate(chosen):
        await asyncio.sleep(random.uniform(1.8, 4.5))
        if kind == "char":
            text = await generate_reply(char_obj["role"], message.content, is_mob=False)
            line = format_2ch_line(base_res + i, text)
            await send_webhook(line, char_obj["name"], char_obj["avatar_url"] or None)
        else:
            text = await generate_reply("", message.content, is_mob=True)
            line = format_2ch_line(base_res + i, text)
            mob_name = random.choice(MOB_NAMES)
            await send_webhook(line, mob_name, None)


# =====================
# 自主発言（スレ伸ばし）
# =====================
@tasks.loop(minutes=90)
async def auto_thread_loop():
    now = datetime.now(JST)
    # 深夜2時〜6時は静かにする
    if 2 <= now.hour < 6:
        return

    channel = bot.get_channel(TARGET_CHANNEL_ID) if TARGET_CHANNEL_ID else None
    if channel is None:
        return

    starter = random.choice(CHARACTERS)
    seed = "引きこもりや底辺からの生活リズム改善・勉強・運動について、スレを立てる感じで一言独り言を言え。"
    opener = await generate_reply(starter["role"], seed, is_mob=False)
    await send_webhook(f"1 ：**{opener.strip()}**", starter["name"], starter["avatar_url"] or None)

    await asyncio.sleep(random.uniform(2.5, 5.0))
    mob_reply = await generate_reply("", opener, is_mob=True)
    await send_webhook(f"2 ：**{mob_reply.strip()}**", random.choice(MOB_NAMES), None)


# =====================
# アラームコマンド＆ループ
# =====================
@bot.command(name="alarm")
async def cmd_alarm(ctx: commands.Context, hhmm: str, *, msg: str):
    """使い方: !alarm 08:00 顔洗う時間やで"""
    try:
        datetime.strptime(hhmm, "%H:%M")
    except ValueError:
        await ctx.send("時刻は `HH:MM`（例: `07:30`）で指定してくれ。")
        return
    ALARMS[hhmm] = msg
    await ctx.send(f"アラーム登録したで: `{hhmm}` → {msg}")


@bot.command(name="alarms")
async def cmd_alarms(ctx: commands.Context):
    if not ALARMS:
        await ctx.send("登録されてるアラームはないで。")
        return
    lines = [f"`{k}` : {v}" for k, v in sorted(ALARMS.items())]
    await ctx.send("\n".join(lines))


@bot.command(name="alarm_del")
async def cmd_alarm_del(ctx: commands.Context, hhmm: str):
    if ALARMS.pop(hhmm, None) is not None:
        await ctx.send(f"`{hhmm}` のアラーム消したで。")
    else:
        await ctx.send(f"`{hhmm}` は見つからんかった。")


@tasks.loop(seconds=30)
async def alarm_loop():
    global last_alarm_date
    now = datetime.now(JST)
    today_str = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")

    if today_str != last_alarm_date:
        fired_today.clear()
        last_alarm_date = today_str

    key = f"{today_str}_{hhmm}"
    if hhmm in ALARMS and key not in fired_today:
        fired_today.add(key)
        channel = bot.get_channel(TARGET_CHANNEL_ID) if TARGET_CHANNEL_ID else None
        if channel is None:
            return
        mention = f"<@{OWNER_ID}> " if OWNER_ID else ""
        await channel.send(f"{mention}⏰ **{ALARMS[hhmm]}**")


async def main():
    port = int(os.environ.get("PORT", "10000"))
    loop = asyncio.get_running_loop()
    loop.run_in_executor(None, lambda: app.run(host="0.0.0.0", port=port, use_reloader=False))
    async with bot:
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
