"""
Report Bot
Flow:
  [Report button] -> private channel created
  -> reporter types "<player name or id> for <reason>"
  -> reported player is DMed and asked for a Streamable clip (5s before + after the kill)
  -> player has 30 min to reply
  -> their submission is forwarded to the admin report log channel
"""

import asyncio
import os
import re
import secrets

import discord
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN        = os.environ["DISCORD_TOKEN"]
GUILD_ID             = int(os.environ["GUILD_ID"])
ADMIN_ROLE_ID        = int(os.environ["ADMIN_ROLE_ID"])          # role that can see report channels
REPORT_LOG_CHANNEL_ID = int(os.environ["REPORT_LOG_CHANNEL_ID"]) # where submissions land
REPORT_CATEGORY_ID   = int(os.getenv("REPORT_CATEGORY_ID", "0")) # 0 = no category
REASON_TIMEOUT       = int(os.getenv("REASON_TIMEOUT", "300"))   # reporter has 5 min to answer
CLIP_TIMEOUT         = int(os.getenv("CLIP_TIMEOUT", "1800"))    # reported player has 30 min

intents = discord.Intents.default()
intents.members = True          # privileged: resolve/DM members
intents.message_content = True  # privileged: read the reason and the DM reply


class ReportClient(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(ReportView())  # persistent button
        self.add_view(CloseView())   # persistent admin close button
        guild = discord.Object(id=GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)


client = ReportClient()


# ---------- helpers ----------

def parse_target_and_reason(content: str, mentions: list):
    """Return (target_token, reason). target_token is a mention id, raw id, or name string."""
    content = content.strip()
    # split on the first ' for '
    m = re.split(r"\bfor\b", content, maxsplit=1, flags=re.IGNORECASE)
    target_part = m[0].strip()
    reason = m[1].strip() if len(m) > 1 else "No reason provided"
    if mentions:
        return str(mentions[0].id), reason
    return target_part, reason


def resolve_member(guild: discord.Guild, token: str):
    """Resolve a member from an id or a name. Returns Member or None."""
    token = token.strip().strip("<@!>")
    if token.isdigit():
        return guild.get_member(int(token))
    low = token.lower()
    for mem in guild.members:
        if low in (mem.name.lower(), (mem.global_name or "").lower(), mem.display_name.lower()):
            return mem
    return None


# ---------- the report flow ----------

async def run_report(guild: discord.Guild, reporter: discord.Member, channel: discord.TextChannel):
    log_channel = guild.get_channel(REPORT_LOG_CHANNEL_ID)

    await channel.send(
        f"{reporter.mention} Who are you reporting and why?\n"
        f"Reply in this format:\n```@player or discord_id for reason```"
    )

    def reason_check(msg):
        return msg.channel.id == channel.id and msg.author.id == reporter.id

    try:
        msg = await client.wait_for("message", check=reason_check, timeout=REASON_TIMEOUT)
    except asyncio.TimeoutError:
        await channel.send(
            "No response from the reporter within 5 minutes. Closing this channel."
        )
        await asyncio.sleep(10)
        await channel.delete(reason="Reporter did not respond in time")
        return

    token, reason = parse_target_and_reason(msg.content, msg.mentions)
    target = resolve_member(guild, token)

    if target is None:
        await channel.send(
            f"Could not find a member matching `{token}`. "
            f"Try again with their Discord ID or an @mention by reopening a report."
        )
        return

    if target.id == reporter.id:
        await channel.send("You cannot report yourself.")
        return

    # DM the reported player
    dm_text = (
        f"You have been reported in **{guild.name}**.\n\n"
        f"You need to provide proof of your kill on **{reporter.display_name}**.\n\n"
        f"**Clip the past 3 minutes of your gameplay right now** so you don't lose it. "
        f"Then, when you have time, trim it to show **5 seconds before and after** that "
        f"kill and send it back within **{CLIP_TIMEOUT // 60} minutes**.\n\n"
        f"You can either:\n"
        f"- **Upload a video file** directly here, or\n"
        f"- **Send a Streamable link** if the file is too large to upload "
        f"(Discord caps uploads at ~10 MB without Nitro)."
    )
    try:
        await target.send(dm_text)
    except discord.Forbidden:
        note = f"Could not DM {target.mention} (their DMs are closed)."
        await channel.send(note)
        if log_channel:
            await log_channel.send(
                f"**Report (no DM possible)**\nReporter: {reporter} ({reporter.id})\n"
                f"Reported: {target} ({target.id})\nReason: {reason}\n"
                f"The reported player has DMs closed, so no clip could be requested."
            )
        return

    await channel.send(
        f"{target.mention} has been DMed and has {CLIP_TIMEOUT // 60} minutes to send a clip. "
        f"You can close this channel; the result goes to the admin log."
    )

    def dm_check(m):
        return isinstance(m.channel, discord.DMChannel) and m.author.id == target.id

    try:
        reply = await client.wait_for("message", check=dm_check, timeout=CLIP_TIMEOUT)
    except asyncio.TimeoutError:
        await target.send("Time is up. Your report window has closed.")
        if log_channel:
            await log_channel.send(
                f"**Report - NO RESPONSE**\nReporter: {reporter} ({reporter.id})\n"
                f"Reported: {target} ({target.id})\nReason: {reason}\n"
                f"The player did not submit a clip within {CLIP_TIMEOUT // 60} minutes."
            )
        await channel.send(f"{target} did not respond in time. Logged to the admin channel.")
        return

    # Forward whatever they sent
    attachments = "\n".join(a.url for a in reply.attachments) if reply.attachments else ""
    submission = reply.content.strip()
    body = "\n".join(filter(None, [submission, attachments])) or "(empty message)"

    if log_channel:
        embed = discord.Embed(title="New Report Submission", color=discord.Color.orange())
        embed.add_field(name="Reporter", value=f"{reporter} ({reporter.id})", inline=False)
        embed.add_field(name="Reported", value=f"{target} ({target.id})", inline=False)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(name="Submission", value=body[:1024], inline=False)
        await log_channel.send(embed=embed)

    await target.send("Thanks, your clip has been sent to the admins.")
    await channel.send(f"{target} submitted a clip. Sent to the admin log.")


# ---------- button + panel ----------

class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Close Report",
        style=discord.ButtonStyle.danger,
        emoji="\U0001F512",  # lock
        custom_id="reportbot:close",
    )
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        is_admin = interaction.user.guild_permissions.administrator
        admin_role = interaction.guild.get_role(ADMIN_ROLE_ID)
        if admin_role and admin_role in interaction.user.roles:
            is_admin = True
        if not is_admin:
            await interaction.response.send_message(
                "Only admins can close this report.", ephemeral=True
            )
            return
        await interaction.response.send_message("Closing this channel...", ephemeral=True)
        await interaction.channel.delete(reason=f"Report closed by {interaction.user}")


class ReportView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Report",
        style=discord.ButtonStyle.danger,
        emoji="\U0001F6A8",  # rotating light
        custom_id="reportbot:report",
    )
    async def report_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        reporter = interaction.user

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            reporter: discord.PermissionOverwrite(view_channel=True, send_messages=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        }
        admin_role = guild.get_role(ADMIN_ROLE_ID)
        if admin_role:
            overwrites[admin_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        category = guild.get_channel(REPORT_CATEGORY_ID) if REPORT_CATEGORY_ID else None
        name = f"report-{reporter.name}-{secrets.token_hex(2)}"
        try:
            channel = await guild.create_text_channel(
                name=name, overwrites=overwrites, category=category,
                reason=f"Report opened by {reporter}",
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "I lack permission to create a channel. The bot needs Manage Channels.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(f"Report channel created: {channel.mention}", ephemeral=True)
        close_embed = discord.Embed(
            title="Admin Controls",
            description="Admins can close (delete) this report channel when finished.",
            color=discord.Color.dark_grey(),
        )
        await channel.send(embed=close_embed, view=CloseView())
        asyncio.create_task(run_report(guild, reporter, channel))


@client.tree.command(
    name="reportpanel",
    description="Post the report panel in this channel (admin only).",
    guild=discord.Object(id=GUILD_ID),
)
@app_commands.checks.has_permissions(administrator=True)
async def reportpanel(interaction: discord.Interaction):
    embed = discord.Embed(
        title="Report a Player",
        description=(
            "Click **Report** to open a private channel and submit a report.\n\n"
            "**Rule:** only open a report within **3 minutes** of the kill you want "
            "investigated.\n\n"
            "The reported player will be asked for proof showing 5 seconds before and "
            "after the kill. They can upload a video file directly or send a Streamable "
            "link if it is too large, and have 30 minutes to respond."
        ),
        color=discord.Color.red(),
    )
    await interaction.channel.send(embed=embed, view=ReportView())
    await interaction.response.send_message("Panel posted.", ephemeral=True)


@reportpanel.error
async def reportpanel_error(interaction: discord.Interaction, error):
    if isinstance(error, app_commands.MissingPermissions):
        await interaction.response.send_message(
            "You need Administrator to post the panel.", ephemeral=True
        )


@client.event
async def on_ready():
    print(f"Logged in as {client.user}")


client.run(DISCORD_TOKEN)
