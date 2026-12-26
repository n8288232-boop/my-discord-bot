# -*- coding: utf-8 -*-
"""
HighLow.py
discord.py 2.7 対応

HIGH & LOW - ヤニカスbot拡張
Components V2

・/highlow で台を設置
・Components V2 パネル
・台の所有者のみ操作可能
・掛け金 1～100,000 G
・HIGH / LOW / 払い戻す
・最大7連勝で自動払い戻し
・同じ数字はDRAW（連勝・倍率維持）
・15分操作がない場合は自動精算
・メインBotと同じ money.db を使用
・再起動時は進行中の掛け金を返金
"""

from __future__ import annotations

import os
import random
import sqlite3
import asyncio
import logging

from decimal import Decimal, ROUND_DOWN
from contextlib import contextmanager

import discord
from discord import app_commands
from discord.ext import commands


# ==================================================
# 設定
# ==================================================

MIN_BET = 1
MAX_BET = 100_000

MIN_NUMBER = 1
MAX_NUMBER = 13

MAX_STREAK = 7

VIEW_TIMEOUT = 900
RESULT_WAIT = 5

COLOR_DEFAULT = 0x2B2D31
COLOR_WIN = 0x57F287
COLOR_LOSE = 0xED4245
COLOR_DRAW = 0x5865F2
COLOR_PAYOUT = 0xFEE75C

TITLE = "# 🎴 HIGH & LOW"

logger = logging.getLogger("HighLow")


# ==================================================
# オッズ設定（52枚デッキ基準・還元率約93.2%）
# Aが最小・Kが最大
# ==================================================

# (high_odds, low_odds, high_remain, low_remain)
# 還元率 93.2% 目標（52枚デッキ、同じランクはDRAW）
ODDS = {
    1:  (Decimal("1.02"), None,           48, 0),   # A
    2:  (Decimal("1.10"), Decimal("11.50"), 44, 4),
    3:  (Decimal("1.20"), Decimal("5.75"),  40, 8),
    4:  (Decimal("1.33"), Decimal("3.83"),  36, 12),
    5:  (Decimal("1.49"), Decimal("2.87"),  32, 16),
    6:  (Decimal("1.70"), Decimal("2.30"),  28, 20),
    7:  (Decimal("1.98"), Decimal("1.98"),  24, 24),
    8:  (Decimal("2.30"), Decimal("1.70"),  20, 28),
    9:  (Decimal("2.87"), Decimal("1.49"),  16, 32),
    10: (Decimal("3.83"), Decimal("1.33"),  12, 36),
    11: (Decimal("5.75"), Decimal("1.20"),   8, 40),  # J
    12: (Decimal("11.50"), Decimal("1.10"),  4, 44),  # Q
    13: (None,            Decimal("1.02"),   0, 48),  # K
}


# ==================================================
# データベース設定
# ==================================================

DB_PATH = os.path.abspath(
    os.getenv("MONEY_DB_PATH")
    or os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "money.db"
    )
)


@contextmanager
def connect_db():
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row

    try:
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA foreign_keys=ON")
        yield db
        if db.in_transaction:
            db.commit()
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()


def initialize_database():
    with connect_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS HIGHLOW_SESSIONS (
                GUILD_ID INTEGER NOT NULL,
                USER_ID INTEGER NOT NULL,
                BET INTEGER NOT NULL,
                PRIMARY KEY (GUILD_ID, USER_ID)
            )
        """)


# ==================================================
# 経済関連
# ==================================================

def currency_name(guild_id: int) -> str:
    with connect_db() as db:
        row = db.execute(
            "SELECT CURRENCY_NAME FROM CURRENCIES WHERE GUILD_ID=?",
            (guild_id,)
        ).fetchone()
        if row and row["CURRENCY_NAME"]:
            return str(row["CURRENCY_NAME"])
        return "G"


def money(amount: int, guild_id: int) -> str:
    return f"{amount:,} {currency_name(guild_id)}"


def check_wallet(guild_id: int, user_id: int):
    with connect_db() as db:
        row = db.execute(
            "SELECT BALANCE FROM WALLETS WHERE GUILD_ID=? AND USER_ID=?",
            (guild_id, user_id)
        ).fetchone()
        if row is None:
            return None
        return int(row["BALANCE"])


def has_active_session(guild_id: int, user_id: int) -> bool:
    with connect_db() as db:
        row = db.execute(
            "SELECT 1 FROM HIGHLOW_SESSIONS WHERE GUILD_ID=? AND USER_ID=?",
            (guild_id, user_id)
        ).fetchone()
        return row is not None


def start_game_db(guild_id: int, user_id: int, bet: int):
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")

        active = db.execute(
            "SELECT 1 FROM HIGHLOW_SESSIONS WHERE GUILD_ID=? AND USER_ID=?",
            (guild_id, user_id)
        ).fetchone()
        if active:
            db.rollback()
            return False, "active"

        wallet = db.execute(
            "SELECT BALANCE FROM WALLETS WHERE GUILD_ID=? AND USER_ID=?",
            (guild_id, user_id)
        ).fetchone()
        if wallet is None:
            db.rollback()
            return False, "wallet"

        balance = int(wallet["BALANCE"])
        if balance < bet:
            db.rollback()
            return False, "balance"

        cur = db.execute(
            """
            UPDATE WALLETS
            SET BALANCE = BALANCE - ?
            WHERE GUILD_ID=? AND USER_ID=? AND BALANCE >= ?
            """,
            (bet, guild_id, user_id, bet)
        )
        if cur.rowcount != 1:
            db.rollback()
            return False, "balance"

        db.execute(
            "INSERT INTO HIGHLOW_SESSIONS (GUILD_ID, USER_ID, BET) VALUES (?, ?, ?)",
            (guild_id, user_id, bet)
        )
        db.commit()
        return True, balance - bet


def finish_game_db(guild_id: int, user_id: int, payout: int) -> bool:
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")

        session = db.execute(
            "SELECT BET FROM HIGHLOW_SESSIONS WHERE GUILD_ID=? AND USER_ID=?",
            (guild_id, user_id)
        ).fetchone()
        if session is None:
            db.rollback()
            return False

        if payout < 0:
            db.rollback()
            raise ValueError("Invalid payout")

        if payout > 0:
            cur = db.execute(
                "UPDATE WALLETS SET BALANCE = BALANCE + ? WHERE GUILD_ID=? AND USER_ID=?",
                (payout, guild_id, user_id)
            )
            if cur.rowcount != 1:
                db.rollback()
                raise RuntimeError("Wallet not found")

        db.execute(
            "DELETE FROM HIGHLOW_SESSIONS WHERE GUILD_ID=? AND USER_ID=?",
            (guild_id, user_id)
        )
        db.commit()
        return True


def recover_sessions():
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        sessions = db.execute(
            "SELECT GUILD_ID, USER_ID, BET FROM HIGHLOW_SESSIONS"
        ).fetchall()

        for session in sessions:
            cur = db.execute(
                "UPDATE WALLETS SET BALANCE = BALANCE + ? WHERE GUILD_ID=? AND USER_ID=?",
                (session["BET"], session["GUILD_ID"], session["USER_ID"])
            )
            if cur.rowcount != 1:
                raise RuntimeError("返金先のウォレットが見つかりません")

        db.execute("DELETE FROM HIGHLOW_SESSIONS")
        db.commit()

        if sessions:
            logger.info("HIGHLOW 再起動返金: %s件", len(sessions))


# ==================================================
# カード・倍率
# ==================================================

def number_name(number: int) -> str:
    return {1: "A", 11: "J", 12: "Q", 13: "K"}.get(number, str(number))


def card_suit(number: int) -> str:
    suits = ["♠️", "♥️", "♦️", "♣️"]
    return suits[(number - 1) % 4]


def card_text(number: int) -> str:
    """従来の表記: ♣️7"""
    suit = card_suit(number)
    rank = number_name(number)
    return f"{suit}{rank}"


def roll_number() -> int:
    return random.randint(MIN_NUMBER, MAX_NUMBER)


def get_odds(number: int):
    high, low, high_remain, low_remain = ODDS[number]
    return high, low, high_remain, low_remain


def format_odds(odds) -> str:
    if odds is None:
        return "選択不可"
    return f"×{odds:.2f}".rstrip("0").rstrip(".")


def calculate_payout(bet: int, multiplier: Decimal) -> int:
    amount = Decimal(bet) * multiplier
    return int(amount.quantize(Decimal("1"), rounding=ROUND_DOWN))


def format_multiplier(multiplier: Decimal) -> str:
    return f"×{multiplier:.4f}".rstrip("0").rstrip(".")


# ==================================================
# ゲーム表示テキスト
# ==================================================

def start_panel_text(bet: int, owner_name: str) -> str:
    return (
        f"**{owner_name}** の台\n\n"
        f"掛け金　{bet:,} G\n\n"
        "遊び方\n"
        "PLAYで開始\n"
        "現在のカードより大きいか小さいかを予想\n"
        "正解すると倍率が上がります\n"
        "同じ数字はDRAW（連勝・倍率維持）\n"
        "途中払い戻し可能／7連勝で自動払い戻し"
    )


def game_panel_text(game: dict, result_message: str = "") -> str:
    number = game["number"]
    high_odds, low_odds, high_remain, low_remain = get_odds(number)

    high_line = (
        f"HIGH（現在より大きい）：{format_odds(high_odds)}（残り{high_remain}枚）"
        if high_odds is not None
        else "HIGH（現在より大きい）：選択不可"
    )
    low_line = (
        f"LOW（現在より小さい）：{format_odds(low_odds)}（残り{low_remain}枚）"
        if low_odds is not None
        else "LOW（現在より小さい）：選択不可"
    )

    lines = [
        f"連勝　{game['streak']} / {MAX_STREAK}",
        "",
        f"現在倍率　{format_multiplier(game['multiplier'])}",
        "",
        "あなたの手札",
        f"　{card_text(number)}",
        "",
        "次のカードは？",
        high_line,
        low_line,
        "同じ数字を引いた場合は引き分け（賭け金そのままもう一度）",
    ]

    if result_message:
        lines.extend(["", result_message])

    return "\n".join(lines)


def result_panel_text(game: dict, title: str, description: str, payout: int) -> str:
    return (
        f"### {title}\n"
        f"{description}\n\n"
        f"**{game['owner_name']}** の台\n\n"
        f"掛け金　{game['bet']:,} G\n"
        f"連勝　{game['streak']} / {MAX_STREAK}\n"
        f"最終倍率　{format_multiplier(game['multiplier'])}\n\n"
        f"払い戻し　**{payout:,} G**\n\n"
        f"{RESULT_WAIT}秒後に次のゲームを開始できます。"
    )


# ==================================================
# Components V2 パネル
# ==================================================

def make_panel(content: str, color: int, *rows: discord.ui.ActionRow):
    children = [
        discord.ui.TextDisplay(TITLE),
        discord.ui.Separator(),
        discord.ui.TextDisplay(content),
    ]

    if rows:
        children.append(discord.ui.Separator())
        children.extend(rows)

    return discord.ui.Container(
        *children,
        accent_colour=color
    )


# ==================================================
# Dynamic Button
# ==================================================

class HighLowDynamicButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=(
        r"highlow:"
        r"(?P<action>start|high|low|cash):"
        r"(?P<owner_id>[0-9]{1,20}):"
        r"(?P<bet>[0-9]{1,6})"
    )
):
    def __init__(self, action: str, owner_id: int, bet: int):
        self.action = action
        self.owner_id = int(owner_id)
        self.bet = int(bet)

        settings = {
            "start": {
                "label": "🃏 PLAY",
                "style": discord.ButtonStyle.success
            },
            "high": {
                "label": "HIGH",
                "style": discord.ButtonStyle.danger   # 赤
            },
            "low": {
                "label": "LOW",
                "style": discord.ButtonStyle.primary  # 青
            },
            "cash": {
                "label": "💰 払い戻す",
                "style": discord.ButtonStyle.secondary
            }
        }

        config = settings[action]
        button = discord.ui.Button(
            label=config["label"],
            style=config["style"],
            custom_id=f"highlow:{action}:{self.owner_id}:{self.bet}"
        )
        super().__init__(button)

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(
            action=match["action"],
            owner_id=int(match["owner_id"]),
            bet=int(match["bet"])
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.guild is None:
            await interaction.response.send_message(
                "サーバー内で使用してください。",
                ephemeral=True
            )
            return

        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "この台は設置者専用です。",
                ephemeral=True
            )
            return

        cog = interaction.client.get_cog("HighLowCog")
        if cog is None:
            await interaction.response.send_message(
                "ハイロー機能を読み込めませんでした。",
                ephemeral=True
            )
            return

        if self.action == "start":
            await cog.start_game(interaction, self.bet)
        elif self.action in ("high", "low"):
            await cog.guess(interaction, self.action.upper())
        elif self.action == "cash":
            await cog.cash_out(interaction)


# ==================================================
# スタート画面
# ==================================================

class HighLowStartView(discord.ui.LayoutView):
    def __init__(self, bet: int, owner_id: int, owner_name: str):
        super().__init__(timeout=None)

        self.bet = int(bet)
        self.owner_id = int(owner_id)
        self.owner_name = owner_name

        play_button = HighLowDynamicButton("start", self.owner_id, self.bet)

        self.add_item(
            make_panel(
                start_panel_text(self.bet, self.owner_name),
                COLOR_DEFAULT,
                discord.ui.ActionRow(play_button.item)
            )
        )


# ==================================================
# ゲーム画面
# ==================================================

class HighLowGameView(discord.ui.LayoutView):
    def __init__(self, game: dict, result_message: str = "", accent_color: int = COLOR_DEFAULT):
        super().__init__(timeout=None)

        high_odds, low_odds, _, _ = get_odds(game["number"])

        high_button = HighLowDynamicButton("high", game["user_id"], game["bet"]).item
        low_button = HighLowDynamicButton("low", game["user_id"], game["bet"]).item
        cash_button = HighLowDynamicButton("cash", game["user_id"], game["bet"]).item

        high_button.disabled = high_odds is None
        low_button.disabled = low_odds is None
        cash_button.disabled = game["streak"] <= 0

        # ボタンに倍率を表示しない
        high_button.label = "HIGH"
        low_button.label = "LOW"

        # 勝敗後の案内文
        instruction = "下記のボタンを押して予想してください"
        if result_message and "的中" in result_message:
            instruction = "続けますか？それとも今の倍率を確定しますか？"
        elif result_message and "外れ" in result_message:
            instruction = "5秒後にタイトル画面に戻ります！"

        # システム区切り線で結果を囲む
        children = [
            discord.ui.TextDisplay(TITLE),
            discord.ui.Separator(),
            discord.ui.TextDisplay(game_panel_text(game)),  # 結果なしの本文
        ]

        if result_message:
            # 結果メッセージから区切り線テキストを除去
            clean_result = result_message.replace("ーーー\n", "").replace("\nーーー", "").strip()
            children.append(discord.ui.Separator())
            children.append(discord.ui.TextDisplay(clean_result))
            children.append(discord.ui.Separator())

        if instruction:
            children.append(discord.ui.TextDisplay(instruction))

        children.append(discord.ui.Separator())
        children.append(discord.ui.ActionRow(high_button, low_button))
        children.append(discord.ui.ActionRow(cash_button))

        self.add_item(
            discord.ui.Container(
                *children,
                accent_colour=accent_color
            )
        )


# ==================================================
# 結果画面
# ==================================================

class HighLowResultView(discord.ui.LayoutView):
    def __init__(self, game: dict, title: str, description: str, payout: int, color: int):
        super().__init__(timeout=None)

        self.add_item(
            make_panel(
                result_panel_text(game, title, description, payout),
                color
            )
        )


# ==================================================
# Cog
# ==================================================

class HighLowCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.games: dict[int, dict] = {}
        self.locks: dict[int, asyncio.Lock] = {}
        self.timeout_tasks: dict[int, asyncio.Task] = {}

    async def cog_load(self):
        self.bot.add_dynamic_items(HighLowDynamicButton)
        logger.info("HIGHLOW Components V2 読み込み完了")

    def get_lock(self, message_id: int) -> asyncio.Lock:
        if message_id not in self.locks:
            self.locks[message_id] = asyncio.Lock()
        return self.locks[message_id]

    def cancel_timeout(self, message_id: int):
        task = self.timeout_tasks.pop(message_id, None)
        if task and not task.done():
            task.cancel()

    def reset_timeout(self, message_id: int):
        self.cancel_timeout(message_id)
        self.timeout_tasks[message_id] = asyncio.create_task(
            self.timeout_game(message_id)
        )

    async def timeout_game(self, message_id: int):
        try:
            await asyncio.sleep(VIEW_TIMEOUT)
            lock = self.get_lock(message_id)

            async with lock:
                game = self.games.get(message_id)
                if game is None:
                    return

                payout = calculate_payout(game["bet"], game["multiplier"])

                if game["streak"] <= 0:
                    payout = game["bet"]
                    title = "⏰ TIME OUT"
                    description = "操作時間を超過したため、掛け金を返金しました。"
                else:
                    title = "💰 AUTO PAYOUT"
                    description = "操作時間を超過したため、自動で払い戻しました。"

                await self.finish_game(
                    message_id, game, payout, title, description, COLOR_PAYOUT
                )

        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("HIGHLOW タイムアウト処理エラー")
        finally:
            self.timeout_tasks.pop(message_id, None)

    async def finish_game(
        self,
        message_id: int,
        game: dict,
        payout: int,
        title: str,
        description: str,
        color: int
    ):
        success = await asyncio.to_thread(
            finish_game_db,
            game["guild_id"],
            game["user_id"],
            payout
        )
        if not success:
            raise RuntimeError("HIGHLOW session not found")

        self.games.pop(message_id, None)
        self.cancel_timeout(message_id)

        result_view = HighLowResultView(game, title, description, payout, color)

        channel = self.bot.get_channel(game["channel_id"])
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(game["channel_id"])
            except Exception:
                channel = None

        if channel is None:
            return

        try:
            message = await channel.fetch_message(message_id)
            await message.edit(
                content=None,
                embed=None,
                attachments=[],
                view=result_view
            )
            asyncio.create_task(self.return_to_start(message_id, game))
        except Exception:
            logger.exception("HIGHLOW 結果画面更新エラー")

    async def return_to_start(self, message_id: int, game: dict):
        await asyncio.sleep(RESULT_WAIT)

        try:
            channel = self.bot.get_channel(game["channel_id"])
            if channel is None:
                channel = await self.bot.fetch_channel(game["channel_id"])

            message = await channel.fetch_message(message_id)
            await message.edit(
                content=None,
                embed=None,
                attachments=[],
                view=HighLowStartView(
                    game["bet"],
                    game["user_id"],
                    game["owner_name"]
                )
            )
        except Exception:
            logger.exception("HIGHLOW スタート画面復帰エラー")

    async def start_game(self, interaction: discord.Interaction, bet: int):
        message = interaction.message
        if message is None:
            await interaction.response.send_message(
                "メッセージを取得できませんでした。",
                ephemeral=True
            )
            return

        message_id = message.id
        lock = self.get_lock(message_id)

        if lock.locked():
            await interaction.response.send_message(
                "処理中です。少し待ってください。",
                ephemeral=True
            )
            return

        async with lock:
            if message_id in self.games:
                await interaction.response.send_message(
                    "既にゲームが進行中です。",
                    ephemeral=True
                )
                return

            try:
                await interaction.response.defer()
            except discord.NotFound:
                return

            guild_id = interaction.guild.id
            user_id = interaction.user.id

            try:
                success, value = await asyncio.to_thread(
                    start_game_db, guild_id, user_id, bet
                )
            except Exception:
                logger.exception("HIGHLOW 開始DBエラー")
                await interaction.followup.send(
                    "データベースエラーが発生しました。",
                    ephemeral=True
                )
                return

            if not success:
                messages = {
                    "active": "既にゲームをプレイ中です。",
                    "wallet": "経済データが見つかりません。",
                    "balance": "所持金が不足しています。"
                }
                await interaction.followup.send(
                    messages.get(value, "ゲームを開始できませんでした。"),
                    ephemeral=True
                )
                return

            game = {
                "guild_id": guild_id,
                "user_id": user_id,
                "channel_id": interaction.channel_id,
                "message_id": message_id,
                "bet": bet,
                "number": roll_number(),
                "streak": 0,
                "multiplier": Decimal("1.0"),
                "owner_name": interaction.user.display_name
            }
            self.games[message_id] = game

            try:
                await message.edit(
                    content=None,
                    embed=None,
                    attachments=[],
                    view=HighLowGameView(game)
                )
                self.reset_timeout(message_id)
            except Exception:
                logger.exception("HIGHLOW ゲーム画面更新エラー")
                self.games.pop(message_id, None)
                await asyncio.to_thread(
                    finish_game_db, guild_id, user_id, bet
                )
                await interaction.followup.send(
                    "ゲーム画面の更新に失敗したため、掛け金を返金しました。",
                    ephemeral=True
                )

    async def guess(self, interaction: discord.Interaction, choice: str):
        message = interaction.message
        if message is None:
            await interaction.response.send_message(
                "メッセージを取得できませんでした。",
                ephemeral=True
            )
            return

        message_id = message.id
        lock = self.get_lock(message_id)

        if lock.locked():
            await interaction.response.send_message(
                "処理中です。少し待ってください。",
                ephemeral=True
            )
            return

        async with lock:
            game = self.games.get(message_id)
            if game is None:
                await interaction.response.send_message(
                    "このゲームは終了しています。",
                    ephemeral=True
                )
                return

            try:
                await interaction.response.defer()
            except discord.NotFound:
                return

            old_number = game["number"]
            high_odds, low_odds, _, _ = get_odds(old_number)
            selected_odds = high_odds if choice == "HIGH" else low_odds

            if selected_odds is None:
                await interaction.followup.send(
                    "この予想は選択できません。",
                    ephemeral=True
                )
                return

            next_number = roll_number()

            result_card = card_text(next_number)

            if next_number == old_number:
                # DRAW
                game["number"] = roll_number()
                self.reset_timeout(message_id)
                result_msg = f"ーーー\n出たカード{result_card}、引き分けです（連勝・倍率維持）\nーーー"
                await message.edit(
                    content=None,
                    embed=None,
                    attachments=[],
                    view=HighLowGameView(game, result_msg)
                )
                return

            correct = (
                next_number > old_number
                if choice == "HIGH"
                else next_number < old_number
            )

            if not correct:
                # LOSE：画面遷移せず、枠を赤くする
                result_msg = f"ーーー\n出たカード{result_card}、外れました\nーーー"
                await message.edit(
                    content=None,
                    embed=None,
                    attachments=[],
                    view=HighLowGameView(game, result_msg, accent_color=COLOR_LOSE)
                )
                # 5秒後に掛け金0で終了しタイトルへ戻す
                asyncio.create_task(self._lose_and_return(message_id, game))
                return

            # WIN
            game["streak"] += 1
            game["multiplier"] *= selected_odds

            if game["streak"] >= MAX_STREAK:
                payout = calculate_payout(game["bet"], game["multiplier"])
                description = f"ーーー\n出たカード{result_card}、的中しました🎉\nーーー\n7連勝達成！自動払い戻しです。"
                await self.finish_game(
                    message_id, game, payout,
                    "🏆 7 WIN STREAK!", description, COLOR_PAYOUT
                )
                return

            game["number"] = roll_number()
            self.reset_timeout(message_id)
            result_msg = f"ーーー\n出たカード{result_card}、的中しました🎉\nーーー"
            await message.edit(
                content=None,
                embed=None,
                attachments=[],
                view=HighLowGameView(game, result_msg)
            )

    async def cash_out(self, interaction: discord.Interaction):
        message = interaction.message
        if message is None:
            await interaction.response.send_message(
                "メッセージを取得できませんでした。",
                ephemeral=True
            )
            return

        message_id = message.id
        lock = self.get_lock(message_id)

        if lock.locked():
            await interaction.response.send_message(
                "処理中です。少し待ってください。",
                ephemeral=True
            )
            return

        async with lock:
            game = self.games.get(message_id)
            if game is None:
                await interaction.response.send_message(
                    "このゲームは終了しています。",
                    ephemeral=True
                )
                return

            if game["streak"] <= 0:
                await interaction.response.send_message(
                    "1回以上正解すると払い戻せます。",
                    ephemeral=True
                )
                return

            try:
                await interaction.response.defer()
            except discord.NotFound:
                return

            payout = calculate_payout(game["bet"], game["multiplier"])
            description = (
                f"連勝数：{game['streak']}\n"
                "払い戻しが完了しました。"
            )
            await self.finish_game(
                message_id, game, payout,
                "💰 CASH OUT", description, COLOR_PAYOUT
            )

    async def _lose_and_return(self, message_id: int, game: dict):
        await asyncio.sleep(RESULT_WAIT)
        # 掛け金0で精算（画面遷移なし）
        success = await asyncio.to_thread(
            finish_game_db, game["guild_id"], game["user_id"], 0
        )
        if success:
            self.games.pop(message_id, None)
            self.cancel_timeout(message_id)
            # タイトル画面へ戻す
            try:
                channel = self.bot.get_channel(game["channel_id"])
                if channel is None:
                    channel = await self.bot.fetch_channel(game["channel_id"])
                message = await channel.fetch_message(message_id)
                await message.edit(
                    content=None,
                    embed=None,
                    attachments=[],
                    view=HighLowStartView(game["bet"], game["user_id"], game["owner_name"])
                )
            except Exception:
                logger.exception("HIGHLOW 敗北後のタイトル復帰エラー")

    @app_commands.command(
        name="highlow",
        description="ハイ＆ローで勝負！7連勝を目指そう！"
    )
    @app_commands.describe(bet="賭け金（1～100,000 G）")
    @app_commands.guild_only()
    async def highlow(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET, MAX_BET]
    ):
        guild_id = interaction.guild.id
        user_id = interaction.user.id

        try:
            active = await asyncio.to_thread(
                has_active_session, guild_id, user_id
            )
            balance = await asyncio.to_thread(
                check_wallet, guild_id, user_id
            )
        except Exception:
            logger.exception("HIGHLOW ウォレット確認エラー")
            await interaction.response.send_message(
                "データベースエラーが発生しました。",
                ephemeral=True
            )
            return

        if active:
            await interaction.response.send_message(
                "既にハイ＆ローをプレイ中です。",
                ephemeral=True
            )
            return

        if balance is None:
            await interaction.response.send_message(
                "経済データが見つかりません。",
                ephemeral=True
            )
            return

        if balance < bet:
            await interaction.response.send_message(
                "所持金が不足しています。",
                ephemeral=True
            )
            return

        await interaction.response.send_message(
            view=HighLowStartView(
                bet,
                user_id,
                interaction.user.display_name
            )
        )


# ==================================================
# Extension Setup
# ==================================================

async def setup(bot: commands.Bot):
    initialize_database()
    await asyncio.to_thread(recover_sessions)
    await bot.add_cog(HighLowCog(bot))
    logger.info(
        "HIGHLOW 読み込み完了。DB: %s",
        DB_PATH
    )
