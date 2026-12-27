#-*- coding: utf-8 -*-
"""
ヤニカスbot 経済Bot本体
discord.py 2.x / 2.7 対応

【搭載機能】
・経済システム（所持金・預金・ジェム）
・/balance /ranking /pay /daily
・/bank（預け入れ・引き出し）
・/createmoney /setinitialbalance /setgems
・/help
・/dice サイコロ
・/coin コイントス
・酒場拡張
・丁半拡張
・ブラックジャック拡張
・スロット拡張
・チンチロ拡張
・ハイ＆ロー拡張

全機能で同じ money.db を共有します。
パチンコ機能は搭載しません。
"""

import os
import sys
import time
import random
import sqlite3
import traceback
import threading

from contextlib import contextmanager

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv


# ==================================================
# 設定
# ==================================================

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")

SCRIPT_DIR = os.path.dirname(
    os.path.abspath(__file__)
)

# Bot.py と同じ階層の拡張（tavern / blackjack 等）を最優先で読む
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

RPG_EXTENSION_DIR = os.path.join(
    SCRIPT_DIR,
    "Maruti.py"
)

# Rpg 用。先頭に入れると Maruti.py 内の同名モジュールが tavern 等を隠蔽するため末尾へ
if (
    os.path.isdir(RPG_EXTENSION_DIR)
    and RPG_EXTENSION_DIR not in sys.path
):
    sys.path.append(RPG_EXTENSION_DIR)


# ==================================================
# 経済DB
# ==================================================

SCRIPT_DATABASE = os.path.join(
    SCRIPT_DIR,
    "money.db"
)

WORKING_DATABASE = os.path.abspath(
    "money.db"
)

DATABASE_NAME = os.path.abspath(
    os.getenv("MONEY_DB_PATH")
    or (
        SCRIPT_DATABASE
        if os.path.exists(SCRIPT_DATABASE)
        or not os.path.exists(WORKING_DATABASE)
        else WORKING_DATABASE
    )
)

os.environ["MONEY_DB_PATH"] = DATABASE_NAME

print(f"経済DB: {DATABASE_NAME}", flush=True)

DAILY_AMOUNT = 1000
DAILY_COOLDOWN = 24 * 60 * 60

SYNCED_COMMANDS = False


# ==================================================
# Discord設定
# ==================================================

intents = discord.Intents.default()
intents.members = True
intents.message_content = True   # Privileged Intent（Developer PortalでもONにすること）


# ==================================================
# データベース接続
# ==================================================

@contextmanager
def connect_db():

    db = sqlite3.connect(
        DATABASE_NAME,
        timeout=10
    )

    try:

        db.execute(
            "PRAGMA busy_timeout=10000"
        )

        db.execute(
            "PRAGMA foreign_keys=ON"
        )

        yield db

        if db.in_transaction:
            db.commit()

    except Exception:

        if db.in_transaction:
            db.rollback()

        raise

    finally:

        db.close()


# ==================================================
# データベース初期化
# ==================================================

def setup_database():

    with connect_db() as db:

        db.execute(
            "PRAGMA journal_mode=WAL"
        )

        db.execute("""
            CREATE TABLE IF NOT EXISTS CURRENCIES (
                GUILD_ID INTEGER PRIMARY KEY,
                CURRENCY_NAME TEXT NOT NULL DEFAULT 'G',
                INITIAL_BALANCE INTEGER NOT NULL DEFAULT 0
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS WALLETS (
                GUILD_ID INTEGER NOT NULL,
                USER_ID INTEGER NOT NULL,
                BALANCE INTEGER NOT NULL DEFAULT 0,
                BANK_BALANCE INTEGER NOT NULL DEFAULT 0,
                GEMS INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (GUILD_ID, USER_ID)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS DAILY_CLAIMS (
                GUILD_ID INTEGER NOT NULL,
                USER_ID INTEGER NOT NULL,
                LAST_CLAIM INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (GUILD_ID, USER_ID)
            )
        """)


# ==================================================
# 通貨名
# ==================================================

def currency_name(guild_id):

    with connect_db() as db:

        row = db.execute(
            """
            SELECT CURRENCY_NAME
            FROM CURRENCIES
            WHERE GUILD_ID=?
            """,
            (guild_id,)
        ).fetchone()

    return row[0] if row else "G"


# ==================================================
# ウォレット作成
# ==================================================

def ensure_wallet(db, guild_id, user_id):

    exists = db.execute(
        """
        SELECT 1
        FROM WALLETS
        WHERE GUILD_ID=? AND USER_ID=?
        """,
        (guild_id, user_id)
    ).fetchone()

    if not exists:

        row = db.execute(
            """
            SELECT INITIAL_BALANCE
            FROM CURRENCIES
            WHERE GUILD_ID=?
            """,
            (guild_id,)
        ).fetchone()

        initial = row[0] if row else 0

        db.execute(
            """
            INSERT OR IGNORE INTO WALLETS
            (
                GUILD_ID,
                USER_ID,
                BALANCE,
                BANK_BALANCE,
                GEMS
            )
            VALUES (?, ?, ?, 0, 0)
            """,
            (guild_id, user_id, initial)
        )


# ==================================================
# 残高取得
# ==================================================

def get_wallet(guild_id, user_id):

    with connect_db() as db:

        ensure_wallet(
            db,
            guild_id,
            user_id
        )

        return db.execute(
            """
            SELECT BALANCE, BANK_BALANCE, GEMS
            FROM WALLETS
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (guild_id, user_id)
        ).fetchone()


# ==================================================
# 通貨表示
# ==================================================

def money(amount, guild_id):

    return f"{amount} {currency_name(guild_id)}"


# ==================================================
# Embed
# ==================================================

def tile_embed(title, color=None):

    return discord.Embed(
        title=title,
        color=color or discord.Color.blurple()
    )


# ==================================================
# Components V2 共通表示
# ==================================================

def build_v2_view(*, content=None, embed=None):
    """通常メッセージ/Embedの内容をComponents V2のLayoutViewへ変換する。"""
    if not hasattr(discord.ui, "LayoutView"):
        raise RuntimeError(
            "Components V2には discord.py 2.6以上が必要です。"
            " pip install -U discord.py を実行してください。"
        )

    container = discord.ui.Container()

    if embed is not None:
        if embed.title:
            container.add_item(discord.ui.TextDisplay(f"## {embed.title}"))
        if embed.description:
            if embed.title == "💰 資産明細":
                container.add_item(discord.ui.TextDisplay(embed.description))
                container.add_item(discord.ui.Separator())
            else:
                container.add_item(discord.ui.TextDisplay(embed.description))
        for field in embed.fields:
            container.add_item(
                discord.ui.TextDisplay(f"**{field.name}**\n{field.value}")
            )
        if embed.footer and embed.footer.text:
            container.add_item(
                discord.ui.TextDisplay(f"-# {embed.footer.text}")
            )
    if content:
        container.add_item(discord.ui.TextDisplay(str(content)))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


async def send_v2_response(
    interaction: discord.Interaction, content=None, *, embed=None, ephemeral=False
):
    """未応答のInteractionへComponents V2で返信する。"""
    return await interaction.response.send_message(
        view=build_v2_view(content=content, embed=embed),
        ephemeral=ephemeral,
    )


async def send_v2_followup(
    interaction: discord.Interaction, content=None, *, embed=None, ephemeral=False
):
    """応答済みInteractionへComponents V2で追加返信する。"""
    return await interaction.followup.send(
        view=build_v2_view(content=content, embed=embed),
        ephemeral=ephemeral,
    )


# ==================================================
# サーバー内限定チェック
# ==================================================

async def guild_only(interaction):

    if interaction.guild is None:

        try:
            if interaction.response.is_done():
                await send_v2_followup(interaction, 
                    "このコマンドはサーバー内で使ってください。",
                    ephemeral=True,
                )
            else:
                await send_v2_response(interaction, 
                    "このコマンドはサーバー内で使ってください。",
                    ephemeral=True,
                )
        except discord.HTTPException:
            pass

        return False

    return True



async def ensure_deferred(
    interaction: discord.Interaction,
    *,
    ephemeral: bool = True,
    thinking: bool = False,
) -> bool:
    """3秒制限対策。未応答なら defer。既に応答済みなら True。失効時は False。"""
    if interaction.response.is_done():
        return True
    try:
        await interaction.response.defer(
            ephemeral=ephemeral,
            thinking=thinking,
        )
        return True
    except discord.NotFound:
        # 10062: 既に失効
        return False
    except discord.HTTPException:
        return False


async def reply(
    interaction: discord.Interaction,
    *,
    content: str | None = None,
    embed: discord.Embed | None = None,
    ephemeral: bool = True,
):
    """defer 済みなら followup、未応答なら response。常にComponents V2。"""
    try:
        if interaction.response.is_done():
            await send_v2_followup(
                interaction, content, embed=embed, ephemeral=ephemeral
            )
        else:
            await send_v2_response(
                interaction, content, embed=embed, ephemeral=ephemeral
            )
    except discord.NotFound:
        pass
    except discord.HTTPException:
        pass



# ==================================================
# Bot本体
# ==================================================

class MainBot(commands.Bot):

    async def setup_hook(self):

        print(
            "========== setup_hook 開始 ==========",
            flush=True
        )

        # ------------------------------------------
        # データベース初期化
        # ------------------------------------------

        try:

            print(
                "[起動] 経済データベース初期化開始",
                flush=True
            )

            setup_database()

            print(
                "[起動] 経済データベース初期化成功",
                flush=True
            )

        except Exception:

            print(
                "[起動] 経済データベース初期化失敗",
                flush=True
            )

            traceback.print_exc()

            raise

        # ------------------------------------------
        # レート制限対策パッチ
        # ------------------------------------------

        print(
            "[起動] レート制限対策パッチ読み込み開始",
            flush=True
        )

        try:

            import rate_patch

            rate_patch.install()

            print(
                "[起動] レート制限対策パッチ適用成功",
                flush=True
            )

        except Exception:

            print(
                "[起動] レート制限対策パッチ適用失敗",
                flush=True
            )

            traceback.print_exc()

        # ------------------------------------------
        # 拡張機能読み込み
        # ------------------------------------------

        extensions = [

            ("tavern", "酒場"),

            ("blackjack", "ブラックジャック"),

            ("chinchiro", "チンチロ"),

            ("Omikuji", "ヤニみくじ"),

            ("slot", "スロット"),

        ]


        print(
            "========== 拡張機能読み込み開始 ==========",
            flush=True
        )

        for extension, display_name in extensions:

            print(
                f"[拡張機能] {display_name} 読み込み開始 "
                f"({extension})",
                flush=True
            )

            try:

                await self.load_extension(
                    extension
                )

                print(
                    f"[拡張機能] {display_name} 読み込み成功",
                    flush=True
                )

            except Exception as error:

                print(
                    f"[拡張機能] {display_name} 読み込み失敗",
                    flush=True
                )

                print(
                    f"[拡張機能] エラー内容: {error!r}",
                    flush=True
                )

                # どのファイルが読まれたかを特定しやすくする
                try:
                    import importlib.util as _ilu
                    _spec = _ilu.find_spec(extension.split(".")[0])
                    print(
                        f"[拡張機能] 解決パス: "
                        f"{getattr(_spec, 'origin', None)!r}",
                        flush=True,
                    )
                except Exception as _e:
                    print(
                        f"[拡張機能] パス特定失敗: {_e!r}",
                        flush=True,
                    )

                traceback.print_exc()

        print(
            "========== 拡張機能読み込み終了 ==========",
            flush=True
        )

        print(
            "========== setup_hook 終了 ==========",
            flush=True
        )


# ==================================================
# Botインスタンス作成
# ==================================================

bot = MainBot(
    command_prefix="!",
    intents=intents
)


# ==================================================
# /dice サイコロ
# ==================================================

@bot.tree.command(
    name="dice",
    description="1～6のサイコロを振る"
)
@app_commands.guild_only()
async def dice(interaction: discord.Interaction):
    faces = {1: "⚀", 2: "⚁", 3: "⚂", 4: "⚃", 5: "⚄", 6: "⚅"}
    result = random.randint(1, 6)
    try:
        await send_v2_response(interaction, 
            f"{faces[result]} **{result}**"
        )
    except discord.HTTPException:
        pass


# ==================================================
# /coin コイントス
# ==================================================

@bot.tree.command(
    name="coin",
    description="コインの表・裏を決める"
)
@app_commands.guild_only()
async def coin(interaction: discord.Interaction):
    result = random.choice(["表", "裏"])
    try:
        await send_v2_response(interaction, f"🪙{result}")
    except discord.HTTPException:
        pass


# ==================================================
# Webダッシュボード
# ==================================================

_web_started = False


def start_web_dashboard():

    global _web_started

    if _web_started:
        return

    _web_started = True

    # rpg_web_dashboard は廃止済み（モジュールが存在しないため無効化）
    return

    def _run():

        try:

            import rpg_web_dashboard as web

            try:

                web.init_tables()

                web.migrate_columns()

            except Exception:

                traceback.print_exc()

            host = os.environ.get(
                "RPG_WEB_HOST",
                "0.0.0.0"
            )

            port = int(
                os.environ.get("PORT")
                or os.environ.get("RPG_WEB_PORT")
                or "8080"
            )

            print(
                f"RPG Web Dashboard 起動: "
                f"http://{host}:{port}",
                flush=True
            )

            print(
                f"DB: {getattr(web, 'DB_PATH', '?')}",
                flush=True
            )

            web.app.run(
                host=host,
                port=port,
                debug=False,
                use_reloader=False,
                threaded=True
            )

        except Exception:

            print(
                "Webダッシュボードの起動に失敗しました。",
                flush=True
            )

            traceback.print_exc()

    thread = threading.Thread(
        target=_run,
        name="rpg-web-dashboard",
        daemon=True
    )

    thread.start()


# ==================================================
# ヘルプ
# ==================================================

@bot.tree.command(
    name="help",
    description="コマンド一覧"
)
async def help_command(
    interaction: discord.Interaction
):

    embed = tile_embed("コマンド一覧")

    embed.description = "\n\n".join([

        "**/balance**\n所持金・預金・ジェム（管理者は他人も可）",

        "**/bank**\n預け入れ・引き出し",

        "**/pay**\nメンバーに送金",

        "**/daily**\nデイリー報酬",

        "**/highlow**\nハイ＆ロー",

        "**/dice**\nサイコロを振る",

        "**/coin**\nコイントス",

        "**/blackjack_table**\nブラックジャック",

        "**/chohan_table**\n丁半ゲーム",

        "**/ranking**\n所持金ランキング（上位10人）",

        "**/createmoney**\n通貨付与（管理者）",

        "**/setgems**\nジェム設定（管理者）",

        "**/setinitialbalance**\n新規初期残高（管理者）",

    ])

    await send_v2_response(interaction, 
        embed=embed,
        ephemeral=True
    )


# ==================================================
# 残高確認
# ==================================================

@bot.tree.command(
    name="balance",
    description="所持金・預金・ジェムを確認（管理者は他人も可）"
)
@app_commands.describe(
    member="確認するメンバー（管理者のみ・省略で自分）"
)
@app_commands.guild_only()
async def balance(
    interaction: discord.Interaction,
    member: discord.Member | None = None,
):

    if interaction.guild is None:
        try:
            await send_v2_response(interaction, 
                "このコマンドはサーバー内で使ってください。",
                ephemeral=True,
            )
        except discord.HTTPException:
            pass
        return

    target = member or interaction.user
    viewing_other = (
        member is not None and member.id != interaction.user.id
    )

    if viewing_other and not interaction.user.guild_permissions.administrator:
        try:
            await send_v2_response(interaction, 
                "他人の残高を見るには管理者権限が必要です。",
                ephemeral=True,
            )
        except discord.HTTPException:
            pass
        return

    # 先に ack してから DB（体感速度優先）
    try:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
    except discord.NotFound:
        return
    except discord.HTTPException:
        return

    wallet, bank_amount, gems = get_wallet(
        interaction.guild.id,
        target.id,
    )
    unit = currency_name(interaction.guild.id)

    if viewing_other:
        body = (
            f"**{target.display_name}**\n\n"
            f"**所持金**\n"
            f"{wallet} {unit}\n\n"
            f"**預金額**\n"
            f"{bank_amount} {unit}\n\n"
            f"**合計**\n"
            f"{wallet + bank_amount} {unit}\n\n"
            f"**💎 ジェム**\n"
            f"{gems} Gem"
        )
    else:
        body = (
            f"**所持金**\n"
            f"{wallet} {unit}\n\n"
            f"**預金額**\n"
            f"{bank_amount} {unit}\n\n"
            f"**💎 ジェム**\n"
            f"{gems} Gem"
        )

    embed = discord.Embed(
        title="💰 資産明細",
        description=body,
        color=discord.Color.blue(),
    )

    try:
        await send_v2_followup(interaction, embed=embed, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.tree.command(
    name="ranking",
    description="所持金ランキング"
)
@app_commands.guild_only()
@app_commands.default_permissions(
    administrator=True
)
async def ranking(
    interaction: discord.Interaction
):

    if not await guild_only(interaction):
        return

    if not interaction.user.guild_permissions.administrator:

        await reply(
            interaction,
            content="このコマンドは管理者のみ実行できます。",
            ephemeral=True,
        )

        return

    if not await ensure_deferred(interaction, ephemeral=True):
        return

    gid = interaction.guild.id

    with connect_db() as db:

        rows = db.execute(
            """
            SELECT USER_ID, BALANCE
            FROM WALLETS
            WHERE GUILD_ID=?
            ORDER BY BALANCE DESC
            LIMIT 10
            """,
            (gid,)
        ).fetchall()

    if not rows:

        await reply(
            interaction,
            content="まだデータがありません。",
            ephemeral=True,
        )

        return

    embed = tile_embed(
        "所持金ランキング",
        discord.Color.gold()
    )

    for index, (user_id, amount) in enumerate(rows, 1):

        medal = {
            1: "🥇",
            2: "🥈",
            3: "🥉"
        }.get(index, f"#{index}")

        member = interaction.guild.get_member(
            user_id
        )

        if member is not None:

            display_name = member.display_name

        else:

            display_name = (
                f"退会済みユーザー ({user_id})"
            )

        embed.add_field(
            name=f"{medal} {display_name}",
            value=money(amount, gid),
            inline=False
        )

    await reply(interaction, embed=embed, ephemeral=True)


# ==================================================
# 管理者：通貨付与
# ==================================================

@bot.tree.command(
    name="createmoney",
    description="鯖内金庫からメンバーに通貨を付与"
)
@app_commands.checks.has_permissions(
    administrator=True
)
@app_commands.describe(
    member="通貨を付与するメンバー",
    amount="付与する金額"
)
@app_commands.guild_only()
async def createmoney(
    interaction: discord.Interaction,
    member: discord.Member,
    amount: app_commands.Range[
        int,
        1,
        1_000_000_000
    ]
):

    if not await guild_only(interaction):
        return

    # 3秒以内に応答できないと interaction が失効する（10062）ため先に defer
    if not interaction.response.is_done():

        try:
            await interaction.response.defer(thinking=True)

        except discord.HTTPException:
            return

    if member.bot:

        await send_v2_followup(interaction, 
            "Botには通貨を付与できません。",
            ephemeral=True
        )

        return

    gid = interaction.guild.id

    try:

        with connect_db() as db:

            db.execute("BEGIN IMMEDIATE")

            db.execute(
                """
                INSERT OR IGNORE INTO CURRENCIES
                (GUILD_ID, CURRENCY_NAME, INITIAL_BALANCE)
                VALUES (?, 'G', 0)
                """,
                (gid,)
            )

            ensure_wallet(
                db,
                gid,
                member.id
            )

            db.execute(
                """
                UPDATE WALLETS
                SET BALANCE=BALANCE+?
                WHERE GUILD_ID=? AND USER_ID=?
                """,
                (
                    amount,
                    gid,
                    member.id
                )
            )

            db.commit()

    except sqlite3.Error as exc:

        print(
            f"createmoney DBエラー: {exc}",
            flush=True
        )

        try:

            await send_v2_followup(interaction, 
                "DBが混み合っているため付与できませんでした。"
                "少し待ってから再実行してください。",
                ephemeral=True
            )

        except discord.HTTPException:
            pass

        return

    try:

        await send_v2_followup(interaction, 
            f"{member.display_name}に {amount} G 付与しました！"
        )

    except discord.HTTPException as exc:

        print(
            f"createmoney 応答失敗: {exc}",
            flush=True
        )


# ==================================================
# 管理者：初期残高設定
# ==================================================

@bot.tree.command(
    name="setinitialbalance",
    description="新規メンバーの初期残高を設定"
)
@app_commands.checks.has_permissions(
    administrator=True
)
@app_commands.describe(
    amount="新しく作成されるウォレットの初期残高"
)
@app_commands.guild_only()
async def setinitialbalance(
    interaction: discord.Interaction,
    amount: app_commands.Range[
        int,
        0,
        1_000_000_000
    ]
):

    if not await guild_only(interaction):
        return

    with connect_db() as db:

        db.execute(
            """
            INSERT INTO CURRENCIES
            (
                GUILD_ID,
                CURRENCY_NAME,
                INITIAL_BALANCE
            )
            VALUES (?, 'G', ?)
            ON CONFLICT(GUILD_ID)
            DO UPDATE SET
                INITIAL_BALANCE=excluded.INITIAL_BALANCE
            """,
            (
                interaction.guild.id,
                amount
            )
        )

    await send_v2_response(interaction, 
        f"新規ウォレットの初期残高を "
        f"{money(amount, interaction.guild.id)} に設定しました。"
        "既存残高は変更されません。",
        ephemeral=True
    )


# ==================================================
# 管理者：ジェム設定
# ==================================================

@bot.tree.command(
    name="setgems",
    description="メンバーのジェムを設定"
)
@app_commands.checks.has_permissions(
    administrator=True
)
@app_commands.describe(
    member="対象メンバー",
    amount="設定するジェム数"
)
@app_commands.guild_only()
async def setgems(
    interaction: discord.Interaction,
    member: discord.Member,
    amount: app_commands.Range[
        int,
        0,
        1_000_000_000
    ]
):

    if not await guild_only(interaction):
        return

    gid = interaction.guild.id

    with connect_db() as db:

        ensure_wallet(
            db,
            gid,
            member.id
        )

        db.execute(
            """
            UPDATE WALLETS
            SET GEMS=?
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (
                amount,
                gid,
                member.id
            )
        )

    await send_v2_response(interaction, 
        f"{member.display_name} のジェムを "
        f"{amount:,} 個に設定しました。",
        ephemeral=True
    )


# ==================================================
# 銀行：預け入れ・引き出し
# ==================================================

@bot.tree.command(
    name="bank",
    description="預け入れ・引き出し"
)
@app_commands.describe(
    operation="預け入れか引き出しを選択",
    amount="金額を入力"
)
@app_commands.choices(
    operation=[
        app_commands.Choice(
            name="預け入れ",
            value="deposit"
        ),
        app_commands.Choice(
            name="引き出し",
            value="withdraw"
        )
    ]
)
@app_commands.guild_only()
async def bank_command(
    interaction: discord.Interaction,
    operation: app_commands.Choice[str],
    amount: app_commands.Range[
        int,
        1,
        1_000_000_000
    ]
):

    await move_money(
        interaction,
        amount,
        operation.value == "deposit"
    )


# ==================================================
# 銀行処理本体
# ==================================================

async def move_money(
    interaction,
    amount,
    deposit_mode
):

    if not await guild_only(interaction):
        return

    if not await ensure_deferred(interaction, ephemeral=True):
        return

    gid = interaction.guild.id
    uid = interaction.user.id

    with connect_db() as db:

        db.execute("BEGIN IMMEDIATE")

        ensure_wallet(
            db,
            gid,
            uid
        )

        wallet, bank_amount, _ = db.execute(
            """
            SELECT BALANCE, BANK_BALANCE, GEMS
            FROM WALLETS
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (gid, uid)
        ).fetchone()

        if deposit_mode and wallet < amount:

            db.rollback()

            await reply(
                interaction,
                content="所持金が足りません。",
                ephemeral=True,
            )

            return

        if not deposit_mode and bank_amount < amount:

            db.rollback()

            await reply(
                interaction,
                content="預金残高が足りません。",
                ephemeral=True,
            )

            return

        if deposit_mode:

            wallet -= amount
            bank_amount += amount

        else:

            wallet += amount
            bank_amount -= amount

        db.execute(
            """
            UPDATE WALLETS
            SET BALANCE=?, BANK_BALANCE=?
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (
                wallet,
                bank_amount,
                gid,
                uid
            )
        )

        db.commit()

    if deposit_mode:
        message = f"{amount} G 預金しました！"
    else:
        message = f"{amount} G 引き出しました！"

    await reply(interaction, content=message, ephemeral=True)


# ==================================================
# 送金
# ==================================================

@bot.tree.command(
    name="pay",
    description="メンバーに送金"
)
@app_commands.describe(
    member="送金先",
    amount="送金額"
)
@app_commands.guild_only()
async def pay(
    interaction: discord.Interaction,
    member: discord.Member,
    amount: app_commands.Range[
        int,
        1,
        1_000_000_000
    ]
):

    if not await guild_only(interaction):
        return

    if member.bot or member.id == interaction.user.id:

        await reply(
            interaction,
            content="自分自身やBotには送金できません。",
            ephemeral=True,
        )

        return

    if not await ensure_deferred(interaction, ephemeral=False):
        return

    gid = interaction.guild.id
    sender = interaction.user.id
    receiver = member.id

    with connect_db() as db:

        db.execute("BEGIN IMMEDIATE")

        ensure_wallet(
            db,
            gid,
            sender
        )

        ensure_wallet(
            db,
            gid,
            receiver
        )

        balance_amount = db.execute(
            """
            SELECT BALANCE
            FROM WALLETS
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (gid, sender)
        ).fetchone()[0]

        if balance_amount < amount:

            db.rollback()

            await reply(
                interaction,
                content="所持金が足りません。",
                ephemeral=True,
            )

            return

        db.execute(
            """
            UPDATE WALLETS
            SET BALANCE=BALANCE-?
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (
                amount,
                gid,
                sender
            )
        )

        db.execute(
            """
            UPDATE WALLETS
            SET BALANCE=BALANCE+?
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (
                amount,
                gid,
                receiver
            )
        )

        db.commit()

    await reply(
        interaction,
        content=f"{member.display_name}に {amount} G 送金しました！",
        ephemeral=False,
    )


# ==================================================
# デイリー報酬
# ==================================================

@bot.tree.command(
    name="daily",
    description="24時間ごとの報酬"
)
@app_commands.guild_only()
async def daily(
    interaction: discord.Interaction
):

    if not await guild_only(interaction):
        return

    if not await ensure_deferred(interaction, ephemeral=True):
        return

    gid = interaction.guild.id
    uid = interaction.user.id
    now = int(time.time())

    with connect_db() as db:

        db.execute("BEGIN IMMEDIATE")

        ensure_wallet(
            db,
            gid,
            uid
        )

        row = db.execute(
            """
            SELECT LAST_CLAIM
            FROM DAILY_CLAIMS
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (gid, uid)
        ).fetchone()

        last_claim = row[0] if row else 0

        if now - last_claim < DAILY_COOLDOWN:

            remaining = DAILY_COOLDOWN - (
                now - last_claim
            )

            db.rollback()

            await reply(
                interaction,
                content=(
                    f"次の報酬まで "
                    f"{remaining // 3600}時間 "
                    f"{(remaining % 3600) // 60}分です。"
                ),
                ephemeral=True,
            )

            return

        db.execute(
            """
            INSERT INTO DAILY_CLAIMS
            (
                GUILD_ID,
                USER_ID,
                LAST_CLAIM
            )
            VALUES (?, ?, ?)
            ON CONFLICT(GUILD_ID, USER_ID)
            DO UPDATE SET
                LAST_CLAIM=excluded.LAST_CLAIM
            """,
            (
                gid,
                uid,
                now
            )
        )

        db.execute(
            """
            UPDATE WALLETS
            SET BALANCE=BALANCE+?
            WHERE GUILD_ID=? AND USER_ID=?
            """,
            (
                DAILY_AMOUNT,
                gid,
                uid
            )
        )

        db.commit()

    unit = currency_name(gid)
    embed = discord.Embed(
        title="🎁 デイリーボーナス GET！",
        description=(
            f"今日もログインありがとう！\n"
            f"**{DAILY_AMOUNT:,} {unit}** を受け取りました。"
        ),
        color=discord.Color.gold(),
    )
    embed.add_field(
        name="💰 獲得金額",
        value=f"**{DAILY_AMOUNT:,} {unit}**",
        inline=True,
    )
    embed.add_field(
        name="⏰ 次回受取",
        value="**24時間後**",
        inline=True,
    )
    embed.set_footer(text="毎日忘れずに受け取ろう！")

    await reply(interaction, embed=embed, ephemeral=True)


# ==================================================
# エラー処理
# ==================================================

@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError
):

    if isinstance(error, app_commands.CommandInvokeError):
        error = error.original

    # 失効・二重応答は握りつぶす
    if isinstance(error, discord.NotFound):
        code = getattr(error, "code", None)
        if code == 10062 or "Unknown interaction" in str(error):
            print(
                f"interaction expired (10062): {interaction.command}",
                flush=True,
            )
            return

    if isinstance(error, discord.InteractionResponded):
        return

    # チャンネル変換失敗（存在しない名前・別鯖のチャンネルなど）
    if isinstance(error, app_commands.TransformerError):
        message = (
            "指定したチャンネルを認識できませんでした。\n"
            "・サーバー内のチャンネルを一覧から選んでください\n"
            "・名前を手入力せず、候補から選択してください\n"
            "・VC系コマンドはボイスチャンネルを選んでください"
        )
    elif isinstance(error, app_commands.CheckFailure):
        message = "このコマンドは使えません。"
    elif isinstance(error, app_commands.MissingPermissions):
        message = "管理者のみ使えるコマンドです。"
    elif isinstance(error, app_commands.CommandOnCooldown):
        message = f"クールダウン中です。{error.retry_after:.0f}秒後に再試行してください。"
    else:
        message = (
            "エラーが発生しました。"
            "MWSのログを確認してください。"
        )
        traceback.print_exception(
            type(error),
            error,
            error.__traceback__,
        )

    try:

        if interaction.response.is_done():

            await send_v2_followup(interaction, 
                message,
                ephemeral=True
            )

        else:

            await send_v2_response(interaction, 
                message,
                ephemeral=True
            )

    except Exception:

        pass


# ==================================================
# 起動処理
# ==================================================

@bot.event
async def on_ready():

    global SYNCED_COMMANDS

    print(
        "========== on_ready 開始 ==========",
        flush=True
    )

    setup_database()

    if not SYNCED_COMMANDS:

        try:

            print(
                "===== スラッシュコマンド同期開始 =====",
                flush=True
            )

            registered_commands = (
                bot.tree.get_commands()
            )

            print(
                f"同期対象コマンド数: "
                f"{len(registered_commands)}",
                flush=True
            )

            for command in registered_commands:

                print(
                    f"同期対象: /{command.name}",
                    flush=True
                )

            synced = await bot.tree.sync()

            SYNCED_COMMANDS = True

            print(
                f"スラッシュコマンド同期成功: "
                f"{len(synced)}個",
                flush=True
            )

        except app_commands.CommandSyncFailure as error:

            print(
                "===== CommandSyncFailure =====",
                flush=True
            )

            print(
                "エラー:",
                repr(error),
                flush=True
            )

            print(
                "エラー属性:",
                getattr(error, "__dict__", {}),
                flush=True
            )

            print(
                "API詳細:",
                getattr(error, "errors", None),
                flush=True
            )

            print(
                "原因:",
                repr(error.__cause__),
                flush=True
            )

            cause = error.__cause__

            if cause is not None:

                print(
                    "原因の属性:",
                    getattr(cause, "__dict__", {}),
                    flush=True
                )

                print(
                    "原因の本文:",
                    getattr(cause, "text", None),
                    flush=True
                )

                print(
                    "原因のステータス:",
                    getattr(cause, "status", None),
                    flush=True
                )

                print(
                    "原因のコード:",
                    getattr(cause, "code", None),
                    flush=True
                )

            for command in getattr(
                error,
                "commands",
                []
            ):

                print(
                    "失敗対象候補: /"
                    f"{getattr(command, 'name', '不明')}",
                    flush=True
                )

            traceback.print_exception(
                type(error),
                error,
                error.__traceback__
            )

        except discord.HTTPException as error:

            print(
                "===== Discord API 同期エラー =====",
                flush=True
            )

            print(
                "エラー:",
                repr(error),
                flush=True
            )

            print(
                "API本文:",
                getattr(error, "text", None),
                flush=True
            )

            print(
                "HTTPステータス:",
                getattr(error, "status", None),
                flush=True
            )

            print(
                "Discordエラーコード:",
                getattr(error, "code", None),
                flush=True
            )

            traceback.print_exc()

        except Exception:

            print(
                "===== コマンド同期中の予期しないエラー =====",
                flush=True
            )

            traceback.print_exc()

    print(
        f"ログイン成功: {bot.user} "
        f"(ID: {bot.user.id})",
        flush=True
    )

    print(
        "========== on_ready 終了 ==========",
        flush=True
    )


# ==================================================
# メイン起動
# ==================================================

if __name__ == "__main__":

    if not TOKEN:

        raise SystemExit(
            "DISCORD_TOKEN が設定されていません。"
            ".env を確認してください。"
        )

    setup_database()

    start_web_dashboard()

    bot.run(TOKEN)