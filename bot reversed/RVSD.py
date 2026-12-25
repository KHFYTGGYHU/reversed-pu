import asyncio
import datetime
import os
import time
import traceback
from collections import deque
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

# Lit le fichier .env placé à côté de ce script (le token n'est jamais écrit ici)
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# ============================ CONFIG ============================
TOKEN = os.getenv("DISCORD_TOKEN")
PREFIX = "+"

SERVER_INVITE = "https://discord.gg/9MRSDAqUNg"
BOT_ACTIVITY = "The End of Evangelion on Crunchyroll"

RULES_CHANNEL_ID = 1488967926492168383     # règles
ANNOUNCE_CHANNEL_ID = 1488968892712751154  # annonces (/annonce)
WELCOME_CHANNEL_ID = 1488969041719857333   # bienvenue
BOOST_CHANNEL_ID = 1488969113480204388     # remerciements boost
VOICE_CREATOR_ID = 1488977226107195432     # salon vocal "rejoins pour créer"
TICKET_CHANNEL_ID = 1488969186318483657    # panneau ticket
STATS_CHANNEL_ID = 1579994587756503202     # salon vocal des stats
LOG_CHANNEL_ID = 1488967926492168386       # logs anti-raid (0 = désactivé)
WEEKLY_PING_ROLE_ID = 1488967926492168383  # ID du RÔLE "ghost" (pas un salon). 0 = pas de ping
STAFF_ROLE_ID = 1518223049110061178        # rôle staff qui voit les tickets (0 = désactivé)

# Règlement affiché dans le salon règles. Modifie le texte ici puis relance le bot.
RULES = [
    ("🤝 Respect",
     "Sois respectueux envers tous les membres et le staff. Pas d'insultes, de harcèlement, "
     "de propos racistes, sexistes, homophobes ou transphobes, ni de provocations."),
    ("💬 Comportement",
     "Pas de spam, de flood ni de messages répétés. Utilise les bons salons et évite les majuscules abusives."),
    ("📢 Publicité",
     "Toute publicité (serveur, chaîne, lien, service) est interdite sans accord écrit du staff. "
     "Pas de messages privés non sollicités envers les membres."),
    ("🔞 Contenu",
     "Pas de contenu NSFW, gore ou choquant en dehors des salons prévus pour ça. "
     "Pas de liens suspects ni de fichiers douteux."),
    ("⚠️ Spoilers",
     "Tout spoiler (fin de la série, du film ou du manga) doit être caché entre doubles barres verticales, "
     "par exemple ||texte caché||, et signalé dans le titre du message. Pas de spoilers hors des salons prévus pour ça."),
    ("🎫 Tickets",
     "Ouvre un ticket seulement pour un vrai besoin : question, aide ou signalement. "
     "Les tickets inutiles seront fermés."),
    ("🔊 Vocal",
     "Pas de cris, de bruit ou de musique qui gênent les autres. Les salons vocaux temporaires ne doivent pas être détournés."),
    ("👮 Staff",
     "Les décisions du staff sont définitives. Pour contester une sanction, ouvre un ticket plutôt que de débattre en public."),
    ("📜 Discord",
     "Respecte les Conditions d'utilisation et les Règles de la communauté de Discord."),
]

PARIS = ZoneInfo("Europe/Paris")
RAID_JOIN_LIMIT = 8                           # nombre d'arrivées...
RAID_WINDOW = 10                              # ...en X secondes -> mode anti-raid
MIN_ACCOUNT_AGE = datetime.timedelta(days=7)  # comptes plus jeunes = expulsés en mode raid
# ================================================================

intents = discord.Intents.default()
intents.members = True
intents.voice_states = True
intents.message_content = True

recent_joins = deque(maxlen=50)
raid_mode = False
temp_voice_channels = set()
setup_done = False


# ----------------------------- EMBEDS -----------------------------
def rules_embed():
    embed = discord.Embed(
        title="📜 Règlement du serveur",
        description=("Bienvenue ! Lis ce règlement avant de participer.\n"
                     "Le non-respect peut entraîner un avertissement, un mute, un kick ou un ban."),
        color=discord.Color.gold(),
    )
    for nom, texte in RULES:
        embed.add_field(name=nom, value=texte, inline=False)
    embed.set_footer(text="Merci de respecter ces règles pour que tout le monde passe un bon moment 💜")
    return embed


def ticket_embed():
    return discord.Embed(
        title="🎫 Support",
        description=("Une question, un problème ou un signalement ?\n"
                     "Clique sur le bouton ci-dessous pour ouvrir un ticket privé avec le staff."),
        color=discord.Color.blurple(),
    )


# ----------------------------- TICKETS -----------------------------
class CloseTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Fermer le ticket", emoji="🔒",
                       style=discord.ButtonStyle.danger, custom_id="ticket_close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("🔒 Ticket fermé dans 5 secondes…")
        await asyncio.sleep(5)
        try:
            await interaction.channel.delete(reason=f"Ticket fermé par {interaction.user}")
        except discord.HTTPException:
            pass


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Ouvrir un ticket", emoji="📩",
                       style=discord.ButtonStyle.primary, custom_id="ticket_open")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        name = f"ticket-{interaction.user.id}"
        existing = discord.utils.get(guild.text_channels, name=name)
        if existing:
            return await interaction.response.send_message(
                f"Tu as déjà un ticket ouvert : {existing.mention}", ephemeral=True)

        # Évite le "échec de l'interaction" si la création prend du temps
        await interaction.response.defer(ephemeral=True)

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        staff = guild.get_role(STAFF_ROLE_ID) if STAFF_ROLE_ID else None
        if staff:
            overwrites[staff] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        channel = await guild.create_text_channel(
            name,
            overwrites=overwrites,
            category=interaction.channel.category,
            reason=f"Ticket ouvert par {interaction.user}",
        )
        await channel.send(f"{interaction.user.mention} décris ton problème, le staff va te répondre.",
                           view=CloseTicketView())
        await interaction.followup.send(f"Ton ticket : {channel.mention}", ephemeral=True)


# ------------------------------ BOT ------------------------------
class MyBot(commands.Bot):
    async def setup_hook(self):
        # Boutons persistants : ils marchent même après un redémarrage
        self.add_view(TicketPanelView())
        self.add_view(CloseTicketView())


bot = MyBot(command_prefix=PREFIX, intents=intents, help_command=None)


@bot.check
async def hors_mp(ctx):
    # Les commandes de modération ne marchent que sur un serveur
    return ctx.guild is not None


async def publish_or_update(channel, embed, view=None):
    """Met à jour le message du bot s'il existe déjà, sinon le crée. Évite les doublons au redémarrage."""
    async for message in channel.history(limit=100):
        if message.author.id == bot.user.id and message.embeds and message.embeds[0].title == embed.title:
            await message.edit(embed=embed, view=view)
            return message
    return await channel.send(embed=embed, view=view)


async def setup_channels():
    try:
        rules = bot.get_channel(RULES_CHANNEL_ID)
        if rules:
            await publish_or_update(rules, rules_embed())
        else:
            print("⚠️ Salon règles introuvable : vérifie RULES_CHANNEL_ID.")

        ticket = bot.get_channel(TICKET_CHANNEL_ID)
        if ticket:
            await publish_or_update(ticket, ticket_embed(), TicketPanelView())
        else:
            print("⚠️ Salon ticket introuvable : vérifie TICKET_CHANNEL_ID.")
    except discord.HTTPException as e:
        print(f"⚠️ Impossible de publier les messages automatiques : {e}")


# ------------------------- TÂCHES PROGRAMMÉES -------------------------
@tasks.loop(time=datetime.time(hour=10, minute=0, tzinfo=PARIS))
async def weekly_ping():
    if datetime.datetime.now(PARIS).weekday() != 0:  # 0 = lundi
        return
    channel = bot.get_channel(RULES_CHANNEL_ID)
    if channel is None:
        return
    mention = f"<@&{WEEKLY_PING_ROLE_ID}> " if WEEKLY_PING_ROLE_ID else ""
    try:
        await channel.send(f"{mention}📜 Rappel hebdo : pense à relire le règlement ci-dessus.",
                           allowed_mentions=discord.AllowedMentions(roles=True))
    except discord.HTTPException as e:
        print(f"Ping hebdo impossible : {e}")


@tasks.loop(minutes=10)  # Discord limite le renommage d'un salon à 2 fois par 10 min
async def update_stats():
    channel = bot.get_channel(STATS_CHANNEL_ID)
    if channel is None:
        return
    new_name = f"👥 Membres : {channel.guild.member_count}"
    if channel.name != new_name:
        try:
            await channel.edit(name=new_name)
        except discord.HTTPException as e:
            print(f"Stats non mises à jour : {e}")


@update_stats.before_loop
async def before_update_stats():
    await bot.wait_until_ready()


# ------------------------------ ÉVÉNEMENTS ------------------------------
@bot.event
async def on_ready():
    global setup_done
    print(f"✅ Bot connecté : {bot.user}")
    await bot.change_presence(activity=discord.Activity(
        type=discord.ActivityType.watching, name=BOT_ACTIVITY))

    if setup_done:
        return
    setup_done = True

    # Active les commandes / sur chaque serveur tout de suite
    for guild in bot.guilds:
        bot.tree.copy_global_to(guild=guild)
        try:
            await bot.tree.sync(guild=guild)
        except discord.HTTPException as e:
            print(f"Synchronisation impossible sur {guild.name} : {e}")

    if not weekly_ping.is_running():
        weekly_ping.start()
    if not update_stats.is_running():
        update_stats.start()

    await setup_channels()


async def send_log(texte):
    channel = bot.get_channel(LOG_CHANNEL_ID)
    if channel:
        await channel.send(texte)


@bot.event
async def on_member_join(member: discord.Member):
    global raid_mode
    now = time.time()
    recent_joins.append(now)
    nb_recent = sum(1 for t in recent_joins if now - t <= RAID_WINDOW)

    if not raid_mode and nb_recent >= RAID_JOIN_LIMIT:
        raid_mode = True
        await send_log(f"🚨 Raid probable ({nb_recent} arrivées en {RAID_WINDOW}s). "
                       f"Mode anti-raid activé. `{PREFIX}raid off` pour le couper.")

    if raid_mode and discord.utils.utcnow() - member.created_at < MIN_ACCOUNT_AGE:
        try:
            await member.kick(reason="Anti-raid : compte trop récent")
        except discord.HTTPException:
            pass
        return

    channel = bot.get_channel(WELCOME_CHANNEL_ID)
    if channel:
        await channel.send(f"👋 Bienvenue {member.mention} sur **{member.guild.name}** ! "
                           f"Lis le règlement et présente-toi.")


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    # Déclenché quand quelqu'un commence à booster le serveur
    if before.premium_since is None and after.premium_since is not None:
        channel = bot.get_channel(BOOST_CHANNEL_ID)
        if channel:
            await channel.send(f"🚀 Merci {after.mention} d'avoir boost le serveur, tu es incroyable ! 💜")


@bot.event
async def on_voice_state_update(member, before, after):
    # Quelqu'un ENTRE dans le salon "rejoins pour créer" (pas juste un mute dedans)
    entre_createur = (after.channel is not None
                      and after.channel.id == VOICE_CREATOR_ID
                      and (before.channel is None or before.channel.id != VOICE_CREATOR_ID))
    if entre_createur:
        new_channel = None
        try:
            new_channel = await member.guild.create_voice_channel(
                name=f"🔊 {member.display_name}",
                category=after.channel.category,
                reason="Salon vocal temporaire",
            )
            temp_voice_channels.add(new_channel.id)
            await member.move_to(new_channel)
        except discord.HTTPException as e:
            print(f"Salon vocal temporaire impossible : {e}")
            if new_channel:
                temp_voice_channels.discard(new_channel.id)
                try:
                    await new_channel.delete(reason="Échec de déplacement")
                except discord.HTTPException:
                    pass

    # Salon temporaire vide -> on le supprime
    if before.channel and before.channel.id in temp_voice_channels and len(before.channel.members) == 0:
        temp_voice_channels.discard(before.channel.id)
        try:
            await before.channel.delete(reason="Salon vocal temporaire vide")
        except discord.HTTPException:
            pass


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingPermissions):
        return await ctx.send("❌ Tu n'as pas la permission pour cette commande.", delete_after=5)
    if isinstance(error, commands.CheckFailure):  # ex : commande utilisée en message privé
        return
    if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument)):
        return await ctx.send(f"❌ Utilisation : `{PREFIX}{ctx.command.qualified_name} {ctx.command.signature}`",
                              delete_after=10)
    original = getattr(error, "original", error)
    if isinstance(original, discord.Forbidden):
        return await ctx.send("❌ Je n'ai pas la permission. Vérifie que le rôle du bot est au-dessus "
                              "de celui de la personne visée.", delete_after=10)
    traceback.print_exception(type(original), original, original.__traceback__)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    traceback.print_exception(type(error), error, error.__traceback__)
    message = "❌ Une erreur est survenue."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass


# ------------------------------ COMMANDES ------------------------------
@bot.tree.command(name="annonce", description="Publier une annonce avec @everyone")
@app_commands.describe(texte="Le contenu de l'annonce", titre="Titre de l'annonce (optionnel)")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def annonce(interaction: discord.Interaction, texte: str, titre: str = "📢 Annonce"):
    if not interaction.user.guild_permissions.manage_guild:
        return await interaction.response.send_message("❌ Permission refusée.", ephemeral=True)
    if len(texte) > 4000:
        return await interaction.response.send_message("❌ Texte trop long (4000 caractères max).", ephemeral=True)
    channel = bot.get_channel(ANNOUNCE_CHANNEL_ID)
    if channel is None:
        return await interaction.response.send_message(
            "❌ Salon d'annonce introuvable (vérifie ANNOUNCE_CHANNEL_ID).", ephemeral=True)

    embed = discord.Embed(title=titre, description=texte,
                          color=discord.Color.gold(), timestamp=discord.utils.utcnow())
    embed.set_footer(text=f"Par {interaction.user.display_name}")
    await channel.send("@everyone", embed=embed, allowed_mentions=discord.AllowedMentions(everyone=True))
    await interaction.response.send_message("✅ Annonce publiée.", ephemeral=True)


@bot.command(name="serveur")
async def serveur(ctx):
    """Affiche le lien du serveur avec un bouton."""
    embed = discord.Embed(
        title="🌌 The End of Evangelion",
        description="Rejoins le serveur pour discuter, suivre les annonces et trouver d'autres fans !",
        color=discord.Color.purple(),
    )
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Serveur", emoji="🔗", url=SERVER_INVITE))
    await ctx.send(embed=embed, view=view)


@bot.command(name="regles")
@commands.has_permissions(manage_guild=True)
async def regles(ctx):
    """Met à jour le règlement dans le salon règles."""
    channel = bot.get_channel(RULES_CHANNEL_ID)
    if channel is None:
        return await ctx.send("❌ Salon règles introuvable, vérifie RULES_CHANNEL_ID.")
    await publish_or_update(channel, rules_embed())
    await ctx.send("✅ Règlement mis à jour.", delete_after=5)


@bot.command(name="ticketpanel")
@commands.has_permissions(manage_guild=True)
async def ticketpanel(ctx):
    """Met à jour le panneau ticket dans le salon ticket."""
    channel = bot.get_channel(TICKET_CHANNEL_ID)
    if channel is None:
        return await ctx.send("❌ Salon ticket introuvable, vérifie TICKET_CHANNEL_ID.")
    await publish_or_update(channel, ticket_embed(), TicketPanelView())
    await ctx.send("✅ Panneau ticket mis à jour.", delete_after=5)


@bot.command(name="sync")
@commands.has_permissions(manage_guild=True)
async def sync(ctx):
    """Réactive les commandes / sur ce serveur."""
    bot.tree.copy_global_to(guild=ctx.guild)
    synced = await bot.tree.sync(guild=ctx.guild)
    await ctx.send(f"✅ {len(synced)} commande(s) `/` synchronisée(s).")


@bot.command(name="raid")
@commands.has_permissions(manage_guild=True)
async def raid(ctx, etat: str = ""):
    """Active ou désactive le mode anti-raid."""
    global raid_mode
    etat = etat.lower()
    if etat not in ("on", "off"):
        return await ctx.send(f"Utilise `{PREFIX}raid on` ou `{PREFIX}raid off`.")
    raid_mode = etat == "on"
    await ctx.send(f"Mode anti-raid : {'activé 🔒' if raid_mode else 'désactivé 🔓'}")


@bot.command(name="clear")
@commands.has_permissions(manage_messages=True)
async def clear(ctx, nombre: int = 10):
    """Supprime des messages (100 max)."""
    nombre = max(1, min(nombre, 100))
    deleted = await ctx.channel.purge(limit=nombre + 1)  # +1 pour la commande elle-même
    await ctx.send(f"🧹 {max(len(deleted) - 1, 0)} messages supprimés.", delete_after=3)


@bot.command(name="lock")
@commands.has_permissions(manage_channels=True)
async def lock(ctx):
    """Empêche tout le monde d'écrire dans ce salon."""
    overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
    overwrite.send_messages = False
    await ctx.channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
    await ctx.send("🔒 Salon verrouillé.")


@bot.command(name="unlock")
@commands.has_permissions(manage_channels=True)
async def unlock(ctx):
    """Permet de nouveau d'écrire dans ce salon."""
    overwrite = ctx.channel.overwrites_for(ctx.guild.default_role)
    overwrite.send_messages = None
    await ctx.channel.set_permissions(ctx.guild.default_role, overwrite=overwrite)
    await ctx.send("🔓 Salon déverrouillé.")


@bot.command(name="kick")
@commands.has_permissions(kick_members=True)
async def kick(ctx, membre: discord.Member, *, raison: str = "Aucune raison"):
    await membre.kick(reason=f"{raison} (par {ctx.author})")
    await ctx.send(f"👢 {membre} a été expulsé. Raison : {raison}")


@bot.command(name="ban")
@commands.has_permissions(ban_members=True)
async def ban(ctx, membre: discord.User, *, raison: str = "Aucune raison"):
    await ctx.guild.ban(membre, reason=f"{raison} (par {ctx.author})")
    await ctx.send(f"🔨 {membre} a été banni. Raison : {raison}")


@bot.command(name="unban")
@commands.has_permissions(ban_members=True)
async def unban(ctx, user_id: int, *, raison: str = "Aucune raison"):
    try:
        await ctx.guild.unban(discord.Object(id=user_id), reason=raison)
    except discord.NotFound:
        return await ctx.send("❌ Cet utilisateur n'est pas banni.")
    await ctx.send(f"✅ Utilisateur `{user_id}` débanni.")


@bot.command(name="help", aliases=["aide"])
async def help_cmd(ctx):
    """Affiche la liste des commandes."""
    embed = discord.Embed(title="📖 Commandes", color=discord.Color.blurple())
    embed.add_field(name="🌐 Général", inline=False, value=(
        f"`{PREFIX}serveur` : lien du serveur\n"
        "`/annonce` : annonce avec @everyone (commande slash)\n"
        f"`{PREFIX}help` : cette aide"))
    embed.add_field(name="🛠️ Salons", inline=False, value=(
        f"`{PREFIX}regles` : met à jour le règlement\n"
        f"`{PREFIX}ticketpanel` : met à jour le panneau ticket\n"
        f"`{PREFIX}lock` / `{PREFIX}unlock` : verrouille ou déverrouille ce salon"))
    embed.add_field(name="🛡️ Modération", inline=False, value=(
        f"`{PREFIX}raid on` / `{PREFIX}raid off` : mode anti-raid\n"
        f"`{PREFIX}clear [nombre]` : supprime des messages\n"
        f"`{PREFIX}kick @membre [raison]`\n"
        f"`{PREFIX}ban @membre [raison]`\n"
        f"`{PREFIX}unban ID [raison]`"))
    embed.add_field(name="⚙️ Admin", inline=False, value=f"`{PREFIX}sync` : réactive les commandes `/`")
    await ctx.send(embed=embed)


if not TOKEN:
    raise SystemExit("❌ DISCORD_TOKEN introuvable : vérifie ton fichier .env.")
bot.run(TOKEN)