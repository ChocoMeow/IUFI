import asyncio
import discord
import events
import functions as func


def _tier_emoji(tier: str) -> str:
    return (func.settings.TIERS_BASE.get(tier) or ["🎲"])[0]


def _potion_emoji(potion_type: str) -> str:
    return (func.settings.POTIONS_BASE.get(potion_type) or {}).get("emoji", "🧪")


class HolidayGiftBoxDropView(discord.ui.View):
    def __init__(self, timeout: float | None = 70) -> None:
        super().__init__(timeout=timeout)
        self.claimed: bool = False
        self._lock: asyncio.Lock = asyncio.Lock()
        self.message: discord.Message | None = None

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                content = "This Holiday Gift Box has been claimed!" if self.claimed else "This Holiday Gift Box has expired."
                await self.message.edit(content=content, view=self)
            except discord.HTTPException:
                pass

    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="🎁 Holiday Gift Box Drop!",
            description=(
                "A festive **Holiday Gift Box** appeared!\n"
                "Be the first to unwrap it get the present inside!"
            ),
            color=discord.Color.red(),
        )
        return embed

    @discord.ui.button(label="Unwrap Gift Box", emoji="🎁", style=discord.ButtonStyle.green)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        async with self._lock:
            if self.claimed:
                await self.on_timeout()
                self.stop()
                return await interaction.followup.send(
                    "This Holiday Gift Box has already been unwrapped!",
                    ephemeral=True,
                )

            self.claimed = True
            rewards = events.roll_gift_box_rewards()
            candies = rewards["candies"]
            roll_tier = rewards["roll_tier"]
            potion_type = rewards["potion_type"]
            potion_level = rewards["potion_level"]

            await func.get_user(interaction.user.id)
            await func.update_user(
                interaction.user.id,
                {
                    "$inc": {
                        "candies": candies,
                        f"roll.{roll_tier}": 1,
                        f"potions.{potion_type}_{potion_level}": 1,
                    }
                },
            )

            func.logger.info(
                f"User {interaction.user.name}({interaction.user.id}) claimed a Holiday Gift Box: "
                f"{candies} candies, 1 {roll_tier} roll, 1 {potion_type}_{potion_level} potion."
            )

            embed = discord.Embed(
                title="🎄 Holiday Gift Box Unwrapped!",
                description=(
                    f"{interaction.user.mention} unwrapped the Holiday Gift Box and received:\n"
                    f"• {func.currency_emoji()} **`{candies}` {func.currency_name('Starcandies').title()}**\n"
                    f"• {_tier_emoji(roll_tier)} **`1` {roll_tier.title()} Roll**\n"
                    f"• {_potion_emoji(potion_type)} **`1` {potion_type.title()} {potion_level.upper()} Potion**"
                ),
                color=discord.Color.green(),
            )

            await self.on_timeout()
            self.stop()
            await interaction.followup.send(embed=embed)


class GiantSnowmanDropView(discord.ui.View):
    def __init__(self, required_players: int = 5, timeout: float | None = 90) -> None:
        super().__init__(timeout=timeout)
        self.required_players: int = max(1, int(required_players))
        self.participants: list[discord.User | discord.Member] = []
        self.participant_ids: set[int] = set()
        self.melted: bool = False
        self._lock: asyncio.Lock = asyncio.Lock()
        self.message: discord.Message | None = None
        self._update_button_label()

    def _update_button_label(self) -> None:
        self.melt_button.label = f"Melt Snowman! ({len(self.participants)}/{self.required_players})"

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.message and not self.melted:
            try:
                await self.message.edit(
                    content="❄️ **The Giant Snowman froze solid and can't be melted now!**",
                    view=self,
                )
            except discord.HTTPException:
                pass

    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="☃️ Giant Snowman Appeared!",
            description=(
                f"A **Giant Snowman** is blocking the channel!\n"
                f"**`{self.required_players}` different members** must team up and click **Melt Snowman!** before it freezes solid.\n\n"
                f"**Rewards per melter:**\n"
                f"• 🎫 `50` Battle Pass XP\n"
                f"• 🎲 `1` Epic or Legendary Roll\n"
                f"• 🧪 `1–2` Luck or Speed Potions (Lv. II–III)"
            ),
            color=discord.Color.blurple(),
        )
        if self.participants:
            embed.add_field(
                name=f"Melters ({len(self.participants)}/{self.required_players})",
                value=", ".join(member.mention for member in self.participants),
                inline=False,
            )
        return embed

    @discord.ui.button(label="Melt Snowman! (0/5)", emoji="🔥", style=discord.ButtonStyle.primary)
    async def melt_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        async with self._lock:
            if self.melted:
                return await interaction.followup.send(
                    "The Giant Snowman has already been melted!",
                    ephemeral=True,
                )

            if interaction.user.id in self.participant_ids:
                return await interaction.followup.send(
                    "You're already helping melt the Giant Snowman! Wait for other members to join.",
                    ephemeral=True,
                )

            self.participant_ids.add(interaction.user.id)
            self.participants.append(interaction.user)
            self._update_button_label()

            if len(self.participants) < self.required_players:
                if self.message:
                    try:
                        await self.message.edit(embed=self.build_embed(), view=self)
                    except discord.HTTPException:
                        pass
                return await interaction.followup.send(
                    f"🔥 You joined the melt! (`{len(self.participants)}/{self.required_players}`)",
                    ephemeral=True,
                )

            # Enough players joined — melt the snowman and grant rewards!
            self.melted = True
            for child in self.children:
                child.disabled = True
            self.stop()

            reward_lines: list[str] = []
            for member in self.participants:
                rewards = events.roll_snowman_rewards()
                bp_xp = rewards["bp_xp"]
                roll_tier = rewards["roll_tier"]
                potion_type = rewards["potion_type"]
                potion_level = rewards["potion_level"]
                potion_count = rewards["potion_count"]

                user_data = await func.get_user(member.id)
                query: dict = {
                    "$inc": {
                        f"roll.{roll_tier}": 1,
                        f"potions.{potion_type}_{potion_level}": potion_count,
                    }
                }
                xp_text = ""
                if func.battlepass_enabled() and bp_xp > 0:
                    query = func.add_battlepass_xp(user_data, bp_xp, query=query)
                    xp_text = f"🎫 `{bp_xp} BP XP` • "

                await func.update_user(member.id, query)
                reward_lines.append(
                    f"{member.mention}: {xp_text}"
                    f"{_tier_emoji(roll_tier)} `1` {roll_tier.title()} Roll • "
                    f"{_potion_emoji(potion_type)} `{potion_count}` {potion_type.title()} {potion_level.upper()}"
                )

            func.logger.info(
                f"Giant Snowman melted by {len(self.participants)} players: "
                f"[{', '.join(str(m.id) for m in self.participants)}]"
            )

            if self.message:
                try:
                    await self.message.edit(
                        content="🔥 **The Giant Snowman has been melted!**",
                        embed=self.build_embed(),
                        view=self,
                    )
                except discord.HTTPException:
                    pass

            summary = discord.Embed(
                title="🔥 Giant Snowman Melted!",
                description="\n".join(reward_lines),
                color=discord.Color.gold(),
            )
            await interaction.followup.send(embed=summary)
