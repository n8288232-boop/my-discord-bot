# -*- coding: utf-8 -*-
"""
Chinchiro Extension
discord.py 2.x

・/throw でチンチロ
・サイコロ3個を使用
・通貨残高は一切変更しない
・経済Botと同じBot内で動作
"""

import random
import discord
from discord import app_commands
from discord.ext import commands

def roll_chinchiro():
    """公平な6面サイコロを3個振って役を判定する。"""

    dice = [random.randint(1, 6) for _ in range(3)]
    a, b, c = sorted(dice)

    if a == b == c == 1:
        return dice, "ピンゾロ", 5, "🌈 ピンゾロ！"

    if a == b == c:
        return dice, "ゾロ目", 3, "ゾロ目！"

    if [a, b, c] == [4, 5, 6]:
        return dice, "シゴロ", 2, "シゴロ！"

    if [a, b, c] == [1, 2, 3]:
        return dice, "ヒフミ", -2, "ヒフミ！ 即負け"

    if a == b:
        return dice, f"{c}の目", 1, f"通常の目：{c}"

    if b == c:
        return dice, f"{a}の目", 1, f"通常の目：{a}"

    return dice, "役無し", -1, "役無し！"

class ChinchiroCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="throw",
        description="サイコロを振ってチンチロの役を判定"
    )
    @app_commands.guild_only()
    async def throw_command(self, interaction: discord.Interaction):

        dice, result_name, multiplier, result_message = roll_chinchiro()

        dice_text = "　│　".join(
            f"**{value}**" for value in dice
        )

        if result_name == "ピンゾロ":
            color = discord.Color.from_rgb(180, 80, 220)
            title = "🌈 ピンゾロ！ 🌈"

        elif result_name == "ゾロ目":
            color = discord.Color.yellow()
            title = "チンチロ"

        elif result_name == "シゴロ":
            color = discord.Color.gold()
            title = "チンチロ"

        elif result_name == "ヒフミ":
            color = discord.Color.blue()
            title = "チンチロ"

        elif result_name == "役無し":
            color = discord.Color.dark_grey()
            title = "チンチロ"

        else:
            color = discord.Color.green()
            title = "チンチロ"

        embed = discord.Embed(
            title=title,
            description=(
                f"**{interaction.user.display_name} の出目**\n\n"
                f"{dice_text}\n\n"
                f"**役：{result_name}**\n"
                f"{result_message}"
            ),
            color=color
        )

        await interaction.response.send_message(embed=embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(ChinchiroCog(bot))