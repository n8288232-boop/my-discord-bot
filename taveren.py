# -*- coding: utf-8 -*-
"""
tavern.py - Yanikasubot + Room System (integrated)
discord.py 2.7+ / Components V2 / Supabase

Features:
- Free secret VC, VC creators, owner transfer, lock/rename/invite/limit/kick/block
- /vc_status, /set_clean_vc, /vc_creator, /secret_vc
- Room System: panel buy (room_buy:), role hierarchy pricing, core time, timer
- /room_panel_post
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT_DIR = os.path.dirname(BASE_DIR)
IS_YANIKASU = os.path.basename(BASE_DIR) == "Yanikasubot"
_candidates = ([os.path.join(PARENT_DIR, "money.db"), os.path.join(BASE_DIR, "money.db")]
               if IS_YANIKASU else [os.path.join(BASE_DIR, "money.db"), os.path.join(PARENT_DIR, "money.db")])
MONEY_DB = os.environ.get("MONEY_DB_PATH") or next((p for p in _candidates if os.path.isfile(p)), _candidates[0])
TAVERN_DB = os.path.join(PARENT_DIR if IS_YANIKASU else BASE_DIR, "tavern.db")

USER_LIMIT = 5
BITRATE = 64000
LOG = logging.getLogger("tavern")
VERSION = "2026-12-28-room-integrated-v1"

try:
    from __main__ import (
        supabase, USE_SUPABASE, get_wallet, sb_update_wallet, sb_add_balance, currency_name, bot as main_bot,
    )
except ImportError:
    supabase = None
    USE_SUPABASE = False
    main_bot = None
    def get_wallet(guild_id, user_id):
        return (0, 0, 0)
    def sb_update_wallet(guild_id, user_id, balance=None, bank_balance=None, gems=None):
        return False
    def sb_add_balance(guild_id, user_id, amount):
        return False
    def currency_name(guild_id):
        return "LA"

def db_connect():
    db = sqlite3.connect(TAVERN_DB, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=20000")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    return db


@contextmanager
def tavern_db():
    db = db_connect()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def setup_db():
    os.makedirs(os.path.dirname(TAVERN_DB) or ".", exist_ok=True)
    with tavern_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS VC_CREATOR_CONFIGS (
            CREATOR_CHANNEL_ID INTEGER PRIMARY KEY, GUILD_ID INTEGER NOT NULL,
            CATEGORY_ID INTEGER NOT NULL DEFAULT 0, ENABLED INTEGER NOT NULL DEFAULT 1,
            DEFAULT_NAME TEXT NOT NULL DEFAULT 'お部屋', DEFAULT_LIMIT INTEGER NOT NULL DEFAULT 5
        );
        CREATE INDEX IF NOT EXISTS IDX_VC_CREATOR_GUILD ON VC_CREATOR_CONFIGS(GUILD_ID);
        CREATE TABLE IF NOT EXISTS VC_CREATOR_ROOMS (
            CHANNEL_ID INTEGER PRIMARY KEY, GUILD_ID INTEGER NOT NULL,
            CREATOR_CHANNEL_ID INTEGER NOT NULL, ROOM_NUMBER INTEGER NOT NULL,
            OWNER_ID INTEGER NOT NULL DEFAULT 0, CREATED_AT INTEGER NOT NULL,
            UNIQUE(CREATOR_CHANNEL_ID, ROOM_NUMBER)
        );
        CREATE TABLE IF NOT EXISTS USER_PREFS (
            GUILD_ID INTEGER NOT NULL, USER_ID INTEGER NOT NULL, CREATOR_CHANNEL_ID INTEGER NOT NULL,
            LAST_LIMIT INTEGER NOT NULL DEFAULT 0, LAST_NAME TEXT NOT NULL DEFAULT '',
            LAST_LOCKED INTEGER NOT NULL DEFAULT 0, UPDATED_AT INTEGER NOT NULL DEFAULT 0,
            SAVED_SETTINGS TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (GUILD_ID, USER_ID, CREATOR_CHANNEL_ID)
        );
        CREATE TABLE IF NOT EXISTS SECRET_ROOMS (
            CHANNEL_ID INTEGER PRIMARY KEY, GUILD_ID INTEGER NOT NULL, OWNER_ID INTEGER NOT NULL,
            PARTNER_ID INTEGER NOT NULL DEFAULT 0, CREATED_AT INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS VC_BLOCKS (
            GUILD_ID INTEGER NOT NULL, OWNER_ID INTEGER NOT NULL, BLOCKED_USER_ID INTEGER NOT NULL,
            PRIMARY KEY (GUILD_ID, OWNER_ID, BLOCKED_USER_ID)
        );
        CREATE TABLE IF NOT EXISTS CLEAN_VCS (CHANNEL_ID INTEGER PRIMARY KEY, GUILD_ID INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS SILENT_VCS (CHANNEL_ID INTEGER PRIMARY KEY, GUILD_ID INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS VC_MEMBER_TIME (
            CHANNEL_ID INTEGER NOT NULL, USER_ID INTEGER NOT NULL,
            TOTAL_SECONDS INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (CHANNEL_ID, USER_ID)
        );
        CREATE TABLE IF NOT EXISTS VC_MEMBER_SESSIONS (
            CHANNEL_ID INTEGER NOT NULL, USER_ID INTEGER NOT NULL, JOINED_AT INTEGER NOT NULL,
            PRIMARY KEY (CHANNEL_ID, USER_ID)
        );
        CREATE INDEX IF NOT EXISTS IDX_VC_MEMBER_TIME ON VC_MEMBER_TIME(CHANNEL_ID, TOTAL_SECONDS DESC);
                """)


def is_admin(interaction: discord.Interaction) -> bool:
    if not interaction.guild:
        return False
    if interaction.user.id == interaction.guild.owner_id:
        return True
    member = interaction.user if isinstance(interaction.user, discord.Member) else interaction.guild.get_member(interaction.user.id)
    return bool(member and (member.guild_permissions.administrator or member.guild_permissions.manage_guild
                            or member.guild_permissions.manage_channels))


def get_room_kind(channel_id: int) -> Optional[str]:
    with tavern_db() as db:
        if db.execute("SELECT 1 FROM VC_CREATOR_ROOMS WHERE CHANNEL_ID=?", (channel_id,)).fetchone():
            return "creator"
        if db.execute("SELECT 1 FROM SECRET_ROOMS WHERE CHANNEL_ID=?", (channel_id,)).fetchone():
            return "secret"
    return None


def get_creator_channel_for_room(channel_id: int) -> Optional[int]:
    with tavern_db() as db:
        row = db.execute("SELECT CREATOR_CHANNEL_ID FROM VC_CREATOR_ROOMS WHERE CHANNEL_ID=?", (channel_id,)).fetchone()
    return int(row[0]) if row else None


def get_owner_id(channel_id: int) -> Optional[int]:
    with tavern_db() as db:
        row = db.execute("SELECT OWNER_ID FROM VC_CREATOR_ROOMS WHERE CHANNEL_ID=?", (channel_id,)).fetchone()
        if row:
            return int(row[0])
        row = db.execute("SELECT OWNER_ID FROM SECRET_ROOMS WHERE CHANNEL_ID=?", (channel_id,)).fetchone()
    return int(row[0]) if row else None


def get_panel_owner_id(channel_id: int) -> Optional[int]:
    return get_owner_id(channel_id)


def get_prefs(guild_id: int, user_id: int, creator_id: int) -> dict:
    with tavern_db() as db:
        row = db.execute("SELECT * FROM USER_PREFS WHERE GUILD_ID=? AND USER_ID=? AND CREATOR_CHANNEL_ID=?",
                         (guild_id, user_id, creator_id)).fetchone()
    return dict(row) if row else {}


def save_prefs(guild_id: int, user_id: int, creator_id: int, **values):
    old = get_prefs(guild_id, user_id, creator_id)
    data = {
        "limit": max(0, min(99, int(values.get("limit", old.get("LAST_LIMIT", 0) or 0)))),
        "name": str(values.get("name", old.get("LAST_NAME", "") or ""))[:90],
        "locked": int(values.get("locked", old.get("LAST_LOCKED", 0) or 0)),
        "saved": str(values.get("saved", old.get("SAVED_SETTINGS", "") or "")),
    }
    with tavern_db() as db:
        db.execute("""INSERT INTO USER_PREFS
        (GUILD_ID,USER_ID,CREATOR_CHANNEL_ID,LAST_LIMIT,LAST_NAME,LAST_LOCKED,UPDATED_AT,SAVED_SETTINGS)
        VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(GUILD_ID,USER_ID,CREATOR_CHANNEL_ID) DO UPDATE SET
        LAST_LIMIT=excluded.LAST_LIMIT,LAST_NAME=excluded.LAST_NAME,LAST_LOCKED=excluded.LAST_LOCKED,
        UPDATED_AT=excluded.UPDATED_AT,SAVED_SETTINGS=excluded.SAVED_SETTINGS""",
        (guild_id, user_id, creator_id, data["limit"], data["name"], data["locked"], int(time.time()), data["saved"]))


def is_blocked(guild_id: int, owner_id: int, target_id: int) -> bool:
    with tavern_db() as db:
        return db.execute("SELECT 1 FROM VC_BLOCKS WHERE GUILD_ID=? AND OWNER_ID=? AND BLOCKED_USER_ID=?",
                          (guild_id, owner_id, target_id)).fetchone() is not None


def change_block(guild_id: int, owner_id: int, target_id: int, blocked: bool):
    with tavern_db() as db:
        if blocked:
            db.execute("INSERT OR IGNORE INTO VC_BLOCKS VALUES (?,?,?)", (guild_id, owner_id, target_id))
        else:
            db.execute("DELETE FROM VC_BLOCKS WHERE GUILD_ID=? AND OWNER_ID=? AND BLOCKED_USER_ID=?",
                       (guild_id, owner_id, target_id))


def record_join(channel_id: int, user_id: int, now: Optional[int] = None):
    now = int(now or time.time())
    with tavern_db() as db:
        db.execute("INSERT OR IGNORE INTO VC_MEMBER_SESSIONS(CHANNEL_ID,USER_ID,JOINED_AT) VALUES(?,?,?)",
                   (channel_id, user_id, now))


def record_leave(channel_id: int, user_id: int, now: Optional[int] = None):
    now = int(now or time.time())
    with tavern_db() as db:
        row = db.execute("SELECT JOINED_AT FROM VC_MEMBER_SESSIONS WHERE CHANNEL_ID=? AND USER_ID=?",
                         (channel_id, user_id)).fetchone()
        if row:
            seconds = max(0, now - int(row["JOINED_AT"]))
            db.execute("""INSERT INTO VC_MEMBER_TIME(CHANNEL_ID,USER_ID,TOTAL_SECONDS) VALUES(?,?,?)
                          ON CONFLICT(CHANNEL_ID,USER_ID) DO UPDATE SET
                          TOTAL_SECONDS=TOTAL_SECONDS+excluded.TOTAL_SECONDS""",
                       (channel_id, user_id, seconds))
            db.execute("DELETE FROM VC_MEMBER_SESSIONS WHERE CHANNEL_ID=? AND USER_ID=?", (channel_id, user_id))


def member_seconds(channel_id: int, user_id: int, now: Optional[int] = None) -> int:
    now = int(now or time.time())
    with tavern_db() as db:
        row = db.execute("SELECT TOTAL_SECONDS FROM VC_MEMBER_TIME WHERE CHANNEL_ID=? AND USER_ID=?",
                         (channel_id, user_id)).fetchone()
        session = db.execute("SELECT JOINED_AT FROM VC_MEMBER_SESSIONS WHERE CHANNEL_ID=? AND USER_ID=?",
                             (channel_id, user_id)).fetchone()
    total = int(row["TOTAL_SECONDS"]) if row else 0
    if session:
        total += max(0, now - int(session["JOINED_AT"]))
    return total


def clear_room_time(channel_id: int):
    with tavern_db() as db:
        db.execute("DELETE FROM VC_MEMBER_TIME WHERE CHANNEL_ID=?", (channel_id,))
        db.execute("DELETE FROM VC_MEMBER_SESSIONS WHERE CHANNEL_ID=?", (channel_id,))




# ==================================================
# Room System (Supabase)
# ==================================================
def sb_get_room_type(guild_id: int, key_name: str):
    if not supabase:
        return None
    try:
        result = supabase.table("room_types").select("*").eq("guild_id", guild_id).eq("key_name", key_name).eq("enabled", True).execute()
        return result.data[0] if result.data else None
    except Exception as e:
        print(f"[Room] get_room_type error: {e}", flush=True)
        return None

def sb_get_button(custom_id: str):
    if not supabase:
        return None
    try:
        result = supabase.table("panel_buttons").select("*").eq("custom_id", custom_id).execute()
        return result.data[0] if result.data else None
    except Exception as e:
        print(f"[Room] get_button error: {e}", flush=True)
        return None

def sb_get_role_prices(guild_id: int, room_type_key: str, hours: int):
    if not supabase:
        return []
    try:
        result = supabase.table("room_role_prices").select("*").eq("guild_id", guild_id).eq("room_type_key", room_type_key).eq("hours", hours).execute()
        return result.data or []
    except Exception as e:
        print(f"[Room] get_role_prices error: {e}", flush=True)
        return []

def sb_get_room_settings(guild_id: int):
    if not supabase:
        return None
    try:
        result = supabase.table("room_settings").select("*").eq("guild_id", guild_id).execute()
        return result.data[0] if result.data else None
    except Exception as e:
        print(f"[Room] get_settings error: {e}", flush=True)
        return None

def sb_create_active_room(data: dict) -> bool:
    if not supabase:
        return False
    try:
        supabase.table("room_active").insert(data).execute()
        return True
    except Exception as e:
        print(f"[Room] create_active_room error: {e}", flush=True)
        return False

def sb_update_active_room(channel_id: int, **fields) -> bool:
    if not supabase:
        return False
    try:
        supabase.table("room_active").update(fields).eq("channel_id", channel_id).execute()
        return True
    except Exception as e:
        print(f"[Room] update_active_room error: {e}", flush=True)
        return False

def sb_delete_active_room(channel_id: int) -> bool:
    if not supabase:
        return False
    try:
        supabase.table("room_active").delete().eq("channel_id", channel_id).execute()
        return True
    except Exception as e:
        print(f"[Room] delete_active_room error: {e}", flush=True)
        return False

def sb_get_all_active_rooms(guild_id=None):
    if not supabase:
        return []
    try:
        query = supabase.table("room_active").select("*")
        if guild_id:
            query = query.eq("guild_id", guild_id)
        return query.execute().data or []
    except Exception as e:
        print(f"[Room] get_all_active_rooms error: {e}", flush=True)
        return []

def calculate_room_price(guild, member, room_type_key: str, hours: int, base_price: int) -> int:
    role_prices = sb_get_role_prices(guild.id, room_type_key, hours)
    if not role_prices:
        return base_price
    price_map = {row["role_id"]: row["price"] for row in role_prices}
    candidates = [(role.position, price_map[role.id]) for role in member.roles if role.id in price_map]
    if not candidates:
        return base_price
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]

def is_room_paused(guild_id: int) -> bool:
    settings = sb_get_room_settings(guild_id)
    if not settings or not settings.get("pause_enabled", True):
        return False
    now = datetime.datetime.now().time()
    start = datetime.time(settings["pause_start_hour"], settings["pause_start_min"])
    end = datetime.time(settings["pause_end_hour"], settings["pause_end_min"])
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end

async def create_room_voice_channel(guild, owner, room_type: dict, hours: int):
    name = f"{room_type['display_name']}｜{owner.display_name}"
    is_secret = bool(room_type.get("is_secret"))
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=not is_secret, connect=not is_secret),
        owner: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, manage_channels=True, move_members=True, mute_members=True, send_messages=True),
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, manage_channels=True, move_members=True, manage_messages=True)
    user_limit = int(room_type.get("user_limit") or 0)
    return await guild.create_voice_channel(
        name=name[:100], user_limit=user_limit if user_limit > 0 else 0,
        bitrate=min(BITRATE, guild.bitrate_limit), overwrites=overwrites, reason=f"部屋購入: {owner}",
    )

async def cleanup_room(channel_id: int, reason: str = ""):
    sb_delete_active_room(channel_id)
    print(f"[Room] cleanup channel_id={channel_id} reason={reason}", flush=True)

async def handle_room_buy(interaction: discord.Interaction, custom_id: str):
    await interaction.response.defer(ephemeral=True)
    button = sb_get_button(custom_id)
    if not button:
        return await interaction.followup.send("ボタン情報が見つかりません。", ephemeral=True)
    guild = interaction.guild
    if not guild:
        return await interaction.followup.send("サーバー内で実行してください。", ephemeral=True)
    member = interaction.user if isinstance(interaction.user, discord.Member) else guild.get_member(interaction.user.id)
    if not member:
        return await interaction.followup.send("メンバー情報を取得できませんでした。", ephemeral=True)
    room_type_key = button["room_type_key"]
    hours = int(button["hours"])
    base_price = int(button["base_price"])
    room_type = sb_get_room_type(guild.id, room_type_key)
    if not room_type:
        return await interaction.followup.send("部屋タイプが無効です。", ephemeral=True)
    if is_room_paused(guild.id):
        return await interaction.followup.send("現在コアタイム中のため購入できません。", ephemeral=True)
    price = calculate_room_price(guild, member, room_type_key, hours, base_price)
    cur = currency_name(guild.id)
    wallet = get_wallet(guild.id, member.id)
    if not wallet or wallet[0] < price:
        return await interaction.followup.send(f"所持金が足りません。（必要: {price:,} {cur}）", ephemeral=True)
    if USE_SUPABASE:
        sb_update_wallet(guild.id, member.id, balance=wallet[0] - price)
    try:
        channel = await create_room_voice_channel(guild, member, room_type, hours)
    except Exception as e:
        if USE_SUPABASE:
            sb_add_balance(guild.id, member.id, price)
        print(f"[Room] VC作成失敗: {e}", flush=True)
        return await interaction.followup.send("部屋の作成に失敗しました。返金しました。", ephemeral=True)
    now = int(time.time())
    sb_create_active_room({
        "channel_id": channel.id, "guild_id": guild.id, "owner_id": member.id,
        "room_type_key": room_type_key, "hours": hours, "price_paid": price,
        "expires_at": now + hours * 3600, "remaining_minutes": hours * 60,
        "notified_pause": False, "created_at": now,
    })
    try:
        await member.move_to(channel)
    except Exception:
        pass
    await interaction.followup.send(
        f"**{room_type['display_name']}** を購入しました！\n料金: **{price:,} {cur}**\n利用時間: **{hours}時間**\n部屋: {channel.mention}",
        ephemeral=True,
    )

@tasks.loop(minutes=1)
async def room_timer_loop():
    active_rooms = sb_get_all_active_rooms()
    if not active_rooms:
        return
    bot = main_bot
    if bot is None:
        return
    for room in active_rooms:
        guild = bot.get_guild(room["guild_id"])
        if not guild:
            continue
        channel = guild.get_channel(room["channel_id"])
        if channel is None:
            await cleanup_room(room["channel_id"], "channel not found")
            continue
        paused = is_room_paused(guild.id)
        if paused:
            for m in list(channel.members):
                try:
                    await m.move_to(None, reason="コアタイムのため")
                except Exception:
                    pass
            if not room.get("notified_pause"):
                sb_update_active_room(room["channel_id"], notified_pause=True)
                try:
                    await channel.send(f"⏸️ **コアタイム**のため通話を切断し、タイマーを一時停止しました。\n残り約{room['remaining_minutes']}分は終了後に再開されます。")
                except Exception:
                    pass
        else:
            if room.get("notified_pause"):
                sb_update_active_room(room["channel_id"], notified_pause=False)
                try:
                    await channel.send(f"▶️ コアタイム終了。残り約{room['remaining_minutes']}分のカウントを再開します。")
                except Exception:
                    pass
            new_remaining = int(room["remaining_minutes"]) - 1
            sb_update_active_room(room["channel_id"], remaining_minutes=new_remaining)
            if new_remaining == 5:
                try:
                    await channel.send("⚠️ **残り利用時間が5分**になりました。")
                except Exception:
                    pass
            if new_remaining <= 0:
                try:
                    await channel.delete(reason="部屋の利用時間満了")
                except Exception:
                    pass
                await cleanup_room(room["channel_id"], "time expired")

@room_timer_loop.before_loop
async def before_room_timer():
    if main_bot:
        await main_bot.wait_until_ready()

class RoomPanelView(discord.ui.View):
    def __init__(self, buttons, timeout=None):
        super().__init__(timeout=timeout)
        style_map = {"primary": discord.ButtonStyle.primary, "secondary": discord.ButtonStyle.secondary,
                     "success": discord.ButtonStyle.success, "danger": discord.ButtonStyle.danger}
        for b in buttons:
            self.add_item(discord.ui.Button(
                label=str(b["label"])[:80],
                style=style_map.get(b.get("style", "primary"), discord.ButtonStyle.primary),
                custom_id=b["custom_id"], emoji=b.get("emoji") or None,
            ))

async def post_room_panel(channel, title, description, buttons):
    embed = discord.Embed(title=title[:256], description=(description or "")[:4096], color=discord.Color.blurple())
    return await channel.send(embed=embed, view=RoomPanelView(buttons))


async def respond(interaction: discord.Interaction, text: str, *, ephemeral=True):
    if interaction.response.is_done():
        return await interaction.followup.send(text, ephemeral=ephemeral)
    return await interaction.response.send_message(text, ephemeral=ephemeral)


async def respond_view(interaction: discord.Interaction, view: discord.ui.LayoutView, *, ephemeral=True):
    if interaction.response.is_done():
        return await interaction.followup.send(view=view, ephemeral=ephemeral)
    return await interaction.response.send_message(view=view, ephemeral=ephemeral)


class CallbackButton(discord.ui.Button):
    """discord.py 2.7 compatible button that delegates to an async callback."""
    def __init__(self, *args, callback, **kwargs):
        super().__init__(*args, **kwargs)
        self._callback_func = callback

    async def callback(self, interaction: discord.Interaction):
        await self._callback_func(interaction)


class OwnerView(discord.ui.LayoutView):
    def __init__(self, channel_id: int, owner_id: int, kind="creator", timeout=None):
        super().__init__(timeout=timeout)
        self.channel_id, self.owner_id, self.kind = channel_id, owner_id, kind
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay("## VC管理パネル\n下のボタンから部屋を管理できます。"),
            discord.ui.Separator(visible=True),
            discord.ui.ActionRow(
                CallbackButton(label="ロック", emoji="🔒", style=discord.ButtonStyle.primary,
                                  custom_id=f"tavern:{channel_id}:lock", callback=self.lock),
                CallbackButton(label="名前変更", emoji="📝", style=discord.ButtonStyle.secondary,
                                  custom_id=f"tavern:{channel_id}:rename", callback=self.rename),
            ),
            discord.ui.ActionRow(
                CallbackButton(label="招待", emoji="✉️", style=discord.ButtonStyle.success,
                                  custom_id=f"tavern:{channel_id}:invite", callback=self.invite),
                CallbackButton(label="人数制限", emoji="👥", style=discord.ButtonStyle.secondary,
                                  custom_id=f"tavern:{channel_id}:limit", callback=self.limit),
                CallbackButton(label="キック", emoji="🚪", style=discord.ButtonStyle.secondary,
                                  custom_id=f"tavern:{channel_id}:kick", callback=self.kick),
            ),
            *([discord.ui.ActionRow(
                CallbackButton(label="ブロック", emoji="⛔", style=discord.ButtonStyle.danger,
                                  custom_id=f"tavern:{channel_id}:block", callback=self.block),
                CallbackButton(label="解除", emoji="♻️", style=discord.ButtonStyle.secondary,
                                  custom_id=f"tavern:{channel_id}:unblock", callback=self.unblock),
                CallbackButton(label="設定を記憶", emoji="💾", style=discord.ButtonStyle.success,
                                  custom_id=f"tavern:{channel_id}:remember", callback=self.remember),
            )] if kind == "creator" else []),
            discord.ui.ActionRow(
                CallbackButton(label="オーナー譲渡", emoji="👑", style=discord.ButtonStyle.primary,
                                  custom_id=f"tavern:{channel_id}:transfer", callback=self.transfer),
            )
        ))

    def current_owner(self):
        return get_owner_id(self.channel_id) or self.owner_id

    async def check(self, interaction):
        if not interaction.guild:
            await respond(interaction, "サーバー内で操作してください。")
            return False
        if interaction.user.id != self.current_owner():
            await respond(interaction, "このパネルを操作できるのは現在のオーナーだけです。")
            return False
        ch = interaction.guild.get_channel(self.channel_id)
        if not isinstance(ch, discord.VoiceChannel):
            await respond(interaction, "部屋が見つかりません。")
            return False
        return True

    def channel(self, interaction):
        ch = interaction.guild.get_channel(self.channel_id)
        return ch if isinstance(ch, discord.VoiceChannel) else None

    async def lock(self, interaction):
        if not await self.check(interaction): return
        ch, guild = self.channel(interaction), interaction.guild
        ow = ch.overwrites_for(guild.default_role)
        locked = ow.connect is not False
        try:
            ow.connect = False if locked else None
            await ch.set_permissions(guild.default_role, overwrite=ow)
            await respond(interaction, "🔒 ロックしました。" if locked else "🔓 ロックを解除しました。")
        except discord.HTTPException:
            await respond(interaction, "ロック設定に失敗しました。")

    async def rename(self, interaction):
        if not await self.check(interaction): return
        await interaction.response.send_modal(RoomModal(self.channel_id, self.current_owner(), "name"))

    async def limit(self, interaction):
        if not await self.check(interaction): return
        await interaction.response.send_modal(RoomModal(self.channel_id, self.current_owner(), "limit"))

    async def invite(self, interaction):
        if not await self.check(interaction): return
        await respond_view(interaction, MemberActionView(self.channel_id, self.current_owner(), "invite"))

    async def kick(self, interaction):
        if not await self.check(interaction): return
        await respond_view(interaction, MemberActionView(self.channel_id, self.current_owner(), "kick"))

    async def block(self, interaction):
        if not await self.check(interaction): return
        await respond_view(interaction, MemberActionView(self.channel_id, self.current_owner(), "block"))

    async def unblock(self, interaction):
        if not await self.check(interaction): return
        await respond_view(interaction, MemberActionView(self.channel_id, self.current_owner(), "unblock"))

    async def remember(self, interaction):
        if not await self.check(interaction): return
        ch = self.channel(interaction)
        cid = get_creator_channel_for_room(ch.id)
        if not cid: return await respond(interaction, "作成元チャンネルが見つかりません。")
        settings = json.dumps({"name": ch.name, "limit": ch.user_limit or 0}, ensure_ascii=False)
        save_prefs(interaction.guild.id, self.current_owner(), cid, name=ch.name,
                   limit=ch.user_limit or 0, saved=settings)
        await respond(interaction, "💾 現在の設定を記憶しました。")

    async def transfer(self, interaction):
        if not await self.check(interaction): return
        ch = self.channel(interaction)
        members = [m for m in ch.members if not m.bot and m.id != self.current_owner()]
        if not members: return await respond(interaction, "譲渡できるメンバーがいません。")
        await respond_view(interaction, TransferView(ch.id, self.current_owner(), members))


class RoomModal(discord.ui.Modal):
    def __init__(self, channel_id, owner_id, mode):
        super().__init__(title="部屋名変更" if mode == "name" else "人数制限")
        self.channel_id, self.owner_id, self.mode = channel_id, owner_id, mode
        self.value = discord.ui.TextInput(label="新しい部屋名" if mode == "name" else "人数（0〜99 / 0は無制限）",
                                          max_length=90 if mode == "name" else 2)
        self.add_item(self.value)

    async def on_submit(self, interaction):
        if interaction.user.id != get_panel_owner_id(self.channel_id):
            return await respond(interaction, "現在のオーナーのみ操作できます。")
        ch = interaction.guild.get_channel(self.channel_id)
        if not isinstance(ch, discord.VoiceChannel): return await respond(interaction, "部屋がありません。")
        try:
            if self.mode == "name":
                value = str(self.value.value).strip()
                if not value: return await respond(interaction, "名前を入力してください。")
                await ch.edit(name=value[:90])
                cid = get_creator_channel_for_room(ch.id)
                if cid: save_prefs(interaction.guild.id, self.owner_id, cid, name=value)
                await respond(interaction, f"部屋名を **{value[:90]}** に変更しました。")
            else:
                n = int(self.value.value)
                if not 0 <= n <= 99: raise ValueError
                await ch.edit(user_limit=n)
                cid = get_creator_channel_for_room(ch.id)
                if cid: save_prefs(interaction.guild.id, self.owner_id, cid, limit=n)
                await respond(interaction, f"人数制限を **{'無制限' if n == 0 else str(n)+'人'}** に変更しました。")
        except ValueError:
            await respond(interaction, "0〜99の数字を入力してください。")
        except discord.HTTPException:
            await respond(interaction, "変更に失敗しました。")


class MemberSelect(discord.ui.UserSelect):
    def __init__(self, channel_id, owner_id, action):
        super().__init__(placeholder="対象メンバーを選択", min_values=1, max_values=1)
        self.channel_id, self.owner_id, self.action = channel_id, owner_id, action

    async def callback(self, interaction):
        if interaction.user.id != get_panel_owner_id(self.channel_id):
            return await respond(interaction, "現在のオーナーのみ操作できます。")
        ch = interaction.guild.get_channel(self.channel_id)
        target = interaction.guild.get_member(self.values[0].id)
        if not isinstance(ch, discord.VoiceChannel) or not target or target.bot:
            return await respond(interaction, "対象メンバーが見つかりません。")
        try:
            if self.action == "invite":
                if target.id == self.owner_id: return await respond(interaction, "自分自身は対象にできません。")
                if get_room_kind(ch.id) == "creator" and is_blocked(interaction.guild.id, self.owner_id, target.id):
                    return await respond(interaction, "このメンバーはブロック中です。")
                ow = ch.overwrites_for(target)
                if ow.connect is True:
                    await ch.set_permissions(target, overwrite=None)
                    msg = f"{target.mention} の招待を解除しました。"
                else:
                    await ch.set_permissions(target, view_channel=True, connect=True, speak=True)
                    msg = f"{target.mention} を招待しました。"
            elif self.action == "kick":
                if target.voice and target.voice.channel and target.voice.channel.id == ch.id:
                    await target.move_to(None)
                await ch.set_permissions(target, overwrite=None)
                msg = f"{target.mention} を退出させました。"
            elif self.action in ("block", "unblock"):
                if get_room_kind(ch.id) != "creator": return await respond(interaction, "クリエイターVC専用機能です。")
                if target.id == self.owner_id: return await respond(interaction, "自分自身は対象にできません。")
                change_block(interaction.guild.id, self.owner_id, target.id, self.action == "block")
                if self.action == "block":
                    await ch.set_permissions(target, view_channel=True, connect=False)
                    if target.voice and target.voice.channel and target.voice.channel.id == ch.id:
                        await target.move_to(None)
                    msg = f"{target.mention} をブロックしました。"
                else:
                    await ch.set_permissions(target, overwrite=None)
                    msg = f"{target.mention} のブロックを解除しました。"
            await respond(interaction, msg)
        except discord.HTTPException:
            await respond(interaction, "操作に失敗しました。")


class MemberActionView(discord.ui.LayoutView):
    def __init__(self, channel_id, owner_id, action):
        super().__init__(timeout=120)
        labels = {"invite":"招待 / 招待解除", "kick":"メンバー退出", "block":"メンバーブロック", "unblock":"ブロック解除"}
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(f"## {labels[action]}\n対象メンバーを選択してください。"),
            discord.ui.ActionRow(MemberSelect(channel_id, owner_id, action))
        ))


class TransferSelect(discord.ui.Select):
    def __init__(self, channel_id, owner_id, members):
        options = [discord.SelectOption(label=m.display_name[:100], value=str(m.id)) for m in members[:25]]
        super().__init__(placeholder="新しいオーナーを選択", options=options, min_values=1, max_values=1)
        self.channel_id, self.owner_id = channel_id, owner_id

    async def callback(self, interaction):
        if interaction.user.id != get_panel_owner_id(self.channel_id):
            return await respond(interaction, "現在のオーナーのみ操作できます。")
        ch = interaction.guild.get_channel(self.channel_id)
        new_owner = interaction.guild.get_member(int(self.values[0]))
        if not isinstance(ch, discord.VoiceChannel) or not new_owner or new_owner.bot or new_owner not in ch.members:
            return await respond(interaction, "譲渡先はVC内にいるメンバーを選択してください。")
        kind = get_room_kind(ch.id)
        old_id = get_owner_id(ch.id)
        old = interaction.guild.get_member(old_id) if old_id else None
        try:
            await ch.set_permissions(new_owner, view_channel=True, connect=True, speak=True,
                                     manage_channels=True, move_members=True, mute_members=True, send_messages=True)
            if old:
                await ch.set_permissions(old, view_channel=True, connect=True, speak=True,
                                         manage_channels=False, move_members=False, mute_members=False, send_messages=True)
            with tavern_db() as db:
                if kind == "creator":
                    db.execute("UPDATE VC_CREATOR_ROOMS SET OWNER_ID=? WHERE CHANNEL_ID=?", (new_owner.id, ch.id))
                elif kind == "secret":
                    db.execute("UPDATE SECRET_ROOMS SET OWNER_ID=? WHERE CHANNEL_ID=?", (new_owner.id, ch.id))
            cog = interaction.client.get_cog("Tavern")
            if cog: cog.temp_vcs[ch.id] = new_owner.id
            await ch.send(f"👑 {new_owner.mention} が新しいオーナーになりました。")
            await respond(interaction, f"{new_owner.mention} にオーナーを譲渡しました。")
        except discord.HTTPException:
            await respond(interaction, "権限変更に失敗したため、オーナーは変更していません。")


class TransferView(discord.ui.LayoutView):
    def __init__(self, channel_id, owner_id, members):
        super().__init__(timeout=120)
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay("## オーナー譲渡\n譲渡先を選択してください。"),
            discord.ui.ActionRow(TransferSelect(channel_id, owner_id, members))
        ))


async def send_management_panel(channel, owner_id, kind):
    try:
        view = OwnerView(channel.id, owner_id, kind=kind, timeout=None)
        msg = await channel.send(view=view)
        try: await msg.pin()
        except discord.HTTPException: pass
    except discord.HTTPException:
        LOG.exception("管理パネル送信失敗 channel=%s", channel.id)


class Tavern(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.temp_vcs: dict[int, int] = {}
        self.creating: set[int] = set()
        self._room_locks: dict[int, asyncio.Lock] = {}
        self._cleanup_task.start()

    async def cog_load(self):
        setup_db()
        self._startup_task = asyncio.create_task(self._startup_reconcile())
        if not room_timer_loop.is_running():
            room_timer_loop.start()
        LOG.info("tavern loaded version=%s", VERSION)
        print(f"[拡張機能] tavern version={VERSION}", flush=True)

    def cog_unload(self):
        self._cleanup_task.cancel()
        if room_timer_loop.is_running():
            room_timer_loop.cancel()
        task = getattr(self, "_startup_task", None)
        if task and not task.done():
            task.cancel()

    async def _startup_reconcile(self):
        await self.bot.wait_until_ready()
        await self._reconcile_sessions()

    async def _reconcile_sessions(self):
        now = int(time.time())
        with tavern_db() as db:
            db.execute("DELETE FROM VC_MEMBER_SESSIONS")
            rooms = db.execute("SELECT CHANNEL_ID,GUILD_ID FROM VC_CREATOR_ROOMS UNION ALL SELECT CHANNEL_ID,GUILD_ID FROM SECRET_ROOMS").fetchall()
        for row in rooms:
            guild = self.bot.get_guild(int(row["GUILD_ID"]))
            ch = guild.get_channel(int(row["CHANNEL_ID"])) if guild else None
            if isinstance(ch, discord.VoiceChannel):
                for member in ch.members:
                    if not member.bot:
                        record_join(ch.id, member.id, now)

    @tasks.loop(minutes=2)
    async def _cleanup_task(self):
        await self.bot.wait_until_ready()
        try: await self._cleanup_empty_rooms()
        except Exception: LOG.exception("cleanup task error")

    async def _cleanup_empty_rooms(self):
        with tavern_db() as db:
            rows = db.execute("SELECT CHANNEL_ID,GUILD_ID FROM VC_CREATOR_ROOMS UNION ALL SELECT CHANNEL_ID,GUILD_ID FROM SECRET_ROOMS").fetchall()
        for row in rows:
            guild = self.bot.get_guild(int(row["GUILD_ID"]))
            if not guild: continue
            ch = guild.get_channel(int(row["CHANNEL_ID"]))
            if not isinstance(ch, discord.VoiceChannel) or not ch.members:
                if isinstance(ch, discord.VoiceChannel):
                    try: await ch.delete(reason="全員退出による自動削除")
                    except discord.HTTPException: pass
                await self._delete_room_record(int(row["CHANNEL_ID"]))

    async def _delete_room_record(self, channel_id):
        with tavern_db() as db:
            db.execute("DELETE FROM VC_CREATOR_ROOMS WHERE CHANNEL_ID=?", (channel_id,))
            db.execute("DELETE FROM SECRET_ROOMS WHERE CHANNEL_ID=?", (channel_id,))
        clear_room_time(channel_id)
        self.temp_vcs.pop(channel_id, None)
        self._room_locks.pop(channel_id, None)

    async def _cleanup_creator_rooms(self, creator_channel_id: int, guild: discord.Guild):
        with tavern_db() as db:
            rooms = db.execute("SELECT CHANNEL_ID FROM VC_CREATOR_ROOMS WHERE CREATOR_CHANNEL_ID=?",
                               (creator_channel_id,)).fetchall()
        for row in rooms:
            ch_id = int(row["CHANNEL_ID"])
            ch = guild.get_channel(ch_id)
            if isinstance(ch, discord.VoiceChannel):
                try:
                    if not ch.members:
                        await ch.delete(reason="クリエイター解除/再登録によるクリーンアップ")
                except discord.HTTPException:
                    pass
            await self._delete_room_record(ch_id)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if member.bot:
            return

        # 退出・移動時の滞在時間記録
        if before.channel and before.channel.id != (after.channel.id if after.channel else None):
            if get_room_kind(before.channel.id) in ("creator", "secret"):
                record_leave(before.channel.id, member.id)

        # 入室時
        if after.channel and isinstance(after.channel, discord.VoiceChannel):
            await self._handle_join_creator(member, after.channel)
            if get_room_kind(after.channel.id) in ("creator", "secret") and (
                not before.channel or before.channel.id != after.channel.id
            ):
                record_join(after.channel.id, member.id)

        # 退出・移動時の部屋処理（空になったら削除・オーナー譲渡）
        if before.channel and isinstance(before.channel, discord.VoiceChannel) and before.channel.id != (after.channel.id if after.channel else None):
            await self._handle_leave(member, before.channel)

    async def _handle_join_creator(self, member, channel):
        with tavern_db() as db:
            cfg = db.execute("SELECT * FROM VC_CREATOR_CONFIGS WHERE CREATOR_CHANNEL_ID=? AND ENABLED=1",
                             (channel.id,)).fetchone()
        if not cfg or member.id in self.creating: return
        self.creating.add(member.id)
        try: await self._create_creator_room(member, channel, dict(cfg))
        finally: self.creating.discard(member.id)

    async def _create_creator_room(self, member, creator_channel, cfg):
        guild = member.guild
        prefs = get_prefs(guild.id, member.id, creator_channel.id)
        name = str(prefs.get("LAST_NAME") or cfg.get("DEFAULT_NAME") or "お部屋")[:90]
        limit = int(prefs.get("LAST_LIMIT") or cfg.get("DEFAULT_LIMIT") or USER_LIMIT)
        category = guild.get_channel(int(cfg.get("CATEGORY_ID") or 0)) if cfg.get("CATEGORY_ID") else creator_channel.category
        if not isinstance(category, discord.CategoryChannel): category = creator_channel.category
        overwrites = dict(creator_channel.overwrites)
        overwrites[member] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True,
                    manage_channels=True, move_members=True, mute_members=True, send_messages=True)
        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True,
                    manage_channels=True, move_members=True, manage_messages=True, send_messages=True)
        with tavern_db() as db:
            used = {int(r[0]) for r in db.execute("SELECT ROOM_NUMBER FROM VC_CREATOR_ROOMS WHERE CREATOR_CHANNEL_ID=?",
                                                   (creator_channel.id,)).fetchall()}
        number = 1
        while number in used: number += 1
        final_name = f"{name}-{number}"
        try:
            ch = await guild.create_voice_channel(name=final_name, category=category, user_limit=max(0, min(99, limit)),
                bitrate=min(BITRATE, guild.bitrate_limit), overwrites=overwrites, reason=f"VCクリエイター: {member}")
        except discord.HTTPException:
            LOG.exception("VC作成失敗"); return
        with tavern_db() as db:
            db.execute("INSERT INTO VC_CREATOR_ROOMS VALUES (?,?,?,?,?,?)",
                       (ch.id, guild.id, creator_channel.id, number, member.id, int(time.time())))
        self.temp_vcs[ch.id] = member.id
        try: await member.move_to(ch)
        except discord.HTTPException: pass
        asyncio.create_task(send_management_panel(ch, member.id, "creator"))

    async def _auto_transfer_owner(self, ch: discord.VoiceChannel, old_owner_id: int):
        lock = self._room_locks.setdefault(ch.id, asyncio.Lock())
        async with lock:
            if get_owner_id(ch.id) != old_owner_id: return
            candidates = [m for m in ch.members if not m.bot and m.id != old_owner_id]
            if not candidates: return
            now = int(time.time())
            new_owner = max(candidates, key=lambda m: member_seconds(ch.id, m.id, now))
            old = ch.guild.get_member(old_owner_id)
            kind = get_room_kind(ch.id)
            try:
                await ch.set_permissions(new_owner, view_channel=True, connect=True, speak=True,
                    manage_channels=True, move_members=True, mute_members=True, send_messages=True)
                if old:
                    await ch.set_permissions(old, view_channel=True, connect=True, speak=True,
                        manage_channels=False, move_members=False, mute_members=False, send_messages=True)
            except discord.HTTPException:
                LOG.exception("自動オーナー譲渡の権限変更失敗 channel=%s", ch.id)
                return
            with tavern_db() as db:
                if kind == "creator":
                    cur = db.execute("UPDATE VC_CREATOR_ROOMS SET OWNER_ID=? WHERE CHANNEL_ID=? AND OWNER_ID=?",
                                     (new_owner.id, ch.id, old_owner_id))
                else:
                    cur = db.execute("UPDATE SECRET_ROOMS SET OWNER_ID=? WHERE CHANNEL_ID=? AND OWNER_ID=?",
                                     (new_owner.id, ch.id, old_owner_id))
                if cur.rowcount != 1: return
            self.temp_vcs[ch.id] = new_owner.id
            old_mention = old.mention if old else "オーナー"
            try:
                await ch.send(f"{old_mention}さんが退出したため{new_owner.mention}さんにオーナーを引き継ぎました！")
            except discord.HTTPException: pass

    async def _handle_leave(self, member, channel):
        await asyncio.sleep(1.2)
        ch = member.guild.get_channel(channel.id)
        if not isinstance(ch, discord.VoiceChannel):
            await self._delete_room_record(channel.id); return
        kind = get_room_kind(channel.id)
        if kind in ("creator", "secret"):
            owner_id = get_owner_id(channel.id)
            if owner_id == member.id and all(m.id != member.id for m in ch.members):
                if ch.members:
                    await self._auto_transfer_owner(ch, member.id)
                else:
                    try: await ch.delete(reason="部屋が空になりました")
                    except discord.HTTPException: pass
                    await self._delete_room_record(ch.id)
                    return
        if not ch.members and kind in ("creator", "secret"):
            try: await ch.delete(reason="全員退出による自動削除")
            except discord.HTTPException: pass
            await self._delete_room_record(ch.id)

    @app_commands.command(name="vc_creator", description="VCクリエイターを登録・設定します")
    @app_commands.describe(channel="入口VC", category="作成先カテゴリ", default_name="デフォルト部屋名",
                           default_limit="デフォルト人数制限（0で無制限）")
    @app_commands.guild_only()
    async def vc_creator(self, interaction, channel: discord.VoiceChannel,
                         category: Optional[discord.CategoryChannel] = None,
                         default_name: str = "お部屋",
                         default_limit: app_commands.Range[int, 0, 99] = 5):
        if not is_admin(interaction): return await respond(interaction, "管理者またはチャンネル管理権限が必要です。")
        await interaction.response.defer(ephemeral=True)
        await self._cleanup_creator_rooms(channel.id, interaction.guild)
        with tavern_db() as db:
            db.execute("""INSERT INTO VC_CREATOR_CONFIGS
                (CREATOR_CHANNEL_ID,GUILD_ID,CATEGORY_ID,ENABLED,DEFAULT_NAME,DEFAULT_LIMIT)
                VALUES (?,?,?,1,?,?) ON CONFLICT(CREATOR_CHANNEL_ID) DO UPDATE SET
                GUILD_ID=excluded.GUILD_ID,CATEGORY_ID=excluded.CATEGORY_ID,ENABLED=1,
                DEFAULT_NAME=excluded.DEFAULT_NAME,DEFAULT_LIMIT=excluded.DEFAULT_LIMIT""",
                (channel.id, interaction.guild.id, category.id if category else (channel.category_id or 0),
                 default_name[:90], int(default_limit)))
        await interaction.followup.send(f"✅ {channel.mention} をVCクリエイターに設定しました。", ephemeral=True)

    @app_commands.command(name="vc_creator_remove", description="VCクリエイター登録を解除します")
    @app_commands.guild_only()
    async def vc_creator_remove(self, interaction, channel: discord.VoiceChannel):
        if not is_admin(interaction): return await respond(interaction, "管理者権限が必要です。")
        await interaction.response.defer(ephemeral=True)
        await self._cleanup_creator_rooms(channel.id, interaction.guild)
        with tavern_db() as db:
            cur = db.execute("DELETE FROM VC_CREATOR_CONFIGS WHERE CREATOR_CHANNEL_ID=?", (channel.id,))
        await interaction.followup.send("登録を解除しました。" if cur.rowcount else "登録されていません。", ephemeral=True)

    @app_commands.command(name="secret_vc", description="無料シークレットVCを作成します（最大2人）")
    @app_commands.guild_only()
    async def secret_vc(self, interaction, partner: Optional[discord.Member] = None):
        if partner and (partner.bot or partner.id == interaction.user.id):
            return await respond(interaction, "有効な同伴者を指定してください。")
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        category = getattr(interaction.channel, "category", None)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
            interaction.user: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True,
                manage_channels=True, move_members=True, send_messages=True),
        }
        if partner: overwrites[partner] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True)
        if guild.me: overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True,
                manage_channels=True, move_members=True, manage_messages=True)
        try:
            ch = await guild.create_voice_channel(name=f"🔒 {interaction.user.display_name}", category=category,
                user_limit=2, bitrate=min(BITRATE, guild.bitrate_limit), overwrites=overwrites, reason="シークレットVC")
        except discord.HTTPException:
            return await interaction.followup.send("シークレットVCを作成できませんでした。", ephemeral=True)
        with tavern_db() as db:
            db.execute("INSERT INTO SECRET_ROOMS VALUES (?,?,?,?,?)",
                       (ch.id, guild.id, interaction.user.id, partner.id if partner else 0, int(time.time())))
        self.temp_vcs[ch.id] = interaction.user.id
        try:
            await interaction.user.move_to(ch)
            if partner and partner.voice: await partner.move_to(ch)
        except discord.HTTPException: pass
        asyncio.create_task(send_management_panel(ch, interaction.user.id, "secret"))
        await interaction.followup.send(f"シークレットVCを作成しました: {ch.mention}", ephemeral=True)

    @app_commands.command(name="set_clean_vc", description="クリーンVCを設定・解除します")
    @app_commands.guild_only()
    async def set_clean_vc(self, interaction, channel: discord.VoiceChannel, enable: bool = True):
        if not is_admin(interaction): return await respond(interaction, "管理者権限が必要です。")
        with tavern_db() as db:
            if enable: db.execute("INSERT OR REPLACE INTO CLEAN_VCS VALUES (?,?)", (channel.id, interaction.guild.id))
            else: db.execute("DELETE FROM CLEAN_VCS WHERE CHANNEL_ID=?", (channel.id,))
        await respond(interaction, "クリーンVCを設定しました。" if enable else "クリーンVCを解除しました。")

    @app_commands.command(name="vc_status", description="接続中のVCのステータスを設定・削除します")
    @app_commands.describe(status="表示するテキスト（空欄で削除）")
    @app_commands.guild_only()
    async def vc_status(self, interaction: discord.Interaction, status: str = ""):
        member = interaction.user if isinstance(interaction.user, discord.Member) else interaction.guild.get_member(interaction.user.id)
        if not member or not member.voice or not isinstance(member.voice.channel, discord.VoiceChannel):
            return await respond(interaction, "ボイスチャンネルに接続してから実行してください。")
        channel = member.voice.channel
        text = (status or "").strip()[:500]
        try:
            await channel.edit(status=(text or None))
            await respond(interaction, f"{channel.mention} のステータスを{'設定' if text else '削除'}しました。")
        except discord.Forbidden:
            await respond(interaction, "ボットにステータスを変更する権限がありません。")
        except discord.HTTPException:
            await respond(interaction, "ステータスの変更に失敗しました。")


    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        if isinstance(channel, discord.VoiceChannel):
            await cleanup_room(channel.id, "channel deleted event")

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = (interaction.data or {}).get("custom_id", "")
        if custom_id.startswith("room_buy:"):
            await handle_room_buy(interaction, custom_id)

    @app_commands.command(name="room_panel_post", description="【管理者】ダッシュボードのパネルをこのチャンネルに設置")
    @app_commands.describe(panel_id="ダッシュボードのパネルID")
    @app_commands.guild_only()
    async def room_panel_post(self, interaction: discord.Interaction, panel_id: int):
        if not is_admin(interaction):
            return await respond(interaction, "管理者権限が必要です。")
        if not supabase:
            return await respond(interaction, "Supabaseが設定されていません。")
        await interaction.response.defer(ephemeral=True)
        result = supabase.table("panels").select("*").eq("id", panel_id).eq("guild_id", interaction.guild_id).execute()
        if not result.data:
            return await interaction.followup.send("パネルが見つかりません。", ephemeral=True)
        panel = result.data[0]
        buttons_res = supabase.table("panel_buttons").select("*").eq("panel_id", panel_id).order("position").execute()
        buttons = buttons_res.data or []
        if not buttons:
            return await interaction.followup.send("このパネルにボタンがありません。", ephemeral=True)
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return await interaction.followup.send("テキストチャンネルで実行してください。", ephemeral=True)
        try:
            msg = await post_room_panel(channel, panel["title"], panel.get("description") or "", buttons)
        except Exception as e:
            return await interaction.followup.send(f"投稿に失敗しました: {e}", ephemeral=True)
        supabase.table("panels").update({"channel_id": channel.id, "message_id": msg.id}).eq("id", panel_id).execute()
        await interaction.followup.send(f"パネルを設置しました: {msg.jump_url}", ephemeral=True)



async def setup(bot: commands.Bot):
    await bot.add_cog(Tavern(bot))