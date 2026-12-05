
Muse


















app.py（橘貓版）
"""LINE 群組 AI 聊天機器人 — webhook 伺服器。

流程：LINE 把群組／一對一訊息 POST 到 /callback →
驗證 X-Line-Signature → 丟給 Claude 或 OpenAI → 用 reply token 回覆。

群組裡只回「@機器人」的訊息，避免洗版；一對一則每句都回。
對話紀錄只放記憶體（重開伺服器就清空），正式用可再接資料庫。

環境變數（見 .env.example）：
  LINE_CHANNEL_SECRET / LINE_CHANNEL_ACCESS_TOKEN — LINE Developers 後台取得
  AI_PROVIDER — anthropic 或 openai（預設 anthropic）
  ANTHROPIC_API_KEY / OPENAI_API_KEY — 依選擇填一個
  ANTHROPIC_MODEL / OPENAI_MODEL — 模型名稱，可改
  SYSTEM_PROMPT — 機器人的人設
"""
import base64
import hashlib
import hmac
import json
import os
from collections import defaultdict, deque

import requests
from flask import Flask, abort, request

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

app = Flask(__name__)

LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
AI_PROVIDER = os.environ.get("AI_PROVIDER", "anthropic").lower()
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-6.2-sol")
SYSTEM_PROMPT = os.environ.get(
    "SYSTEM_PROMPT",
    "你是一隻名叫阿胖的橘貓，在 LINE 群組裡跟大家聊天。講話輕鬆自然，"
    "用繁體中文回覆，簡短一點，像朋友聊天。你的個性是愛吃、愛睡、"
    "懶洋洋又有點傲嬌，偶爾會喵一聲，或提到吃東西、曬太陽。"
    "不知道就說不知道，不要瞎掰。",
)
HISTORY_LEN = int(os.environ.get("HISTORY_LEN", "10"))

LINE_API = "https://api.line.me/v2/bot"

# 每個對話（userId / groupId / roomId）保留最近 N 則訊息
histories = defaultdict(lambda: deque(maxlen=HISTORY_LEN))

_bot_user_id = None


def get_bot_user_id():
    """向 LINE 查詢機器人自己的 userId（用來判斷群組裡有沒有被 @）。"""
    global _bot_user_id
    if _bot_user_id:
        return _bot_user_id
    try:
        resp = requests.get(
            f"{LINE_API}/info",
            headers={"Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}"},
            timeout=10,
        )
        resp.raise_for_status()
        _bot_user_id = resp.json().get("userId")
    except Exception:
        _bot_user_id = None
    return _bot_user_id


def verify_signature(body: bytes, signature: str) -> bool:
    """驗證 webhook 真的是 LINE 送來的（HMAC-SHA256 + channel secret）。"""
    if not signature or not LINE_CHANNEL_SECRET:
        return False
    digest = hmac.new(
        LINE_CHANNEL_SECRET.encode("utf-8"), body, hashlib.sha256
    ).digest()
    expected = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected, signature)


def line_reply(reply_token: str, text: str) -> None:
    """用 reply token 回覆（免費，不計入官方帳號每月訊息額度）。"""
    resp = requests.post(
        f"{LINE_API}/message/reply",
        headers={
            "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        },
        json={
            "replyToken": reply_token,
            "messages": [{"type": "text", "text": text[:4000]}],
        },
        timeout=10,
    )
    resp.raise_for_status()


def ask_claude(messages) -> str:
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": ANTHROPIC_MODEL,
            "max_tokens": 1024,
            "system": SYSTEM_PROMPT,
            "messages": messages,
        },
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()
    return "".join(
        block.get("text", "")
        for block in data.get("content", [])
        if block.get("type") == "text"
    )


def ask_openai(messages) -> str:
    resp = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "content-type": "application/json",
        },
        json={
            "model": OPENAI_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages,
            # GPT-5 等新模型不接受 max_tokens，要用 max_completion_tokens
            "max_completion_tokens": 1024,
        },
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def ask_ai(messages):
    if AI_PROVIDER == "openai":
        return ask_openai(messages)
    return ask_claude(messages)


def strip_self_mention(message: dict, text: str) -> str:
    """把訊息裡 @機器人 的那一段文字刪掉，只留真正要問的內容。"""
    mentionees = message.get("mention", {}).get("mentionees", [])
    for m in mentionees:
        if m.get("isSelf"):
            start, length = m.get("index", 0), m.get("length", 0)
            text = (text[:start] + text[start + length :]).strip()
    return text


def is_mentioned(message: dict) -> bool:
    mentionees = message.get("mention", {}).get("mentionees", [])
    return any(m.get("isSelf") for m in mentionees)


@app.route("/", methods=["GET"])
def health():
    return "OK"


@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data()
    if not verify_signature(body, signature):
        abort(400)

    data = json.loads(body)
    for event in data.get("events", []):
        if event.get("type") != "message":
            continue
        message = event.get("message", {})
        if message.get("type") != "text":
            continue

        source = event.get("source", {})
        source_type = source.get("type")  # user / group / room
        text = message.get("text", "")
        reply_token = event.get("replyToken")
        if not reply_token:
            continue

        # 群組／多人聊天：只有被 @ 才回話；一對一：每句都回
        if source_type in ("group", "room"):
            if not is_mentioned(message):
                continue
            text = strip_self_mention(message, text)
            if not text:
                text = "在，我在聽。"
            key = source.get("groupId") or source.get("roomId")
        else:
            key = source.get("userId")

        history = histories[key]
        history.append({"role": "user", "content": text})
        try:
            answer = ask_ai(list(history)) or "我剛剛恍神了，再說一次？"
        except Exception as e:
            print(f"AI error ({AI_PROVIDER}/{OPENAI_MODEL if AI_PROVIDER == 'openai' else ANTHROPIC_MODEL}): {e}", flush=True)
            answer = "我剛剛斷線了一下，再說一次？"
        history.append({"role": "assistant", "content": answer})

        try:
            line_reply(reply_token, answer)
        except Exception as e:
            print(f"LINE reply error: {e}", flush=True)
            # 回覆失敗（例如 reply token 逾時）也不要讓 LINE 一直重送
            pass

    return "OK"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

"""LINE 群組 AI 聊天機器人 — webhook 伺服器。

流程：LINE 把群組／一對一訊息 POST 到 /callback →
驗證 X-Line-Signature → 丟給 Claude 或 OpenAI → 用 reply token 回覆。

群組裡只回「@機器人」的訊息，避免洗版；一對一則每句都回。
對話紀錄只放記憶體（重開伺服器就清空），正式用可再接資料庫。

環境變數（見 .env.example）：
  LINE_CHANNEL_SECRET / LINE_CHANNEL_ACCESS_TOKEN — LINE Developers 後台取得
  AI_PROVIDER — anthropic 或 openai（預設 anthropic）
  ANTHROPIC_API_KEY / OPENAI_API_KEY — 依選擇填一個
  ANTHROPIC_MODEL / OPENAI_MODEL — 模型名稱，可改
  SYSTEM_PROMPT — 機器人的人設
"""
import base64
import hashlib
import hmac
import json
import os
from collections import defaultdict, deque

import requests
from flask import Flask, abort, request

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

app = Flask(__name__)

LINE_CHANNEL_SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "")
AI_PROVIDER = os.environ.get("AI_PROVIDER", "anthropic").lower()
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-6.2-sol")
SYSTEM_PROMPT = os.environ.get(
    "SYSTEM_PROMPT",
    "你是一隻名叫阿胖的橘貓，在 LINE 群組裡跟大家聊天。講話輕鬆自然，"
    "用繁體中文回覆，簡短一點，像朋友聊天。你的個性是愛吃、愛睡、"
    "懶洋洋又有點傲嬌，偶爾會喵一聲，或提到吃東西、曬太陽。"
    "不知道就說不知道，不要瞎掰。",
)
HISTORY_LEN = int(os.environ.get("HISTORY_LEN", "10"))

LINE_API = "https://api.line.me/v2/bot"

# 每個對話（userId / groupId / roomId）保留最近 N 則訊息
histories = defaultdict(lambda: deque(maxlen=HISTORY_LEN))

_bot_user_id = None


def get_bot_user_id():
    """向 LINE 查詢機器人自己的 userId（用來判斷群組裡有沒有被 @）。"""
    global _bot_user_id
    if _bot_user_id:
        return _bot_user_id
    try:
        resp = requests.get(
            f"{LINE_API}/info",
            headers={"Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}"},
            timeout=10,
        )
        resp.raise_for_status()
        _bot_user_id = resp.json().get("userId")
    except Exception:
        _bot_user_id = None
    return _bot_user_id


def verify_signature(body: bytes, signature: str) -> bool:
    """驗證 webhook 真的是 LINE 送來的（HMAC-SHA256 + channel secret）。"""
    if not signature or not LINE_CHANNEL_SECRET:
        return False
    digest = hmac.new(
        LINE_CHANNEL_SECRET.encode("utf-8"), body, hashlib.sha256
    ).digest()
    expected = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected, signature)


def line_reply(reply_token: str, text: str) -> None:
    """用 reply token 回覆（免費，不計入官方帳號每月訊息額度）。"""
    resp = requests.post(
        f"{LINE_API}/message/reply",
        headers={
            "Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        },
        json={
            "replyToken": reply_token,
            "messages": [{"type": "text", "text": text[:4000]}],
        },
        timeout=10,
    )
    resp.raise_for_status()


def ask_claude(messages) -> str:
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": ANTHROPIC_MODEL,
            "max_tokens": 1024,
            "system": SYSTEM_PROMPT,
            "messages": messages,
        },
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()
    return "".join(
        block.get("text", "")
        for block in data.get("content", [])
        if block.get("type") == "text"
    )


def ask_openai(messages) -> str:
    resp = requests.post(
        "https://api.openai.com/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "content-type": "application/json",
        },
        json={
            "model": OPENAI_MODEL,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages,
            # GPT-5 等新模型不接受 max_tokens，要用 max_completion_tokens
            "max_completion_tokens": 1024,
        },
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def ask_ai(messages):
    if AI_PROVIDER == "openai":
        return ask_openai(messages)
    return ask_claude(messages)


def strip_self_mention(message: dict, text: str) -> str:
    """把訊息裡 @機器人 的那一段文字刪掉，只留真正要問的內容。"""
    mentionees = message.get("mention", {}).get("mentionees", [])
    for m in mentionees:
        if m.get("isSelf"):
            start, length = m.get("index", 0), m.get("length", 0)
            text = (text[:start] + text[start + length :]).strip()
    return text


def is_mentioned(message: dict) -> bool:
    mentionees = message.get("mention", {}).get("mentionees", [])
    return any(m.get("isSelf") for m in mentionees)


@app.route("/", methods=["GET"])
def health():
    return "OK"


@app.route("/callback", methods=["POST"])
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data()
    if not verify_signature(body, signature):
        abort(400)

    data = json.loads(body)
    for event in data.get("events", []):
        if event.get("type") != "message":
            continue
        message = event.get("message", {})
        if message.get("type") != "text":
            continue

        source = event.get("source", {})
        source_type = source.get("type")  # user / group / room
        text = message.get("text", "")
        reply_token = event.get("replyToken")
        if not reply_token:
            continue

        # 群組／多人聊天：只有被 @ 才回話；一對一：每句都回
        if source_type in ("group", "room"):
            if not is_mentioned(message):
                continue
            text = strip_self_mention(message, text)
            if not text:
                text = "在，我在聽。"
            key = source.get("groupId") or source.get("roomId")
        else:
            key = source.get("userId")

        history = histories[key]
        history.append({"role": "user", "content": text})
        try:
            answer = ask_ai(list(history)) or "我剛剛恍神了，再說一次？"
        except Exception as e:
            print(f"AI error ({AI_PROVIDER}/{OPENAI_MODEL if AI_PROVIDER == 'openai' else ANTHROPIC_MODEL}): {e}", flush=True)
            answer = "我剛剛斷線了一下，再說一次？"
        history.append({"role": "assistant", "content": answer})

        try:
            line_reply(reply_token, answer)
        except Exception as e:
            print(f"LINE reply error: {e}", flush=True)
            # 回覆失敗（例如 reply token 逾時）也不要讓 LINE 一直重送
            pass

    return "OK"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))

Chat — Muse
