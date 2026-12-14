import asyncio
import json
import os
import random
import time
from typing import Any

import discord
import events
import functions as func
import iufi
from discord import app_commands
from discord.ext import commands
from views import ConfirmView

SECRET_SANTA_STATE_FILE = os.path.join(func.ROOT_DIR, "secret_santa_state.json")
_SECRET_SANTA_LOCK = asyncio.Lock()


def _default_state() -> dict[str, Any]:
    cfg = events.xmas_secret_santa_settings()
    return {
        "season": str(cfg.get("season") or "2026"),
        "revealed": False,
        "revealed_at": None,
        "entries": {},
        "results": {},
    }


def load_secret_santa_state() -> dict[str, Any]:
    try:
        with open(SECRET_SANTA_STATE_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, dict):
            return _default_state()
    except FileNotFoundError:
        return _default_state()
    except (OSError, json.JSONDecodeError) as error:
        func.logger.warning(f"Unable to read {SECRET_SANTA_STATE_FILE}: {error}")
        return _default_state()

    state = _default_state()
    state.update(data)
    if not isinstance(state.get("entries"), dict):
        state["entries"] = {}
    if not isinstance(state.get("results"), dict):
        state["results"] = {}
    return state


def save_secret_santa_state(state: dict[str, Any]) -> None:
    tmp_path = f"{SECRET_SANTA_STATE_FILE}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as file:
            json.dump(state, file, indent=4)
        os.replace(tmp_path, SECRET_SANTA_STATE_FILE)
    except OSError as error:
        func.logger.warning(f"Unable to write {SECRET_SANTA_STATE_FILE}: {error}")


def _sattolo_derangement(items: list[str]) -> list[str]:
    """Uniformly random single-cycle permutation (guaranteed derangement for len >= 2)."""
    result = list(items)
    for i in range(len(result) - 1, 0, -1):
        j = random.randrange(i)
        result[i], result[j] = result[j], result[i]
    return result


async def run_secret_santa_reveal(bot: commands.Bot, *, force: bool = False) -> dict[str, Any]:
    """Runs the Secret Santa reveal, transferring escrowed cards and DMing participants."""
    async with _SECRET_SANTA_LOCK:
        state = load_secret_santa_state()
        if state.get("revealed"):
            return {"status": "already_revealed", "count": len(state.get("entries", {}))}

        if not force and not events.xmas_secret_santa_reveal_due():
            return {"status": "not_due", "count": len(state.get("entries", {}))}

        entries: dict[str, dict[str, Any]] = state.get("entries") or {}
        if not entries:
            state["revealed"] = True
            state["revealed_at"] = time.time()
            save_secret_santa_state(state)
            return {"status": "empty", "count": 0}

        cfg = events.xmas_secret_santa_settings()
        bonus_caps: dict[str, int] = {
            str(k).lower(): max(0, int(v))
            for k, v in (cfg.get("hidden_bonus_rolls") or {"mystic": 3, "celestial": 3}).items()
        }

        participant_ids = list(entries.keys())

        # Determine hidden bonus roll winners (silent grant; capped globally per tier).
        bonus_winners: dict[str, str] = {}
        for tier, cap in bonus_caps.items():
            if cap <= 0:
                continue
            eligible = [uid for uid, entry in entries.items() if str(entry.get("tier", "")).lower() == tier]
            if not eligible:
                continue
            chosen = eligible if len(eligible) <= cap else random.sample(eligible, cap)
            for uid in chosen:
                bonus_winners[uid] = tier

        if len(participant_ids) == 1:
            # Only 1 participant: return their card back to them.
            recipients = list(participant_ids)
        else:
            recipients = _sattolo_derangement(participant_ids)

        results: dict[str, dict[str, Any]] = {}
        dm_sent_count = 0
        dm_failed_count = 0

        for giver_id_str, recipient_id_str in zip(participant_ids, recipients):
            entry = entries[giver_id_str]
            card_id = entry["card_id"]
            note = entry.get("message") or ""
            recipient_id = int(recipient_id_str)

            card = iufi.CardPool.get_card(card_id)
            if card:
                card.change_owner(recipient_id)
                await func.update_card(card.id, {"$set": {"owner_id": recipient_id, "locked": False}})
                await func.get_user(recipient_id)
                await func.update_user(recipient_id, {"$push": {"cards": card.id}})

            # Grant silent hidden bonus roll to the depositor if selected.
            giver_bonus_tier = bonus_winners.get(giver_id_str)
            if giver_bonus_tier:
                giver_id = int(giver_id_str)
                await func.get_user(giver_id)
                await func.update_user(giver_id, {"$inc": {f"roll.{giver_bonus_tier}": 1}})
                func.logger.info(
                    f"Secret Santa hidden bonus roll granted silently: user {giver_id} received 1 {giver_bonus_tier} roll."
                )

            dm_sent = False
            try:
                user = bot.get_user(recipient_id) or await bot.fetch_user(recipient_id)
                giver_id = int(giver_id_str)
                try:
                    giver = bot.get_user(giver_id) or await bot.fetch_user(giver_id)
                    giver_label = f"{giver.display_name} (<@{giver_id}>)"
                except (discord.NotFound, discord.HTTPException):
                    giver_label = f"<@{giver_id}>"

                embed = discord.Embed(
                    title="🎅 Secret Santa Gift Reveal!",
                    color=discord.Color.red(),
                )
                if len(participant_ids) == 1:
                    embed.description = (
                        "You were the only participant in Secret Santa this year, so your card has been returned to you!"
                    )
                else:
                    desc_lines = [
                        f"Merry Christmas! **{giver_label}** was your Secret Santa and sent you a photocard!",
                    ]
                    if note:
                        desc_lines.append(f"\n💌 **Holiday Note:**\n```{note}```")
                    embed.description = "\n".join(desc_lines)

                files: list[discord.File] = []
                if card:
                    embed.add_field(
                        name="Your Gift",
                        value=(
                            f"```{card.display_id}\n"
                            f"{card.display_tag}\n"
                            f"{card.display_frame}\n"
                            f"{card.tier[0]} {card.tier[1].capitalize()}\n"
                            f"{card.display_stars}```"
                        ),
                        inline=False,
                    )
                    image_bytes, image_format = await card.image_bytes(), card.format
                    embed.set_image(url=f"attachment://image.{image_format}")
                    files.append(discord.File(image_bytes, filename=f"image.{image_format}"))

                await user.send(embed=embed, files=files)
                dm_sent = True
                dm_sent_count += 1
            except (discord.Forbidden, discord.HTTPException, discord.NotFound):
                dm_failed_count += 1

            results[recipient_id_str] = {
                "from_user_id": giver_id_str,
                "card_id": card_id,
                "message": note,
                "dm_sent": dm_sent,
            }

        state["revealed"] = True
        state["revealed_at"] = time.time()
        state["results"] = results
        save_secret_santa_state(state)

        func.logger.info(
            f"Secret Santa revealed for {len(participant_ids)} participants "
            f"(DMs sent: {dm_sent_count}, failed: {dm_failed_count}, hidden bonus rolls: {len(bonus_winners)})."
        )
        return {
            "status": "revealed",
            "count": len(participant_ids),
            "dm_sent": dm_sent_count,
            "dm_failed": dm_failed_count,
            "bonus_rolls": len(bonus_winners),
        }


async def reset_secret_santa_state(bot: commands.Bot, *, return_cards: bool = True) -> dict[str, Any]:
    """Resets Secret Santa state for testing, optionally returning bot-escrowed cards to depositors."""
    async with _SECRET_SANTA_LOCK:
        state = load_secret_santa_state()
        returned = 0

        if return_cards and bot.user:
            for user_id_str, entry in (state.get("entries") or {}).items():
                card_id = entry.get("card_id")
                if not card_id:
                    continue
                card = iufi.CardPool.get_card(card_id)
                if card and card.owner_id == bot.user.id:
                    uid = int(user_id_str)
                    card.change_owner(uid)
                    await func.update_card(card.id, {"$set": {"owner_id": uid, "locked": False}})
                    await func.get_user(uid)
                    await func.update_user(uid, {"$push": {"cards": card.id}})
                    returned += 1

        fresh = _default_state()
        save_secret_santa_state(fresh)
        return {"returned_cards": returned}


class SecretSantaNoteModal(discord.ui.Modal):
    def __init__(self, current_note: str, max_len: int = 30) -> None:
        super().__init__(title="Secret Santa Holiday Note")
        self.max_len = max_len
        self.note_input = discord.ui.TextInput(
            label=f"Holiday Note (max {max_len} chars, blank to clear)",
            style=discord.TextStyle.short,
            default=current_note,
            max_length=max_len,
            required=False,
            placeholder="Merry Christmas!",
        )
        self.add_item(self.note_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        user_key = str(interaction.user.id)
        raw = str(self.note_input.value or "").strip()
        clean_note = func.clean_text(raw).strip() if raw else ""
        if len(clean_note) > self.max_len:
            return await interaction.response.send_message(
                f"Please shorten your holiday note (max `{self.max_len}` characters).",
                ephemeral=True,
            )

        async with _SECRET_SANTA_LOCK:
            state = load_secret_santa_state()
            if state.get("revealed"):
                return await interaction.response.send_message(
                    "Secret Santa has already been revealed, so notes can no longer be edited.",
                    ephemeral=True,
                )
            entry = (state.get("entries") or {}).get(user_key)
            if not entry:
                return await interaction.response.send_message(
                    "You haven't deposited a card into Secret Santa yet!",
                    ephemeral=True,
                )
            entry["message"] = clean_note
            save_secret_santa_state(state)

        if clean_note:
            await interaction.response.send_message(
                f"💌 Your Secret Santa holiday note has been updated to:\n```{clean_note}```",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                "💌 Your Secret Santa holiday note has been cleared.",
                ephemeral=True,
            )


class SecretSantaStatusView(discord.ui.View):
    def __init__(self, max_len: int = 30, reveal_date: str = "2026-12-25", timeout: float | None = 180) -> None:
        super().__init__(timeout=timeout)
        self.max_len = max_len
        self.reveal_date = reveal_date

    @discord.ui.button(label="View My Deposit", emoji="🎁", style=discord.ButtonStyle.secondary)
    async def view_deposit(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_key = str(interaction.user.id)
        state = load_secret_santa_state()
        embed = discord.Embed(title="🎅 Your Secret Santa Status", color=discord.Color.red())

        if state.get("revealed"):
            result = (state.get("results") or {}).get(user_key)
            if result:
                gift_card = iufi.CardPool.get_card(result["card_id"])
                note = result.get("message") or ""
                from_uid = result.get("from_user_id")
                from_line = f" from <@{from_uid}>" if from_uid and from_uid != user_key else ""
                lines = [f"Secret Santa has been revealed! You received `{result['card_id']}`{from_line}."]
                if gift_card:
                    lines.append(
                        f"```{gift_card.display_id}\n"
                        f"{gift_card.tier[0]} {gift_card.tier[1].capitalize()}\n"
                        f"{gift_card.display_stars}```"
                    )
                if note:
                    lines.append(f"💌 **Holiday Note:**\n```{note}```")
                embed.description = "\n".join(lines)
            else:
                embed.description = "You did not participate in this season's Secret Santa."
            return await interaction.response.send_message(embed=embed, ephemeral=True)

        entry = (state.get("entries") or {}).get(user_key)
        if entry:
            note_display = f"`{entry['message']}`" if entry.get("message") else "_None_"
            embed.description = (
                f"You're enrolled in Secret Santa!\n\n"
                f"• **Deposited Card:** `{entry['card_id']}` ({entry['tier'].title()})\n"
                f"• **Holiday Note:** {note_display}\n"
                f"• **Reveal Date:** `{self.reveal_date}` (00:00 KST)"
            )
        else:
            embed.description = (
                "You haven't deposited a card into Secret Santa yet.\n"
                "Use `/secretsanta card_id:<card_id> [message:<note>]` to join!"
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Add/Edit Note", emoji="💌", style=discord.ButtonStyle.primary)
    async def edit_note(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_key = str(interaction.user.id)
        state = load_secret_santa_state()
        if state.get("revealed"):
            return await interaction.response.send_message(
                "Secret Santa has already been revealed, so notes can no longer be edited.",
                ephemeral=True,
            )
        entry = (state.get("entries") or {}).get(user_key)
        if not entry:
            return await interaction.response.send_message(
                "You haven't deposited a card into Secret Santa yet! Deposit a card first with `/secretsanta card_id:<card_id>`.",
                ephemeral=True,
            )
        await interaction.response.send_modal(
            SecretSantaNoteModal(current_note=entry.get("message") or "", max_len=self.max_len)
        )


class Christmas(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.emoji = "🎄"
        self.invisible = False

    @app_commands.command(
        name="secretsanta",
        description="Deposit an Epic+ photocard into the Christmas Secret Santa pool, or view your status.",
    )
    @app_commands.describe(
        card_id="Card ID or tag to deposit (Epic or higher). Omit to check your status.",
        message="Optional holiday note (max 30 characters) delivered with your gift.",
    )
    async def secretsanta(
        self,
        interaction: discord.Interaction,
        card_id: str = None,
        message: str = None,
    ):
        cfg = events.xmas_secret_santa_settings()
        if not (events.get_xmas_settings().get("enabled") and cfg.get("enabled")):
            return await interaction.response.send_message(
                "Secret Santa is not active right now.",
                ephemeral=True,
            )

        user_key = str(interaction.user.id)
        min_tiers = [str(t).lower() for t in (cfg.get("min_tiers") or ["epic", "legendary", "mystic", "celestial"])]
        max_len = int(cfg.get("max_message_length") or 30)
        deadline = str(cfg.get("deposit_deadline") or "2026-12-23")
        reveal_date = str(cfg.get("reveal_date") or "2026-12-25")

        # Public status view when no card_id is supplied (only shows participant count; personal details are behind ephemeral buttons).
        if not card_id:
            state = load_secret_santa_state()
            pool_size = len(state.get("entries") or {})
            embed = discord.Embed(title="🎅 Secret Santa Card Exchange", color=discord.Color.red())

            if state.get("revealed"):
                embed.description = (
                    f"Secret Santa has been revealed! (`{pool_size}` participant{'s' if pool_size != 1 else ''})\n"
                    f"Click **View My Deposit** below to privately check your gift."
                )
            else:
                status_line = (
                    f"Deposits are **open** until `{deadline}` 00:00 KST."
                    if events.xmas_secret_santa_deposit_open()
                    else f"Deposits are **closed** (closed on `{deadline}` 00:00 KST)."
                )
                embed.description = (
                    f"{status_line}\n"
                    f"Participants enrolled: **`{pool_size}`**\n"
                    f"Reveal Date: `{reveal_date}` (00:00 KST)\n\n"
                    f"Use `/secretsanta card_id:<card_id> [message:<note>]` to deposit **1** photocard "
                    f"({', '.join(t.title() for t in min_tiers)}).\n"
                    f"Use the buttons below to privately view your deposit or add/edit your holiday note."
                )

            view = SecretSantaStatusView(max_len=max_len, reveal_date=reveal_date)
            return await interaction.response.send_message(embed=embed, view=view)

        # Deposit flow
        if not events.xmas_secret_santa_deposit_open():
            return await interaction.response.send_message(
                f"Secret Santa deposits are closed (deadline was `{deadline}` 00:00 KST).",
                ephemeral=True,
            )

        state = load_secret_santa_state()
        if state.get("revealed"):
            return await interaction.response.send_message(
                "Secret Santa has already been revealed!",
                ephemeral=True,
            )

        if user_key in (state.get("entries") or {}):
            return await interaction.response.send_message(
                "You have already deposited a card into Secret Santa! Only 1 deposit per member is allowed.",
                ephemeral=True,
            )

        card = iufi.CardPool.get_card(card_id.strip())
        if not card:
            return await interaction.response.send_message("Card not found. Please check the card ID or tag.", ephemeral=True)
        if card.owner_id != interaction.user.id:
            return await interaction.response.send_message("You do not own this card.", ephemeral=True)
        if card.locked:
            return await interaction.response.send_message(
                f"🔒 Card `{card.id}` is locked. Unlock it first with `/unlock` if you want to deposit it.",
                ephemeral=True,
            )
        if card.tier[1].lower() not in min_tiers:
            return await interaction.response.send_message(
                f"Card `{card.id}` is `{card.tier[1].title()}`, which is below the minimum tier. "
                f"Allowed tiers: {', '.join(t.title() for t in min_tiers)}.",
                ephemeral=True,
            )

        clean_note = ""
        if message:
            clean_note = func.clean_text(message).strip()
            if len(clean_note) > max_len:
                return await interaction.response.send_message(
                    f"Please shorten your holiday note (max `{max_len}` characters).",
                    ephemeral=True,
                )

        embed = discord.Embed(
            title="🎅 Confirm Secret Santa Deposit?",
            description=(
                f"You are about to deposit:\n"
                f"```{card.display_id}\n"
                f"{card.tier[0]} {card.tier[1].capitalize()}\n"
                f"{card.display_stars}```\n"
                f"**Holiday Note:** `{clean_note or 'None'}`\n\n"
                f"⚠️ **Deposits are final** (no withdrawals) and you can only deposit **1 card**. "
                f"The bot will hold your card until the `{reveal_date}` reveal."
            ),
            color=discord.Color.red(),
        )

        view = ConfirmView(interaction.user)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        view.message = await interaction.original_response()
        await view.wait()

        if not view.is_confirm:
            return

        async with _SECRET_SANTA_LOCK:
            state = load_secret_santa_state()
            if state.get("revealed") or user_key in (state.get("entries") or {}):
                return await interaction.followup.send(
                    "Unable to complete deposit (already deposited or event revealed).",
                    ephemeral=True,
                )

            # Re-verify ownership and lock state under lock.
            if card.owner_id != interaction.user.id or card.locked:
                return await interaction.followup.send(
                    "Deposit cancelled: you no longer own this unlocked card.",
                    ephemeral=True,
                )

            card.change_owner(self.bot.user.id)
            await func.update_user(interaction.user.id, {"$pull": {"cards": card.id}})
            await func.update_card(card.id, {"$set": {"owner_id": self.bot.user.id, "locked": False}})

            state["entries"][user_key] = {
                "card_id": card.id,
                "tier": card.tier[1].lower(),
                "message": clean_note,
                "deposited_at": time.time(),
            }
            save_secret_santa_state(state)

        func.logger.info(
            f"User {interaction.user.name}({interaction.user.id}) deposited card [{card.id}] ({card.tier[1]}) into Secret Santa."
        )

        done_embed = discord.Embed(
            title="🎄 Secret Santa Deposit Confirmed!",
            description=(
                f"Your card `{card.id}` ({card.tier[0]} {card.tier[1].title()}) is now safely held by Santa's sleigh!\n"
                f"Watch your DMs on **`{reveal_date}`** for your Secret Santa gift."
            ),
            color=discord.Color.green(),
        )
        await interaction.followup.send(embed=done_embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Christmas(bot))
