# -*- coding: utf-8 -*-
"""
Blackjack Extension
discord.py 2.7 / Components V2

・複数台設置 / 通常チャンネル・スレッド・VCチャット欄対応
・台ごとの所有者制限 / 固定掛け金 1～100,000 G
・PLAY / HIT / STAND / 何度でも再プレイ可能
・結果表示後5秒で準備画面へ復帰
・money.db の WALLETS.BALANCE を使用
・再起動時は進行中ゲームを返金して台を停止
・二重決済防止 / 台ごとのロック / SQLite WAL
"""

from __future__ import annotations

import os
import json
import time
import sqlite3
import random
import asyncio
import logging
import re
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands


# =========================================================
# 設定
# =========================================================

BASE_DIR = Path(__file__).resolve().parent
BLACKJACK_DB = BASE_DIR / "blackjack.db"

_default_money_db = BASE_DIR / "money.db"
if not _default_money_db.exists() and (BASE_DIR.parent / "money.db").exists():
    _default_money_db = BASE_DIR.parent / "money.db"

MONEY_DB = Path(os.getenv("MONEY_DB_PATH", str(_default_money_db)))

MIN_BET = 1
MAX_BET = 100000

DB_TIMEOUT = 10
DB_BUSY_TIMEOUT = 10000

RESULT_DISPLAY_SECONDS = 5
ACTION_COOLDOWN = 0.2

# パネルカラー
COLOR_NORMAL = 0xF2C94C
COLOR_WIN = 0xF2C94C
COLOR_LOSE = 0xD94B55
COLOR_DRAW = 0xD6AD55
COLOR_CLOSED = 0x777777

TITLE = "# 🃏BlackjackCasino"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("blackjack")


# =========================================================
# データベース
# =========================================================

def connect_blackjack():
    conn = sqlite3.connect(BLACKJACK_DB, timeout=DB_TIMEOUT)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT}")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def connect_money():
    conn = sqlite3.connect(MONEY_DB, timeout=DB_TIMEOUT)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT}")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def create_tables_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS BLACKJACK_TABLES (
            ID INTEGER PRIMARY KEY AUTOINCREMENT,
            GUILD_ID INTEGER NOT NULL,
            OWNER_ID INTEGER NOT NULL,
            BET INTEGER NOT NULL,
            CHANNEL_ID INTEGER,
            MESSAGE_ID INTEGER,
            CREATED_AT TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)


def migrate_blackjack_tables(conn):
    row = conn.execute("""
        SELECT sql FROM sqlite_master
        WHERE type='table' AND name='BLACKJACK_TABLES'
    """).fetchone()

    if row is None:
        create_tables_schema(conn)
        return

    old_sql = re.sub(r"\s+", "", (row["sql"] or "").upper())

    if "UNIQUE(GUILD_ID,OWNER_ID)" not in old_sql:
        return

    logger.info("ブラックジャック台テーブルを複数台対応に移行します")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS BLACKJACK_TABLES_NEW (
            ID INTEGER PRIMARY KEY AUTOINCREMENT,
            GUILD_ID INTEGER NOT NULL,
            OWNER_ID INTEGER NOT NULL,
            BET INTEGER NOT NULL,
            CHANNEL_ID INTEGER,
            MESSAGE_ID INTEGER,
            CREATED_AT TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.execute("""
        INSERT OR IGNORE INTO BLACKJACK_TABLES_NEW
        (ID, GUILD_ID, OWNER_ID, BET, CHANNEL_ID, MESSAGE_ID, CREATED_AT)
        SELECT ID, GUILD_ID, OWNER_ID, BET, CHANNEL_ID, MESSAGE_ID, CREATED_AT
        FROM BLACKJACK_TABLES
    """)

    conn.execute("DROP TABLE BLACKJACK_TABLES")

    conn.execute("""
        ALTER TABLE BLACKJACK_TABLES_NEW
        RENAME TO BLACKJACK_TABLES
    """)


def init_database():
    BLACKJACK_DB.parent.mkdir(parents=True, exist_ok=True)
    MONEY_DB.parent.mkdir(parents=True, exist_ok=True)

    with connect_blackjack() as conn:
        conn.execute("PRAGMA journal_mode=WAL")

        create_tables_schema(conn)
        migrate_blackjack_tables(conn)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS BLACKJACK_GAMES (
                ID INTEGER PRIMARY KEY AUTOINCREMENT,
                TABLE_ID INTEGER NOT NULL,
                GUILD_ID INTEGER NOT NULL,
                OWNER_ID INTEGER NOT NULL,
                BET INTEGER NOT NULL,
                DECK TEXT NOT NULL,
                PLAYER_HAND TEXT NOT NULL,
                DEALER_HAND TEXT NOT NULL,
                STATUS TEXT NOT NULL DEFAULT 'ACTIVE',
                PAYOUT INTEGER NOT NULL DEFAULT 0,
                PAYOUT_DONE INTEGER NOT NULL DEFAULT 0,
                CREATED_AT TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS IDX_BLACKJACK_GAMES_TABLE
            ON BLACKJACK_GAMES(TABLE_ID, STATUS)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS IDX_BLACKJACK_TABLES_OWNER
            ON BLACKJACK_TABLES(GUILD_ID, OWNER_ID)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS IDX_BLACKJACK_TABLES_CHANNEL
            ON BLACKJACK_TABLES(CHANNEL_ID)
        """)

        conn.execute("""
            CREATE INDEX IF NOT EXISTS IDX_BLACKJACK_TABLES_MESSAGE
            ON BLACKJACK_TABLES(MESSAGE_ID)
        """)

    with connect_money() as conn:
        conn.execute("PRAGMA journal_mode=WAL")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS BLACKJACK_PAYOUTS (
                GAME_KEY TEXT PRIMARY KEY,
                GUILD_ID INTEGER NOT NULL,
                USER_ID INTEGER NOT NULL,
                AMOUNT INTEGER NOT NULL,
                CREATED_AT TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


# =========================================================
# 所持金
# =========================================================

def get_balance(guild_id, user_id):
    with connect_money() as conn:
        row = conn.execute("""
            SELECT BALANCE FROM WALLETS
            WHERE GUILD_ID=? AND USER_ID=?
        """, (guild_id, user_id)).fetchone()

        return int(row["BALANCE"]) if row else 0


def change_balance(guild_id, user_id, amount):
    with connect_money() as conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute("""
            SELECT BALANCE FROM WALLETS
            WHERE GUILD_ID=? AND USER_ID=?
        """, (guild_id, user_id)).fetchone()

        if row is None:
            if amount < 0:
                conn.rollback()
                raise ValueError("所持金が不足しています。")

            conn.execute("""
                INSERT INTO WALLETS
                (GUILD_ID, USER_ID, BALANCE, BANK_BALANCE, GEMS)
                VALUES (?, ?, ?, 0, 0)
            """, (guild_id, user_id, amount))

        else:
            new_balance = int(row["BALANCE"]) + amount

            if new_balance < 0:
                conn.rollback()
                raise ValueError("所持金が不足しています。")

            conn.execute("""
                UPDATE WALLETS SET BALANCE=?
                WHERE GUILD_ID=? AND USER_ID=?
            """, (new_balance, guild_id, user_id))

        conn.commit()


def change_balance_once(game_key, guild_id, user_id, amount):
    with connect_money() as conn:
        conn.execute("BEGIN IMMEDIATE")

        exists = conn.execute("""
            SELECT GAME_KEY FROM BLACKJACK_PAYOUTS
            WHERE GAME_KEY=?
        """, (game_key,)).fetchone()

        if exists:
            conn.commit()
            return False

        row = conn.execute("""
            SELECT BALANCE FROM WALLETS
            WHERE GUILD_ID=? AND USER_ID=?
        """, (guild_id, user_id)).fetchone()

        if row is None:
            if amount < 0:
                conn.rollback()
                raise ValueError("所持金が不足しています。")

            conn.execute("""
                INSERT INTO WALLETS
                (GUILD_ID, USER_ID, BALANCE, BANK_BALANCE, GEMS)
                VALUES (?, ?, ?, 0, 0)
            """, (guild_id, user_id, amount))

        else:
            new_balance = int(row["BALANCE"]) + amount

            if new_balance < 0:
                conn.rollback()
                raise ValueError("所持金が不足しています。")

            conn.execute("""
                UPDATE WALLETS SET BALANCE=?
                WHERE GUILD_ID=? AND USER_ID=?
            """, (new_balance, guild_id, user_id))

        conn.execute("""
            INSERT INTO BLACKJACK_PAYOUTS
            (GAME_KEY, GUILD_ID, USER_ID, AMOUNT)
            VALUES (?, ?, ?, ?)
        """, (game_key, guild_id, user_id, amount))

        conn.commit()
        return True


def has_game_payout(game_id):
    with connect_money() as conn:
        return conn.execute("""
            SELECT GAME_KEY FROM BLACKJACK_PAYOUTS
            WHERE GAME_KEY=?
        """, (f"blackjack-game-{game_id}",)).fetchone() is not None


def refund_interrupted_game(game, refund_key):
    game_id = int(game["ID"])

    refund_amount = (
        0 if has_game_payout(game_id)
        else int(game["BET"])
    )

    if refund_amount:
        change_balance_once(
            refund_key,
            int(game["GUILD_ID"]),
            int(game["OWNER_ID"]),
            refund_amount
        )

    with connect_blackjack() as conn:
        conn.execute("""
            UPDATE BLACKJACK_GAMES
            SET STATUS='INTERRUPTED', PAYOUT=?, PAYOUT_DONE=1
            WHERE ID=? AND STATUS='ACTIVE'
        """, (refund_amount, game_id))

    return refund_amount


# =========================================================
# カード処理
# =========================================================

SUITS = ["S", "H", "D", "C"]

RANKS = [
    "A", "2", "3", "4", "5", "6", "7",
    "8", "9", "10", "J", "Q", "K"
]

SUIT_SYMBOLS = {
    "S": "♠️",
    "H": "♥️",
    "D": "♦️",
    "C": "♣️",
}


def create_deck():
    deck = [
        {"suit": suit, "rank": rank}
        for suit in SUITS
        for rank in RANKS
    ]

    random.shuffle(deck)
    return deck


def draw_card(deck):
    if not deck:
        deck.extend(create_deck())

    return deck.pop()


def card_value(card):
    rank = card["rank"]

    if rank in ("J", "Q", "K"):
        return 10

    if rank == "A":
        return 11

    return int(rank)


def hand_value(hand):
    total = sum(card_value(card) for card in hand)
    aces = sum(1 for card in hand if card["rank"] == "A")

    while total > 21 and aces:
        total -= 10
        aces -= 1

    return total


def is_blackjack(hand):
    return len(hand) == 2 and hand_value(hand) == 21


def format_card(card):
    suit = SUIT_SYMBOLS.get(card["suit"], card["suit"])
    return f"【{suit} {card['rank']}】"


def format_hand(hand):
    if not hand:
        return "なし"

    return " ".join(format_card(card) for card in hand)


# =========================================================
# 台・ゲームDB操作
# =========================================================

def get_table(table_id):
    with connect_blackjack() as conn:
        return conn.execute(
            "SELECT * FROM BLACKJACK_TABLES WHERE ID=?",
            (table_id,)
        ).fetchone()


def get_table_by_message(message_id):
    with connect_blackjack() as conn:
        return conn.execute("""
            SELECT * FROM BLACKJACK_TABLES
            WHERE MESSAGE_ID=? LIMIT 1
        """, (message_id,)).fetchone()


def get_user_tables_in_channel(guild_id, user_id, channel_id):
    with connect_blackjack() as conn:
        return conn.execute("""
            SELECT * FROM BLACKJACK_TABLES
            WHERE GUILD_ID=? AND OWNER_ID=? AND CHANNEL_ID=?
            ORDER BY ID DESC
        """, (guild_id, user_id, channel_id)).fetchall()


def get_active_game(table_id):
    with connect_blackjack() as conn:
        return conn.execute("""
            SELECT * FROM BLACKJACK_GAMES
            WHERE TABLE_ID=? AND STATUS='ACTIVE'
            ORDER BY ID DESC LIMIT 1
        """, (table_id,)).fetchone()


def get_game(game_id):
    with connect_blackjack() as conn:
        return conn.execute(
            "SELECT * FROM BLACKJACK_GAMES WHERE ID=?",
            (game_id,)
        ).fetchone()


def get_tables_by_channel(channel_id):
    with connect_blackjack() as conn:
        return conn.execute(
            "SELECT * FROM BLACKJACK_TABLES WHERE CHANNEL_ID=?",
            (channel_id,)
        ).fetchall()


def save_game(game_id, deck, player_hand, dealer_hand):
    with connect_blackjack() as conn:
        conn.execute("""
            UPDATE BLACKJACK_GAMES
            SET DECK=?, PLAYER_HAND=?, DEALER_HAND=?
            WHERE ID=? AND STATUS='ACTIVE'
        """, (
            json.dumps(deck, separators=(",", ":")),
            json.dumps(player_hand, separators=(",", ":")),
            json.dumps(dealer_hand, separators=(",", ":")),
            game_id
        ))


def create_game(table, deck, player_hand, dealer_hand):
    with connect_blackjack() as conn:
        cur = conn.execute("""
            INSERT INTO BLACKJACK_GAMES
            (TABLE_ID, GUILD_ID, OWNER_ID, BET, DECK,
             PLAYER_HAND, DEALER_HAND, STATUS)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE')
        """, (
            table["ID"],
            table["GUILD_ID"],
            table["OWNER_ID"],
            table["BET"],
            json.dumps(deck, separators=(",", ":")),
            json.dumps(player_hand, separators=(",", ":")),
            json.dumps(dealer_hand, separators=(",", ":"))
        ))

        return cur.lastrowid


def settle_game(game_id, result, payout):
    game = get_game(game_id)

    if game is None:
        raise ValueError("ゲームが見つかりません。")

    if game["STATUS"] != "ACTIVE":
        return int(game["PAYOUT"])

    change_balance_once(
        f"blackjack-game-{game_id}",
        int(game["GUILD_ID"]),
        int(game["OWNER_ID"]),
        int(payout)
    )

    with connect_blackjack() as conn:
        conn.execute("BEGIN IMMEDIATE")

        current = conn.execute(
            "SELECT STATUS FROM BLACKJACK_GAMES WHERE ID=?",
            (game_id,)
        ).fetchone()

        if current is None:
            conn.rollback()
            raise ValueError("ゲームが見つかりません。")

        if current["STATUS"] == "ACTIVE":
            conn.execute("""
                UPDATE BLACKJACK_GAMES
                SET STATUS=?, PAYOUT=?, PAYOUT_DONE=1
                WHERE ID=? AND STATUS='ACTIVE'
            """, (result, payout, game_id))

        conn.commit()

    return int(payout)


def insert_table(guild_id, user_id, bet, channel_id):
    with connect_blackjack() as conn:
        cur = conn.execute("""
            INSERT INTO BLACKJACK_TABLES
            (GUILD_ID, OWNER_ID, BET, CHANNEL_ID, MESSAGE_ID)
            VALUES (?, ?, ?, ?, NULL)
        """, (guild_id, user_id, bet, channel_id))

        return cur.lastrowid


def set_table_message(table_id, message_id):
    with connect_blackjack() as conn:
        conn.execute(
            "UPDATE BLACKJACK_TABLES SET MESSAGE_ID=? WHERE ID=?",
            (message_id, table_id)
        )


def delete_table(table_id):
    with connect_blackjack() as conn:
        conn.execute(
            "DELETE FROM BLACKJACK_TABLES WHERE ID=?",
            (table_id,)
        )


def create_shutdown_cleanup():
    with connect_blackjack() as conn:
        games = conn.execute("""
            SELECT * FROM BLACKJACK_GAMES
            WHERE STATUS='ACTIVE'
        """).fetchall()

        tables = conn.execute(
            "SELECT ID FROM BLACKJACK_TABLES"
        ).fetchall()

    failed_ids = set()

    for game in games:
        try:
            refund_interrupted_game(
                game,
                f"blackjack-restart-refund-{int(game['ID'])}"
            )

        except Exception:
            failed_ids.add(int(game["TABLE_ID"]))

            logger.exception(
                "再起動時の返金失敗。台ID=%s ゲームID=%s",
                game["TABLE_ID"],
                game["ID"]
            )

    with connect_blackjack() as conn:
        if failed_ids:
            marks = ",".join("?" for _ in failed_ids)

            conn.execute(
                f"DELETE FROM BLACKJACK_TABLES WHERE ID NOT IN ({marks})",
                tuple(failed_ids)
            )

        else:
            conn.execute("DELETE FROM BLACKJACK_TABLES")

    logger.info(
        "ブラックジャック再起動処理完了。停止台=%s / 要確認=%s",
        len(tables) - len(failed_ids),
        len(failed_ids)
    )


# =========================================================
# Components V2
# =========================================================

def add_separator(children):
    """
    Discord標準のグレーの実線区切りを追加する。
    文字による点線・罫線は使用しない。
    """
    children.append(discord.ui.Separator())


def create_closed_panel(description):
    view = discord.ui.LayoutView(timeout=None)

    view.add_item(
        discord.ui.Container(
            discord.ui.TextDisplay(TITLE),
            discord.ui.Separator(),
            discord.ui.TextDisplay(str(description)),
            accent_colour=COLOR_CLOSED
        )
    )

    return view


class BlackjackPanelView(discord.ui.LayoutView):

    def __init__(
        self,
        cog,
        owner_id,
        mode,
        table_id,
        game_id=None,
        disabled=False,
        panel_text=None,
        action_text=None,
        separator_before_action=False,
        accent_color=COLOR_NORMAL
    ):
        super().__init__(timeout=None)

        self.cog = cog
        self.owner_id = int(owner_id)
        self.mode = mode
        self.table_id = int(table_id)
        self.game_id = (
            int(game_id) if game_id is not None else None
        )

        buttons = []

        if mode == "waiting":
            play = discord.ui.Button(
                label="🃏 PLAY",
                style=discord.ButtonStyle.success,
                custom_id=f"blackjack:play:{self.table_id}",
                disabled=disabled
            )

            play.callback = self.play_callback
            buttons.append(play)

        elif mode == "playing":
            hit = discord.ui.Button(
                label="🃏 HIT",
                style=discord.ButtonStyle.primary,
                custom_id=f"blackjack:hit:{self.game_id}",
                disabled=disabled
            )

            stand = discord.ui.Button(
                label="✋ STAND",
                style=discord.ButtonStyle.danger,
                custom_id=f"blackjack:stand:{self.game_id}",
                disabled=disabled
            )

            hit.callback = self.hit_callback
            stand.callback = self.stand_callback

            buttons.extend([hit, stand])

        children = [
            discord.ui.TextDisplay(TITLE),
            discord.ui.Separator()
        ]

        if panel_text:
            children.append(
                discord.ui.TextDisplay(str(panel_text))
            )

        if separator_before_action:
            add_separator(children)

        if action_text:
            children.append(
                discord.ui.TextDisplay(str(action_text))
            )

        if buttons:
            children.append(
                discord.ui.ActionRow(*buttons)
            )

        self.add_item(
            discord.ui.Container(
                *children,
                accent_colour=accent_color
            )
        )

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "この台は設置者専用です。",
                ephemeral=True
            )
            return False

        return True

    async def play_callback(self, interaction):
        await self.cog.start_game(
            interaction,
            self.table_id
        )

    async def hit_callback(self, interaction):
        await self.cog.hit(
            interaction,
            self.game_id,
            self.table_id,
            self.owner_id
        )

    async def stand_callback(self, interaction):
        await self.cog.stand(
            interaction,
            self.game_id,
            self.table_id,
            self.owner_id
        )


async def send_interaction_error(interaction, message):
    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                message,
                ephemeral=True
            )
        else:
            await interaction.response.send_message(
                message,
                ephemeral=True
            )

    except discord.HTTPException:
        logger.exception(
            "Interactionへのエラー応答に失敗しました"
        )


# =========================================================
# Blackjack Cog
# =========================================================

class Blackjack(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self.locks = {}
        self.last_action_at = {}
        self.result_tasks = {}

    def cog_unload(self):
        for task in list(self.result_tasks.values()):
            if not task.done():
                task.cancel()

        self.result_tasks.clear()

    async def cog_load(self):
        await asyncio.to_thread(
            self.initialize_and_cleanup
        )

        logger.info(
            "ブラックジャック機能を初期化しました"
        )

    def initialize_and_cleanup(self):
        init_database()
        create_shutdown_cleanup()

    def get_lock(self, table_id):
        table_id = int(table_id)

        if table_id not in self.locks:
            self.locks[table_id] = asyncio.Lock()

        return self.locks[table_id]

    def is_action_too_fast(self, game_id):
        now = time.monotonic()
        last = self.last_action_at.get(game_id, 0)

        if now - last < ACTION_COOLDOWN:
            return True

        self.last_action_at[game_id] = now
        return False

    def is_supported_channel(self, channel):
        return isinstance(
            channel,
            (
                discord.TextChannel,
                discord.Thread,
                discord.VoiceChannel,
                discord.StageChannel
            )
        )

    async def edit_game_message(self, interaction, view):
        try:
            await interaction.edit_original_response(
                view=view
            )

            return True

        except discord.NotFound:
            logger.info(
                "ブラックジャック画面が削除済みのため更新をスキップ"
            )

            return False

        except discord.HTTPException:
            logger.exception(
                "ブラックジャック画面の更新に失敗"
            )

            return False

    # -----------------------------------------------------
    # 待機画面
    # -----------------------------------------------------

    def create_waiting_text(self, bet, player_name):
        return (
            f"プレイヤー　{player_name}\n\n"
            f"掛け金　{bet:,} G\n\n"
            "遊び方\n"
            "PLAYで開始\n"
            "HITでカードを引き、STANDで勝負。\n"
            "21に近い方が勝利。21を超えると負け。\n"
            "ディーラーは17以上になるまでカードを引きます。"
        )

    # -----------------------------------------------------
    # 台設置コマンド
    # -----------------------------------------------------

    @app_commands.command(
        name="blackjack_table",
        description="自分専用のブラックジャック台を設置します"
    )
    @app_commands.describe(
        bet="1ゲームごとの固定掛け金"
    )
    async def blackjack_table(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET, MAX_BET]
    ):
        if interaction.guild is None:
            await interaction.response.send_message(
                "サーバー内で使用してください。",
                ephemeral=True
            )
            return

        if not self.is_supported_channel(interaction.channel):
            await interaction.response.send_message(
                "このチャンネルでは台を設置できません。",
                ephemeral=True
            )
            return

        await interaction.response.defer(
            ephemeral=False,
            thinking=True
        )

        guild_id = interaction.guild.id
        user_id = interaction.user.id
        channel_id = interaction.channel_id

        table_id = None

        try:
            balance = await asyncio.to_thread(
                get_balance,
                guild_id,
                user_id
            )

            if balance < bet:
                await interaction.followup.send(
                    f"所持金が不足しています。\n"
                    f"必要額：{bet:,} G\n"
                    f"所持金：{balance:,} G",
                    ephemeral=True
                )

                return

            table_id = await asyncio.to_thread(
                insert_table,
                guild_id,
                user_id,
                bet,
                channel_id
            )

            player_name = (
                getattr(
                    interaction.user,
                    "display_name",
                    interaction.user.name
                )
            )

            view = BlackjackPanelView(
                self,
                user_id,
                "waiting",
                table_id,
                panel_text=self.create_waiting_text(
                    bet,
                    player_name
                ),
                action_text="プレイを押してゲームスタート",
                separator_before_action=True,
                accent_color=COLOR_NORMAL
            )

            message = await interaction.followup.send(
                view=view,
                wait=True
            )

            await asyncio.to_thread(
                set_table_message,
                table_id,
                message.id
            )

        except Exception:
            logger.exception(
                "ブラックジャック台の設置に失敗"
            )

            if table_id is not None:
                try:
                    await asyncio.to_thread(
                        delete_table,
                        table_id
                    )

                except Exception:
                    logger.exception(
                        "設置失敗後の台データ削除に失敗"
                    )

            await send_interaction_error(
                interaction,
                "台の設置中にエラーが発生しました。"
            )

    # -----------------------------------------------------
    # ゲーム開始
    # -----------------------------------------------------

    async def start_game(self, interaction, table_id):
        await interaction.response.defer()

        async with self.get_lock(table_id):

            table = await asyncio.to_thread(
                get_table,
                table_id
            )

            if table is None:
                await send_interaction_error(
                    interaction,
                    "この台は停止しています。"
                )
                return

            if int(table["OWNER_ID"]) != interaction.user.id:
                await send_interaction_error(
                    interaction,
                    "この台の所有者ではありません。"
                )
                return

            if int(table["CHANNEL_ID"] or 0) != interaction.channel_id:
                await send_interaction_error(
                    interaction,
                    "台が設置されているチャンネルから操作してください。"
                )
                return

            if await asyncio.to_thread(
                get_active_game,
                table_id
            ):
                await send_interaction_error(
                    interaction,
                    "現在ゲームが進行中です。"
                )
                return

            bet = int(table["BET"])

            try:
                await asyncio.to_thread(
                    change_balance,
                    int(table["GUILD_ID"]),
                    int(table["OWNER_ID"]),
                    -bet
                )

            except ValueError:
                await send_interaction_error(
                    interaction,
                    "所持金が不足しています。"
                )
                return

            deck = create_deck()

            player_hand = [
                draw_card(deck),
                draw_card(deck)
            ]

            dealer_hand = [
                draw_card(deck),
                draw_card(deck)
            ]

            try:
                game_id = await asyncio.to_thread(
                    create_game,
                    table,
                    deck,
                    player_hand,
                    dealer_hand
                )

            except Exception:
                logger.exception(
                    "ゲーム作成に失敗"
                )

                try:
                    await asyncio.to_thread(
                        change_balance,
                        int(table["GUILD_ID"]),
                        int(table["OWNER_ID"]),
                        bet
                    )

                except Exception:
                    logger.exception(
                        "ゲーム作成失敗時の返金に失敗"
                    )

                await send_interaction_error(
                    interaction,
                    "ゲーム開始に失敗しました。掛け金の返金状況を確認してください。"
                )

                return

            player_bj = is_blackjack(player_hand)
            dealer_bj = is_blackjack(dealer_hand)

            if player_bj or dealer_bj:

                if player_bj and dealer_bj:
                    result = "DRAW"
                    payout = bet

                elif player_bj:
                    result = "BLACKJACK"
                    payout = (bet * 5) // 2

                else:
                    result = "LOSE"
                    payout = 0

                try:
                    await asyncio.to_thread(
                        settle_game,
                        game_id,
                        result,
                        payout
                    )

                except Exception:
                    logger.exception(
                        "ブラックジャックの決済に失敗"
                    )

                    await send_interaction_error(
                        interaction,
                        "決済に失敗しました。管理者に連絡してください。"
                    )

                    return

                await self.show_result(
                    interaction,
                    table,
                    game_id,
                    player_hand,
                    dealer_hand,
                    bet,
                    result
                )

                return

            await asyncio.to_thread(
                save_game,
                game_id,
                deck,
                player_hand,
                dealer_hand
            )

            await self.show_playing_panel(
                interaction,
                game_id,
                table_id,
                interaction.user.id,
                player_hand,
                dealer_hand,
                bet
            )

    # -----------------------------------------------------
    # プレイ画面
    # -----------------------------------------------------

    async def show_playing_panel(
        self,
        interaction,
        game_id,
        table_id,
        owner_id,
        player_hand,
        dealer_hand,
        bet
    ):
        # ディーラーの伏せカードは表示しない。
        dealer_visible = (
            format_card(dealer_hand[0])
            if dealer_hand
            else "なし"
        )

        panel_text = (
            f"掛け金　{bet:,} G\n\n"
            f"ディーラー\n"
            f"{dealer_visible}\n\n"
            f"プレイヤー\n"
            f"{format_hand(player_hand)}\n"
            f"合計　{hand_value(player_hand)}点"
        )

        view = BlackjackPanelView(
            self,
            owner_id,
            "playing",
            table_id,
            game_id,
            panel_text=panel_text,
            action_text="ヒットかスタンドを選んでください。",
            separator_before_action=True,
            accent_color=COLOR_NORMAL
        )

        await self.edit_game_message(
            interaction,
            view
        )

    # -----------------------------------------------------
    # HIT
    # -----------------------------------------------------

    async def hit(
        self,
        interaction,
        game_id,
        table_id,
        owner_id
    ):
        await interaction.response.defer()

        async with self.get_lock(table_id):

            game = await asyncio.to_thread(
                get_game,
                game_id
            )

            if game is None or game["STATUS"] != "ACTIVE":
                await send_interaction_error(
                    interaction,
                    "このゲームは終了しています。"
                )
                return

            if self.is_action_too_fast(game_id):
                await send_interaction_error(
                    interaction,
                    "操作が速すぎます。少し待ってから操作してください。"
                )
                return

            deck = json.loads(game["DECK"])
            player_hand = json.loads(game["PLAYER_HAND"])
            dealer_hand = json.loads(game["DEALER_HAND"])

            player_hand.append(
                draw_card(deck)
            )

            await asyncio.to_thread(
                save_game,
                game_id,
                deck,
                player_hand,
                dealer_hand
            )

            score = hand_value(player_hand)
            bet = int(game["BET"])

            if score > 21:
                try:
                    await asyncio.to_thread(
                        settle_game,
                        game_id,
                        "LOSE",
                        0
                    )

                except Exception:
                    logger.exception(
                        "バースト時の決済に失敗"
                    )

                    await send_interaction_error(
                        interaction,
                        "決済に失敗しました。管理者に連絡してください。"
                    )

                    return

                table = await asyncio.to_thread(
                    get_table,
                    table_id
                )

                await self.show_result(
                    interaction,
                    table,
                    game_id,
                    player_hand,
                    dealer_hand,
                    bet,
                    "LOSE"
                )

                return

            if score == 21:
                await self.finish_round(
                    interaction,
                    game,
                    deck,
                    player_hand,
                    dealer_hand
                )

                return

            await self.show_playing_panel(
                interaction,
                game_id,
                table_id,
                owner_id,
                player_hand,
                dealer_hand,
                bet
            )

    # -----------------------------------------------------
    # STAND
    # -----------------------------------------------------

    async def stand(
        self,
        interaction,
        game_id,
        table_id,
        owner_id
    ):
        await interaction.response.defer()

        async with self.get_lock(table_id):

            game = await asyncio.to_thread(
                get_game,
                game_id
            )

            if game is None or game["STATUS"] != "ACTIVE":
                await send_interaction_error(
                    interaction,
                    "このゲームは終了しています。"
                )
                return

            if self.is_action_too_fast(game_id):
                await send_interaction_error(
                    interaction,
                    "操作が速すぎます。少し待ってから操作してください。"
                )
                return

            deck = json.loads(game["DECK"])
            player_hand = json.loads(game["PLAYER_HAND"])
            dealer_hand = json.loads(game["DEALER_HAND"])

            await self.finish_round(
                interaction,
                game,
                deck,
                player_hand,
                dealer_hand
            )

    # -----------------------------------------------------
    # ラウンド終了
    # -----------------------------------------------------

    async def finish_round(
        self,
        interaction,
        game,
        deck,
        player_hand,
        dealer_hand
    ):
        while hand_value(dealer_hand) < 17:
            dealer_hand.append(
                draw_card(deck)
            )

        player_score = hand_value(player_hand)
        dealer_score = hand_value(dealer_hand)

        bet = int(game["BET"])

        if player_score > 21:
            result = "LOSE"
            payout = 0

        elif dealer_score > 21 or player_score > dealer_score:
            result = "WIN"
            payout = bet * 2

        elif player_score < dealer_score:
            result = "LOSE"
            payout = 0

        else:
            result = "DRAW"
            payout = bet

        try:
            await asyncio.to_thread(
                settle_game,
                int(game["ID"]),
                result,
                payout
            )

        except Exception:
            logger.exception(
                "ラウンド決済に失敗"
            )

            await send_interaction_error(
                interaction,
                "決済に失敗しました。管理者に連絡してください。"
            )

            return

        table = await asyncio.to_thread(
            get_table,
            int(game["TABLE_ID"])
        )

        await self.show_result(
            interaction,
            table,
            int(game["ID"]),
            player_hand,
            dealer_hand,
            bet,
            result
        )

    # -----------------------------------------------------
    # 結果メッセージ
    # -----------------------------------------------------

    def make_result_message(
        self,
        result,
        player_hand,
        dealer_hand
    ):
        player_score = hand_value(player_hand)
        dealer_score = hand_value(dealer_hand)

        if result == "BLACKJACK":
            message = "ブラックジャック！あなたの勝利！"

        elif result == "WIN":
            if dealer_score > 21:
                message = (
                    "ディーラーはバーストしました。あなたの勝利！"
                )
            else:
                message = (
                    "ディーラーのカードを上回りました。あなたの勝利！"
                )

        elif result == "DRAW":
            message = "引き分けです。"

        else:
            if player_score > 21:
                message = (
                    "あなたはバーストしました。負けです！"
                )

            elif is_blackjack(dealer_hand):
                message = (
                    "ディーラーのブラックジャック！あなたの負け！"
                )

            else:
                message = (
                    "ディーラーのカードがあなたのカードを上回りました。あなたの負け！"
                )

        return message

    # -----------------------------------------------------
    # 結果画面
    # -----------------------------------------------------

    async def show_result(
        self,
        interaction,
        table,
        game_id,
        player_hand,
        dealer_hand,
        bet,
        result
    ):
        if table is None:
            await self.edit_game_message(
                interaction,
                create_closed_panel(
                    "この台は停止しています。"
                )
            )
            return

        if result in ("WIN", "BLACKJACK"):
            accent = COLOR_WIN

        elif result == "LOSE":
            accent = COLOR_LOSE

        else:
            accent = COLOR_DRAW

        player_score = hand_value(player_hand)
        dealer_score = hand_value(dealer_hand)

        result_message = self.make_result_message(
            result,
            player_hand,
            dealer_hand
        )

        # 結果画面はサーバーのニックネームを優先表示
        player_name = None
        if interaction.guild is not None:
            member = interaction.guild.get_member(interaction.user.id)
            if member is not None:
                player_name = member.display_name
        if not player_name:
            player_name = getattr(
                interaction.user,
                "display_name",
                interaction.user.name
            )

        result_block = (
            f"プレイヤー　{player_name}\n\n"
            f"掛け金　{bet:,} G\n\n"
            f"ディーラー\n"
            f"{format_hand(dealer_hand)}\n"
            f"合計　{dealer_score}点\n\n"
            f"プレイヤー\n"
            f"{format_hand(player_hand)}\n"
            f"合計　{player_score}点\n\n"
            f"{result_message}\n\n"
            f"{RESULT_DISPLAY_SECONDS}秒後に次のゲームを開始できます。"
        )

        view = BlackjackPanelView(
            self,
            int(table["OWNER_ID"]),
            "result",
            int(table["ID"]),
            game_id,
            panel_text=result_block,
            accent_color=accent
        )

        await self.edit_game_message(
            interaction,
            view
        )

        table_id = int(table["ID"])

        old_task = self.result_tasks.get(table_id)

        if old_task and not old_task.done():
            old_task.cancel()

        task = asyncio.create_task(
            self.return_to_waiting_after_result(
                interaction,
                table_id,
                game_id
            ),
            name=f"blackjack-result-return-{table_id}-{game_id}"
        )

        self.result_tasks[table_id] = task

    # -----------------------------------------------------
    # 結果画面から待機画面へ戻す
    # -----------------------------------------------------

    async def return_to_waiting_after_result(
        self,
        interaction,
        table_id,
        game_id
    ):
        current_task = asyncio.current_task()

        try:
            await asyncio.sleep(
                RESULT_DISPLAY_SECONDS
            )

            async with self.get_lock(table_id):

                table = await asyncio.to_thread(
                    get_table,
                    table_id
                )

                if table is None:
                    try:
                        await interaction.edit_original_response(
                            view=create_closed_panel(
                                "この台は停止しています。"
                            )
                        )

                    except discord.HTTPException:
                        pass

                    return

                player = self.bot.get_user(
                    int(table["OWNER_ID"])
                )

                player_name = (
                    getattr(player, "display_name", None)
                    or getattr(player, "name", None)
                    or f"<@{int(table['OWNER_ID'])}>"
                )

                view = BlackjackPanelView(
                    self,
                    int(table["OWNER_ID"]),
                    "waiting",
                    table_id,
                    panel_text=self.create_waiting_text(
                        int(table["BET"]),
                        player_name
                    ),
                    action_text="プレイを押してゲームスタート",
                    separator_before_action=True,
                    accent_color=COLOR_NORMAL
                )

                await self.edit_game_message(
                    interaction,
                    view
                )

        except asyncio.CancelledError:
            raise

        except discord.NotFound:
            logger.info(
                "結果画面の復帰先メッセージがありません。台ID=%s",
                table_id
            )

        except discord.HTTPException:
            logger.exception(
                "準備画面への復帰に失敗。台ID=%s",
                table_id
            )

        except Exception:
            logger.exception(
                "結果画面の復帰処理でエラー。台ID=%s",
                table_id
            )

        finally:
            self.last_action_at.pop(
                game_id,
                None
            )

            if self.result_tasks.get(table_id) is current_task:
                self.result_tasks.pop(
                    table_id,
                    None
                )

    # =====================================================
    # メッセージ・チャンネル削除検知
    # =====================================================

    async def safely_remove_table(
        self,
        table_id,
        reason
    ):
        table_id = int(table_id)

        async with self.get_lock(table_id):

            table = await asyncio.to_thread(
                get_table,
                table_id
            )

            if table is None:
                return True

            active = await asyncio.to_thread(
                get_active_game,
                table_id
            )

            if active:
                game_id = int(active["ID"])

                try:
                    amount = await asyncio.to_thread(
                        refund_interrupted_game,
                        active,
                        f"blackjack-{reason}-refund-{game_id}"
                    )

                    logger.info(
                        "台撤去時返金。理由=%s 台=%s ゲーム=%s 金額=%s",
                        reason,
                        table_id,
                        game_id,
                        amount
                    )

                except Exception:
                    logger.exception(
                        "台撤去時の返金に失敗"
                    )

                    return False

            await asyncio.to_thread(
                delete_table,
                table_id
            )

            return True

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        try:
            table = await asyncio.to_thread(
                get_table_by_message,
                int(payload.message_id)
            )

            if table is None:
                return

            if (
                payload.guild_id is not None
                and int(table["GUILD_ID"]) != int(payload.guild_id)
            ):
                return

            await self.safely_remove_table(
                int(table["ID"]),
                "message-delete"
            )

        except Exception:
            logger.exception(
                "台メッセージ削除時の処理に失敗"
            )

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        try:
            for message_id in payload.message_ids:

                table = await asyncio.to_thread(
                    get_table_by_message,
                    int(message_id)
                )

                if table is None:
                    continue

                if (
                    payload.guild_id is not None
                    and int(table["GUILD_ID"]) != int(payload.guild_id)
                ):
                    continue

                await self.safely_remove_table(
                    int(table["ID"]),
                    "bulk-message-delete"
                )

        except Exception:
            logger.exception(
                "台メッセージ一括削除時の処理に失敗"
            )

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        try:
            tables = await asyncio.to_thread(
                get_tables_by_channel,
                int(channel.id)
            )

            for table in tables:
                await self.safely_remove_table(
                    int(table["ID"]),
                    "channel-delete"
                )

        except Exception:
            logger.exception(
                "チャンネル削除時の処理に失敗"
            )

    # =========================================================
# Extension Setup
# =========================================================

async def setup(bot):
    await bot.add_cog(
        Blackjack(bot)
    )