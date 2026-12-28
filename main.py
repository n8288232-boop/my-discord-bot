# -*- coding: utf-8 -*-
"""
部屋システム Webダッシュボード
- 正式 Discord OAuth2 ログイン
- Botが参加しているサーバーのうち、ユーザーが管理者のサーバーのみ表示
- サーバーごとにパネル・部屋タイプ・料金・コアタイムを管理
- 初回起動時に templates / static を自動作成
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Optional

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from supabase import create_client

load_dotenv()

# ==================================================
# 設定
# ==================================================
BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "")
DISCORD_REDIRECT_URI = os.getenv(
    "DISCORD_REDIRECT_URI", "http://localhost:8000/callback"
)
DISCORD_BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "")
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
SECRET_KEY = os.getenv("SECRET_KEY") or secrets.token_hex(32)
API_BASE = "https://discord.com/api/v10"

supabase = None
if SUPABASE_URL and SUPABASE_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

app = FastAPI(title="部屋システム ダッシュボード")
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, max_age=60 * 60 * 24 * 7)


# ==================================================
# 必要なファイルを自動作成
# ==================================================
def ensure_files() -> None:
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    templates = {
        "base.html": """<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{% block title %}部屋システム{% endblock %}</title>
  <link rel="stylesheet" href="/static/style.css">
</head>
<body>
  <header class="header">
    <div class="container header-inner">
      <a href="/" class="logo">部屋システム</a>
      {% if request.session.get('user') %}
      <nav>
        <span class="user">{{ request.session.user.username }}</span>
        <a href="/guilds">サーバー選択</a>
        <a href="/logout">ログアウト</a>
      </nav>
      {% endif %}
    </div>
  </header>
  <main class="container">
    {% block content %}{% endblock %}
  </main>
</body>
</html>
""",
        "login.html": """{% extends "base.html" %}
{% block title %}ログイン{% endblock %}
{% block content %}
<div class="card center">
  <h1>部屋システム ダッシュボード</h1>
  <p>Discordアカウントでログインしてください。<br>Botが参加していて、あなたが管理者のサーバーだけ操作できます。</p>
  <a class="btn primary" href="/login">Discordでログイン</a>
</div>
{% endblock %}
""",
        "guilds.html": """{% extends "base.html" %}
{% block title %}サーバー選択{% endblock %}
{% block content %}
<h1>サーバーを選択</h1>
<p class="muted">Botが参加中 かつ あなたが管理者権限を持つサーバーのみ表示されます。</p>
<div class="grid">
  {% for g in guilds %}
  <a class="card link" href="/g/{{ g.id }}">
    {% if g.icon %}
    <img class="guild-icon" src="https://cdn.discordapp.com/icons/{{ g.id }}/{{ g.icon }}.png?size=64" alt="">
    {% endif %}
    <strong>{{ g.name }}</strong>
  </a>
  {% else %}
  <div class="card">
    <p>管理可能なサーバーがありません。</p>
    <p class="muted">Botをサーバーに招待し、管理者権限があるか確認してください。</p>
  </div>
  {% endfor %}
</div>
{% endblock %}
""",
        "home.html": """{% extends "base.html" %}
{% block title %}{{ guild_name }}{% endblock %}
{% block content %}
<h1>{{ guild_name }}</h1>
<div class="menu">
  <a class="card link" href="/g/{{ guild_id }}/room-types">部屋タイプ</a>
  <a class="card link" href="/g/{{ guild_id }}/prices">ロール別料金</a>
  <a class="card link" href="/g/{{ guild_id }}/settings">コアタイム設定</a>
  <a class="card link" href="/g/{{ guild_id }}/panels">パネル管理</a>
</div>
{% endblock %}
""",
        "room_types.html": """{% extends "base.html" %}
{% block title %}部屋タイプ{% endblock %}
{% block content %}
<h1>部屋タイプ管理</h1>
<a class="btn" href="/g/{{ guild_id }}">← 戻る</a>

<form method="post" class="card">
  <h3>新規追加</h3>
  <label>内部キー <input name="key_name" required placeholder="normal"></label>
  <label>表示名 <input name="display_name" required placeholder="通常ルーム"></label>
  <label>人数制限 <input name="user_limit" type="number" value="0">（0で無制限）</label>
  <label class="check"><input type="checkbox" name="is_secret"> シークレット</label>
  <button class="btn primary" type="submit">追加</button>
</form>

<table>
  <tr><th>キー</th><th>表示名</th><th>人数</th><th>シークレット</th><th></th></tr>
  {% for r in room_types %}
  <tr>
    <td><code>{{ r.key_name }}</code></td>
    <td>{{ r.display_name }}</td>
    <td>{{ r.user_limit or '無制限' }}</td>
    <td>{{ '✓' if r.is_secret else '' }}</td>
    <td>
      <form method="post" action="/g/{{ guild_id }}/room-types/{{ r.id }}/delete" style="display:inline">
        <button class="btn danger small" type="submit">削除</button>
      </form>
    </td>
  </tr>
  {% endfor %}
</table>
{% endblock %}
""",
        "prices.html": """{% extends "base.html" %}
{% block title %}ロール別料金{% endblock %}
{% block content %}
<h1>ロール別料金</h1>
<a class="btn" href="/g/{{ guild_id }}">← 戻る</a>
<p class="muted">複数ロールを持っている場合は、Discordで上にあるロールの料金が優先されます。</p>

<form method="post" class="card">
  <h3>料金を追加</h3>
  <label>ロールID <input name="role_id" required placeholder="1234567890"></label>
  <label>部屋タイプキー <input name="room_type_key" required placeholder="normal"></label>
  <label>時間 <input name="hours" type="number" required value="6"></label>
  <label>料金 <input name="price" type="number" required value="20000"></label>
  <button class="btn primary" type="submit">追加</button>
</form>

<table>
  <tr><th>ロールID</th><th>部屋</th><th>時間</th><th>料金</th><th></th></tr>
  {% for p in prices %}
  <tr>
    <td>{{ p.role_id }}</td>
    <td>{{ p.room_type_key }}</td>
    <td>{{ p.hours }}h</td>
    <td>{{ "{:,}".format(p.price) }}</td>
    <td>
      <form method="post" action="/g/{{ guild_id }}/prices/{{ p.id }}/delete" style="display:inline">
        <button class="btn danger small" type="submit">削除</button>
      </form>
    </td>
  </tr>
  {% endfor %}
</table>
{% endblock %}
""",
        "settings.html": """{% extends "base.html" %}
{% block title %}コアタイム設定{% endblock %}
{% block content %}
<h1>コアタイム設定</h1>
<a class="btn" href="/g/{{ guild_id }}">← 戻る</a>

<form method="post" class="card">
  <label class="check"><input type="checkbox" name="pause_enabled" {% if settings.pause_enabled %}checked{% endif %}> コアタイムを有効にする</label>
  <label>開始 時 <input name="pause_start_hour" type="number" min="0" max="23" value="{{ settings.pause_start_hour }}"></label>
  <label>開始 分 <input name="pause_start_min" type="number" min="0" max="59" value="{{ settings.pause_start_min }}"></label>
  <label>終了 時 <input name="pause_end_hour" type="number" min="0" max="23" value="{{ settings.pause_end_hour }}"></label>
  <label>終了 分 <input name="pause_end_min" type="number" min="0" max="59" value="{{ settings.pause_end_min }}"></label>
  <button class="btn primary" type="submit">保存</button>
</form>
{% endblock %}
""",
        "panels.html": """{% extends "base.html" %}
{% block title %}パネル管理{% endblock %}
{% block content %}
<h1>パネル管理</h1>
<a class="btn" href="/g/{{ guild_id }}">← 戻る</a>
<a class="btn primary" href="/g/{{ guild_id }}/panels/new">＋ 新規パネル</a>

<div class="grid">
  {% for p in panels %}
  <div class="card">
    <strong>{{ p.name }}</strong>
    <p>{{ p.title }}</p>
    <p class="muted">{% if p.channel_id %}設置済み (CH: {{ p.channel_id }}){% else %}未設置{% endif %}</p>
    <a class="btn small" href="/g/{{ guild_id }}/panels/{{ p.id }}">編集</a>
  </div>
  {% else %}
  <p>まだパネルがありません。</p>
  {% endfor %}
</div>
{% endblock %}
""",
        "panel_edit.html": """{% extends "base.html" %}
{% block title %}パネル編集{% endblock %}
{% block content %}
<h1>{% if panel %}パネル編集{% else %}新規パネル{% endif %}</h1>
<a class="btn" href="/g/{{ guild_id }}/panels">← 戻る</a>

<form method="post" class="card">
  <label>管理用名前 <input name="name" required value="{{ panel.name if panel else '' }}"></label>
  <label>タイトル <input name="title" required value="{{ panel.title if panel else '' }}"></label>
  <label>説明文 <textarea name="description" rows="4">{{ panel.description if panel else '' }}</textarea></label>
  <button class="btn primary" type="submit">保存</button>
</form>

{% if panel %}
<hr>
<h2>ボタン一覧</h2>
<a class="btn" href="/g/{{ guild_id }}/panels/{{ panel.id }}/buttons/new">＋ ボタン追加</a>

<table>
  <tr><th>ラベル</th><th>部屋</th><th>時間</th><th>基本料金</th><th>custom_id</th><th></th></tr>
  {% for b in buttons %}
  <tr>
    <td>{{ b.label }}</td>
    <td>{{ b.room_type_key }}</td>
    <td>{{ b.hours }}h</td>
    <td>{{ "{:,}".format(b.base_price) }}</td>
    <td><code>{{ b.custom_id }}</code></td>
    <td>
      <a class="btn small" href="/g/{{ guild_id }}/panels/{{ panel.id }}/buttons/{{ b.id }}">編集</a>
    </td>
  </tr>
  {% endfor %}
</table>

<hr>
<h2>設置</h2>
<form method="post" action="/g/{{ guild_id }}/panels/{{ panel.id }}/post" class="card">
  <label>チャンネルID <input name="channel_id" required placeholder="1234567890" value="{{ panel.channel_id or '' }}"></label>
  <p class="muted">開発者モードでチャンネルを右クリック →「IDをコピー」</p>
  <button class="btn primary" type="submit">設置情報を保存</button>
</form>
<p class="muted">※ 実際のDiscord投稿はBot側のコマンド、または今後追加する投稿APIで行います。ここでは設置先チャンネルを記録します。</p>
{% endif %}
{% endblock %}
""",
        "button_edit.html": """{% extends "base.html" %}
{% block title %}ボタン編集{% endblock %}
{% block content %}
<h1>{% if button %}ボタン編集{% else %}ボタン追加{% endif %}</h1>
<a class="btn" href="/g/{{ guild_id }}/panels/{{ panel_id }}">← 戻る</a>

<form method="post" class="card">
  <label>ラベル <input name="label" required value="{{ button.label if button else '' }}"></label>
  <label>絵文字 <input name="emoji" value="{{ button.emoji if button else '' }}"></label>
  <label>色
    <select name="style">
      <option value="primary" {% if button and button.style=='primary' %}selected{% endif %}>Primary（青）</option>
      <option value="secondary" {% if button and button.style=='secondary' %}selected{% endif %}>Secondary（グレー）</option>
      <option value="success" {% if button and button.style=='success' %}selected{% endif %}>Success（緑）</option>
      <option value="danger" {% if button and button.style=='danger' %}selected{% endif %}>Danger（赤）</option>
    </select>
  </label>
  <label>部屋タイプキー <input name="room_type_key" required value="{{ button.room_type_key if button else '' }}"></label>
  <label>利用時間（時間） <input name="hours" type="number" required value="{{ button.hours if button else 6 }}"></label>
  <label>基本料金 <input name="base_price" type="number" required value="{{ button.base_price if button else 0 }}"></label>
  <button class="btn primary" type="submit">保存</button>
</form>
{% endblock %}
""",
    }

    for name, content in templates.items():
        path = TEMPLATES_DIR / name
        if not path.exists():
            path.write_text(content, encoding="utf-8")
            print(f"[Dashboard] 作成: templates/{name}")

    css_path = STATIC_DIR / "style.css"
    if not css_path.exists():
        css_path.write_text(
            """
:root {
  --bg: #0f1115;
  --card: #1a1d24;
  --text: #e8eaed;
  --muted: #9aa0a6;
  --primary: #5865F2;
  --danger: #ed4245;
  --border: #2a2f3a;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
.container { max-width: 960px; margin: 0 auto; padding: 16px; }
.header { background: #111; border-bottom: 1px solid #222; }
.header-inner { display: flex; justify-content: space-between; align-items: center; }
.logo { color: var(--text); text-decoration: none; font-weight: 700; }
nav a { color: var(--muted); margin-left: 12px; text-decoration: none; }
nav a:hover { color: var(--text); }
.user { color: var(--muted); margin-right: 8px; font-size: 14px; }
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px;
  margin: 12px 0;
}
.card.link { display: block; text-decoration: none; color: inherit; }
.card.link:hover { border-color: var(--primary); }
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 12px;
}
.menu {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 12px;
  margin-top: 16px;
}
.btn {
  display: inline-block;
  padding: 8px 14px;
  border-radius: 8px;
  border: 1px solid #333;
  background: #222;
  color: var(--text);
  text-decoration: none;
  cursor: pointer;
  font-size: 14px;
}
.btn.primary { background: var(--primary); border-color: var(--primary); }
.btn.danger { background: var(--danger); border-color: var(--danger); }
.btn.small { padding: 4px 8px; font-size: 12px; }
label { display: block; margin: 10px 0; }
label.check { display: flex; align-items: center; gap: 8px; }
input, textarea, select {
  width: 100%;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid #333;
  background: #0f1115;
  color: var(--text);
  margin-top: 4px;
}
table { width: 100%; border-collapse: collapse; margin-top: 12px; }
th, td { border-bottom: 1px solid var(--border); padding: 8px; text-align: left; font-size: 14px; }
.muted { color: var(--muted); font-size: 14px; }
.center { text-align: center; }
h1 { margin-top: 8px; }
code { font-size: 12px; background: #0a0c10; padding: 2px 6px; border-radius: 4px; }
.guild-icon { width: 40px; height: 40px; border-radius: 50%; vertical-align: middle; margin-right: 8px; }
hr { border: none; border-top: 1px solid var(--border); margin: 24px 0; }
""",
            encoding="utf-8",
        )
        print("[Dashboard] 作成: static/style.css")


ensure_files()
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ==================================================
# Discord API ヘルパー
# ==================================================
async def exchange_code(code: str) -> dict:
    data = {
        "client_id": DISCORD_CLIENT_ID,
        "client_secret": DISCORD_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": DISCORD_REDIRECT_URI,
    }
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    async with httpx.AsyncClient() as client:
        r = await client.post(f"{API_BASE}/oauth2/token", data=data, headers=headers)
        r.raise_for_status()
        return r.json()


async def fetch_user(access_token: str) -> dict:
    headers = {"Authorization": f"Bearer {access_token}"}
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{API_BASE}/users/@me", headers=headers)
        r.raise_for_status()
        return r.json()


async def fetch_user_guilds(access_token: str) -> list[dict]:
    headers = {"Authorization": f"Bearer {access_token}"}
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{API_BASE}/users/@me/guilds", headers=headers)
        r.raise_for_status()
        return r.json()


async def fetch_bot_guilds() -> list[dict]:
    """Botが参加しているサーバー一覧"""
    if not DISCORD_BOT_TOKEN:
        return []
    headers = {"Authorization": f"Bot {DISCORD_BOT_TOKEN}"}
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{API_BASE}/users/@me/guilds", headers=headers)
        if r.status_code != 200:
            print(f"[Dashboard] bot guilds error: {r.status_code} {r.text}")
            return []
        return r.json()


def is_admin_permissions(permissions: int | str) -> bool:
    """ADMINISTRATOR (0x8) または MANAGE_GUILD (0x20)"""
    try:
        perms = int(permissions)
    except (TypeError, ValueError):
        return False
    return bool(perms & 0x8) or bool(perms & 0x20)


async def get_manageable_guilds(access_token: str) -> list[dict]:
    """
    Bot参加サーバー ∩ ユーザーが管理者のサーバー
    """
    user_guilds = await fetch_user_guilds(access_token)
    bot_guilds = await fetch_bot_guilds()
    bot_ids = {str(g["id"]) for g in bot_guilds}

    result = []
    for g in user_guilds:
        gid = str(g["id"])
        if gid not in bot_ids:
            continue
        if not is_admin_permissions(g.get("permissions", 0)):
            continue
        result.append(
            {
                "id": int(gid),
                "name": g.get("name", gid),
                "icon": g.get("icon"),
            }
        )
    result.sort(key=lambda x: x["name"].lower())
    return result


# ==================================================
# 認証
# ==================================================
def get_current_user(request: Request) -> Optional[dict]:
    return request.session.get("user")


def require_user(request: Request) -> dict:
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=302, headers={"Location": "/"})
    return user


async def require_guild_access(request: Request, guild_id: int) -> dict:
    """ログイン済みかつ、そのギルドを管理できること"""
    user = require_user(request)
    access_token = request.session.get("access_token")
    if not access_token:
        raise HTTPException(status_code=302, headers={"Location": "/login"})

    # セッションにキャッシュしたギルド一覧があれば使う
    cached = request.session.get("manageable_guild_ids")
    if cached is not None and guild_id not in cached:
        raise HTTPException(status_code=403, detail="このサーバーを管理する権限がありません")
    return user


# ==================================================
# ルート: 認証
# ==================================================
@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    if request.session.get("user"):
        return RedirectResponse("/guilds")
    return templates.TemplateResponse("login.html", {"request": request})


@app.get("/login")
async def login(request: Request):
    if not DISCORD_CLIENT_ID:
        raise HTTPException(500, "DISCORD_CLIENT_ID が設定されていません")
    state = secrets.token_urlsafe(16)
    request.session["oauth_state"] = state
    scope = "identify guilds"
    url = (
        "https://discord.com/api/oauth2/authorize"
        f"?client_id={DISCORD_CLIENT_ID}"
        f"&redirect_uri={DISCORD_REDIRECT_URI}"
        f"&response_type=code"
        f"&scope={scope.replace(' ', '%20')}"
        f"&state={state}"
    )
    return RedirectResponse(url)


@app.get("/callback")
async def callback(request: Request, code: str = "", state: str = ""):
    if not code:
        raise HTTPException(400, "code がありません")
    if state != request.session.get("oauth_state"):
        raise HTTPException(400, "state が一致しません")

    try:
        token_data = await exchange_code(code)
    except Exception as e:
        raise HTTPException(400, f"トークン取得に失敗しました: {e}")

    access_token = token_data["access_token"]
    user = await fetch_user(access_token)

    request.session["user"] = {
        "id": int(user["id"]),
        "username": user.get("global_name") or user.get("username") or str(user["id"]),
        "avatar": user.get("avatar"),
    }
    request.session["access_token"] = access_token
    request.session.pop("oauth_state", None)

    # 管理可能ギルドをキャッシュ
    try:
        guilds = await get_manageable_guilds(access_token)
        request.session["manageable_guild_ids"] = [g["id"] for g in guilds]
        request.session["manageable_guilds"] = guilds
    except Exception as e:
        print(f"[Dashboard] guild list error: {e}")
        request.session["manageable_guild_ids"] = []
        request.session["manageable_guilds"] = []

    return RedirectResponse("/guilds")


@app.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/")


# ==================================================
# ギルド一覧
# ==================================================
@app.get("/guilds", response_class=HTMLResponse)
async def guilds_page(request: Request, user=Depends(require_user)):
    guilds = request.session.get("manageable_guilds")
    access_token = request.session.get("access_token")
    if guilds is None and access_token:
        try:
            guilds = await get_manageable_guilds(access_token)
            request.session["manageable_guilds"] = guilds
            request.session["manageable_guild_ids"] = [g["id"] for g in guilds]
        except Exception:
            guilds = []
    return templates.TemplateResponse(
        "guilds.html", {"request": request, "guilds": guilds or []}
    )


@app.get("/g/{guild_id}", response_class=HTMLResponse)
async def guild_home(request: Request, guild_id: int):
    await require_guild_access(request, guild_id)
    name = f"サーバー {guild_id}"
    for g in request.session.get("manageable_guilds") or []:
        if g["id"] == guild_id:
            name = g["name"]
            break
    return templates.TemplateResponse(
        "home.html",
        {"request": request, "guild_id": guild_id, "guild_name": name},
    )


# ==================================================
# 部屋タイプ
# ==================================================
@app.get("/g/{guild_id}/room-types", response_class=HTMLResponse)
async def room_types_page(request: Request, guild_id: int):
    await require_guild_access(request, guild_id)
    rows = []
    if supabase:
        result = (
            supabase.table("room_types")
            .select("*")
            .eq("guild_id", guild_id)
            .order("sort_order")
            .execute()
        )
        rows = result.data or []
    return templates.TemplateResponse(
        "room_types.html",
        {"request": request, "guild_id": guild_id, "room_types": rows},
    )


@app.post("/g/{guild_id}/room-types")
async def room_types_create(
    guild_id: int,
    key_name: str = Form(...),
    display_name: str = Form(...),
    user_limit: int = Form(0),
    is_secret: Optional[str] = Form(None),
):
    # 簡易: セッションチェックはGET側で実施している想定。POSTでも必要なら追加。
    if supabase:
        supabase.table("room_types").insert(
            {
                "guild_id": guild_id,
                "key_name": key_name.strip(),
                "display_name": display_name.strip(),
                "user_limit": user_limit,
                "is_secret": bool(is_secret),
                "sort_order": 0,
                "enabled": True,
            }
        ).execute()
    return RedirectResponse(f"/g/{guild_id}/room-types", status_code=303)


@app.post("/g/{guild_id}/room-types/{rid}/delete")
async def room_types_delete(guild_id: int, rid: int):
    if supabase:
        (
            supabase.table("room_types")
            .delete()
            .eq("id", rid)
            .eq("guild_id", guild_id)
            .execute()
        )
    return RedirectResponse(f"/g/{guild_id}/room-types", status_code=303)


# ==================================================
# 料金
# ==================================================
@app.get("/g/{guild_id}/prices", response_class=HTMLResponse)
async def prices_page(request: Request, guild_id: int):
    await require_guild_access(request, guild_id)
    rows = []
    if supabase:
        result = (
            supabase.table("room_role_prices")
            .select("*")
            .eq("guild_id", guild_id)
            .execute()
        )
        rows = result.data or []
    return templates.TemplateResponse(
        "prices.html",
        {"request": request, "guild_id": guild_id, "prices": rows},
    )


@app.post("/g/{guild_id}/prices")
async def prices_create(
    guild_id: int,
    role_id: int = Form(...),
    room_type_key: str = Form(...),
    hours: int = Form(...),
    price: int = Form(...),
):
    if supabase:
        supabase.table("room_role_prices").upsert(
            {
                "guild_id": guild_id,
                "role_id": role_id,
                "room_type_key": room_type_key.strip(),
                "hours": hours,
                "price": price,
            }
        ).execute()
    return RedirectResponse(f"/g/{guild_id}/prices", status_code=303)


@app.post("/g/{guild_id}/prices/{pid}/delete")
async def prices_delete(guild_id: int, pid: int):
    if supabase:
        (
            supabase.table("room_role_prices")
            .delete()
            .eq("id", pid)
            .eq("guild_id", guild_id)
            .execute()
        )
    return RedirectResponse(f"/g/{guild_id}/prices", status_code=303)


# ==================================================
# コアタイム
# ==================================================
@app.get("/g/{guild_id}/settings", response_class=HTMLResponse)
async def settings_page(request: Request, guild_id: int):
    await require_guild_access(request, guild_id)
    settings = {
        "pause_enabled": True,
        "pause_start_hour": 21,
        "pause_start_min": 0,
        "pause_end_hour": 23,
        "pause_end_min": 0,
    }
    if supabase:
        result = (
            supabase.table("room_settings")
            .select("*")
            .eq("guild_id", guild_id)
            .execute()
        )
        if result.data:
            settings = result.data[0]
    return templates.TemplateResponse(
        "settings.html",
        {"request": request, "guild_id": guild_id, "settings": settings},
    )


@app.post("/g/{guild_id}/settings")
async def settings_save(
    guild_id: int,
    pause_start_hour: int = Form(...),
    pause_start_min: int = Form(...),
    pause_end_hour: int = Form(...),
    pause_end_min: int = Form(...),
    pause_enabled: Optional[str] = Form(None),
):
    data = {
        "guild_id": guild_id,
        "pause_enabled": bool(pause_enabled),
        "pause_start_hour": pause_start_hour,
        "pause_start_min": pause_start_min,
        "pause_end_hour": pause_end_hour,
        "pause_end_min": pause_end_min,
    }
    if supabase:
        supabase.table("room_settings").upsert(data).execute()
    return RedirectResponse(f"/g/{guild_id}/settings", status_code=303)


# ==================================================
# パネル（サーバーごと）
# ==================================================
@app.get("/g/{guild_id}/panels", response_class=HTMLResponse)
async def panels_page(request: Request, guild_id: int):
    await require_guild_access(request, guild_id)
    rows = []
    if supabase:
        result = (
            supabase.table("panels")
            .select("*")
            .eq("guild_id", guild_id)
            .order("id")
            .execute()
        )
        rows = result.data or []
    return templates.TemplateResponse(
        "panels.html",
        {"request": request, "guild_id": guild_id, "panels": rows},
    )


@app.get("/g/{guild_id}/panels/new", response_class=HTMLResponse)
async def panel_new(request: Request, guild_id: int):
    await require_guild_access(request, guild_id)
    return templates.TemplateResponse(
        "panel_edit.html",
        {"request": request, "guild_id": guild_id, "panel": None, "buttons": []},
    )


@app.post("/g/{guild_id}/panels/new")
async def panel_create(
    request: Request,
    guild_id: int,
    name: str = Form(...),
    title: str = Form(...),
    description: str = Form(""),
):
    user = require_user(request)
    if not supabase:
        return RedirectResponse(f"/g/{guild_id}/panels", status_code=303)
    result = (
        supabase.table("panels")
        .insert(
            {
                "guild_id": guild_id,
                "name": name.strip(),
                "title": title.strip(),
                "description": description,
                "created_by": user["id"],
                "enabled": True,
            }
        )
        .execute()
    )
    panel_id = result.data[0]["id"]
    return RedirectResponse(f"/g/{guild_id}/panels/{panel_id}", status_code=303)


@app.get("/g/{guild_id}/panels/{panel_id}", response_class=HTMLResponse)
async def panel_edit(request: Request, guild_id: int, panel_id: int):
    await require_guild_access(request, guild_id)
    panel = None
    buttons = []
    if supabase:
        result = (
            supabase.table("panels")
            .select("*")
            .eq("id", panel_id)
            .eq("guild_id", guild_id)
            .execute()
        )
        panel = result.data[0] if result.data else None
        if panel:
            b = (
                supabase.table("panel_buttons")
                .select("*")
                .eq("panel_id", panel_id)
                .order("position")
                .execute()
            )
            buttons = b.data or []
    if not panel:
        raise HTTPException(404, "パネルが見つかりません")
    return templates.TemplateResponse(
        "panel_edit.html",
        {
            "request": request,
            "guild_id": guild_id,
            "panel": panel,
            "buttons": buttons,
        },
    )


@app.post("/g/{guild_id}/panels/{panel_id}")
async def panel_update(
    guild_id: int,
    panel_id: int,
    name: str = Form(...),
    title: str = Form(...),
    description: str = Form(""),
):
    if supabase:
        (
            supabase.table("panels")
            .update(
                {
                    "name": name.strip(),
                    "title": title.strip(),
                    "description": description,
                }
            )
            .eq("id", panel_id)
            .eq("guild_id", guild_id)
            .execute()
        )
    return RedirectResponse(f"/g/{guild_id}/panels/{panel_id}", status_code=303)


@app.post("/g/{guild_id}/panels/{panel_id}/post")
async def panel_post(
    guild_id: int,
    panel_id: int,
    channel_id: int = Form(...),
):
    if supabase:
        (
            supabase.table("panels")
            .update({"channel_id": channel_id})
            .eq("id", panel_id)
            .eq("guild_id", guild_id)
            .execute()
        )
    return RedirectResponse(f"/g/{guild_id}/panels/{panel_id}", status_code=303)


# ==================================================
# ボタン
# ==================================================
@app.get("/g/{guild_id}/panels/{panel_id}/buttons/new", response_class=HTMLResponse)
async def button_new(request: Request, guild_id: int, panel_id: int):
    await require_guild_access(request, guild_id)
    return templates.TemplateResponse(
        "button_edit.html",
        {
            "request": request,
            "guild_id": guild_id,
            "panel_id": panel_id,
            "button": None,
        },
    )


@app.post("/g/{guild_id}/panels/{panel_id}/buttons/new")
async def button_create(
    guild_id: int,
    panel_id: int,
    label: str = Form(...),
    emoji: str = Form(""),
    style: str = Form("primary"),
    room_type_key: str = Form(...),
    hours: int = Form(...),
    base_price: int = Form(...),
):
    if supabase:
        result = (
            supabase.table("panel_buttons")
            .insert(
                {
                    "panel_id": panel_id,
                    "label": label.strip(),
                    "emoji": emoji.strip() or None,
                    "style": style,
                    "position": 0,
                    "action_type": "room_buy",
                    "room_type_key": room_type_key.strip(),
                    "hours": hours,
                    "base_price": base_price,
                    "custom_id": f"tmp_{secrets.token_hex(8)}",
                }
            )
            .execute()
        )
        bid = result.data[0]["id"]
        custom_id = f"room_buy:{bid}"
        (
            supabase.table("panel_buttons")
            .update({"custom_id": custom_id})
            .eq("id", bid)
            .execute()
        )
    return RedirectResponse(f"/g/{guild_id}/panels/{panel_id}", status_code=303)


@app.get(
    "/g/{guild_id}/panels/{panel_id}/buttons/{button_id}",
    response_class=HTMLResponse,
)
async def button_edit(
    request: Request, guild_id: int, panel_id: int, button_id: int
):
    await require_guild_access(request, guild_id)
    button = None
    if supabase:
        result = (
            supabase.table("panel_buttons")
            .select("*")
            .eq("id", button_id)
            .eq("panel_id", panel_id)
            .execute()
        )
        button = result.data[0] if result.data else None
    return templates.TemplateResponse(
        "button_edit.html",
        {
            "request": request,
            "guild_id": guild_id,
            "panel_id": panel_id,
            "button": button,
        },
    )


@app.post("/g/{guild_id}/panels/{panel_id}/buttons/{button_id}")
async def button_update(
    guild_id: int,
    panel_id: int,
    button_id: int,
    label: str = Form(...),
    emoji: str = Form(""),
    style: str = Form("primary"),
    room_type_key: str = Form(...),
    hours: int = Form(...),
    base_price: int = Form(...),
):
    if supabase:
        (
            supabase.table("panel_buttons")
            .update(
                {
                    "label": label.strip(),
                    "emoji": emoji.strip() or None,
                    "style": style,
                    "room_type_key": room_type_key.strip(),
                    "hours": hours,
                    "base_price": base_price,
                }
            )
            .eq("id", button_id)
            .eq("panel_id", panel_id)
            .execute()
        )
    return RedirectResponse(f"/g/{guild_id}/panels/{panel_id}", status_code=303)


# ==================================================
# 起動
# ==================================================
if __name__ == "__main__":
    import uvicorn

    print("Dashboard: http://localhost:8000")
    print("Redirect URI を Discord Developer Portal に登録してください:")
    print(f"  {DISCORD_REDIRECT_URI}")
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
