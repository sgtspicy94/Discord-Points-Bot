# -*- coding: utf-8 -*-

import datetime
import aiosqlite
from discord.ext import commands, tasks
import discord
import typing
import asyncio
import json
import io
import base64

from config import (
    COLOR,
    POINTS_SUBMISSION_CHANNEL_ID,
    AUTHORIZED_ADMIN_ROLES,
    POINT_THRESHOLDS,
    NOTIFICATION_ROLES,
    STAFF_CHAT_CHANNEL_ID,
    CRON_TIME_HOUR,
    CRON_TIME_MINUTE,
)


class Manager(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.bot.loop.create_task(self.startup())

    async def process_submission_queue(self):
        """Process pending submissions from the API queue"""
        try:
            # Get pending submissions
            cur = await self.db.execute("""
                SELECT id, user_ids, amount, reason, proof_images, proof_filenames, submitter_id, guild_id, created_at
                FROM submission_queue 
                WHERE status = 'pending' 
                ORDER BY created_at ASC
            """)
            pending_submissions = await cur.fetchall()
            
            for submission in pending_submissions:
                submission_id, user_ids_json, amount, reason, proof_images_json, proof_filenames_json, submitter_id, guild_id, created_at = submission
                
                try:
                    # Parse JSON data
                    user_ids = json.loads(user_ids_json)
                    proof_images = json.loads(proof_images_json)
                    proof_filenames = json.loads(proof_filenames_json)
                    
                    # Get guild and channel
                    guild = self.bot.get_guild(guild_id)
                    if not guild:
                        print(f"Guild {guild_id} not found for submission {submission_id}")
                        continue
                    
                    channel = guild.get_channel(POINTS_SUBMISSION_CHANNEL_ID)
                    if not channel:
                        print(f"Submission channel not found for submission {submission_id}")
                        continue
                    
                    # Get Discord members
                    members = []
                    for user_id in user_ids:
                        try:
                            member = await guild.fetch_member(user_id)
                            if member and not member.bot:
                                members.append(member)
                        except:
                            print(f"Could not fetch member {user_id} for submission {submission_id}")
                    
                    if not members:
                        print(f"No valid members found for submission {submission_id}")
                        await self.db.execute("UPDATE submission_queue SET status = 'error' WHERE id = ?", (submission_id,))
                        continue
                    
                    # Create submission embed
                    embed, _ = self.get_embed()
                    embed.title = "API Points Submission"
                    embed.add_field(name="Submitted By", value=f"API Automation (ID: {submitter_id})", inline=True)
                    embed.add_field(name="Amount Each", value=f"{amount:,}", inline=True)
                    embed.add_field(name="Reason", value=f'```{reason}```', inline=False)
                    embed.add_field(name="Members", value=", ".join(m.mention for m in members), inline=False)
                    embed.add_field(name="Proof Images", value=f"{len(proof_images)} image(s) attached", inline=False)
                    
                    # Set the first image as the main embed image
                    embed.set_image(url='attachment://image1.png')
                    
                    # Convert base64 images to Discord files
                    files = []
                    for i, (image_b64, filename) in enumerate(zip(proof_images, proof_filenames), 1):
                        try:
                            image_data = base64.b64decode(image_b64)
                            image_file = discord.File(io.BytesIO(image_data), filename=f'image{i}.png')
                            files.append(image_file)
                        except Exception as e:
                            print(f"Error processing image {i} for submission {submission_id}: {e}")
                    
                    if not files:
                        # Create a placeholder file if no images could be processed
                        placeholder_text = b"Automated submission - no image available"
                        files.append(discord.File(io.BytesIO(placeholder_text), filename='placeholder.txt'))
                    
                    # Send submission with approval buttons
                    await channel.send(embed=embed, files=files, view=self.get_submission_view())
                    
                    # Mark as processed
                    await self.db.execute("UPDATE submission_queue SET status = 'processed', processed_at = ? WHERE id = ?", 
                                        (self.get_time(), submission_id))
                    await self.db.commit()
                    
                    print(f"Successfully processed submission {submission_id} for {len(members)} members")
                    
                except Exception as e:
                    print(f"Error processing submission {submission_id}: {e}")
                    await self.db.execute("UPDATE submission_queue SET status = 'error' WHERE id = ?", (submission_id,))
                    await self.db.commit()
                    
        except Exception as e:
            print(f"Error in process_submission_queue: {e}")

    async def startup(self):
        self.db = await aiosqlite.connect('data.db')
        await self.db.execute("CREATE TABLE IF NOT EXISTS points (user_id INTEGER, amount INTEGER, reason TEXT, stamp DATETIME)")
        await self.db.execute("CREATE TABLE IF NOT EXISTS logs (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, action TEXT, action_by INTEGER, amount INTEGER, reason TEXT, reference TEXT, stamp DATETIME)")

        # Ensure submission_queue table exists
        await self.db.execute("""CREATE TABLE IF NOT EXISTS submission_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_ids TEXT,
            amount INTEGER,
            reason TEXT,
            proof_images TEXT,
            proof_filenames TEXT,
            submitter_id INTEGER,
            guild_id INTEGER,
            status TEXT DEFAULT 'pending',
            created_at DATETIME,
            processed_at DATETIME
        )""")

        # Ensure threshold_notifications table exists
        await self.db.execute("""CREATE TABLE IF NOT EXISTS threshold_notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            threshold INTEGER,
            total_points INTEGER,
            notification_sent_at DATETIME,
            guild_id INTEGER,
            UNIQUE(user_id, threshold, guild_id)
        )""")

        await self.db.commit()
        
        # Start the queue processor task
        self.bot.loop.create_task(self.queue_processor_loop())

        # Start the daily threshold check task
        self.daily_threshold_check.start()

    async def queue_processor_loop(self):
        """Background task to process submission queue"""
        await self.bot.wait_until_ready()
        
        while not self.bot.is_closed():
            try:
                await self.process_submission_queue()
            except Exception as e:
                print(f"Error in queue processor loop: {e}")
            
            # Check queue every 30 seconds
            await asyncio.sleep(30)

    # -------------------------------------------------------------
    # THRESHOLD NOTIFICATION SYSTEM
    # -------------------------------------------------------------

    @tasks.loop(time=datetime.time(hour=CRON_TIME_HOUR, minute=CRON_TIME_MINUTE))
    async def daily_threshold_check(self):
        """Daily cron job to check for users who reached point thresholds"""
        try:
            await self.check_threshold_notifications()
        except Exception as e:
            print(f"Error in daily threshold check: {e}")

    @daily_threshold_check.before_loop
    async def before_threshold_check(self):
        await self.bot.wait_until_ready()

    async def check_threshold_notifications(self):
        """Check for users who have reached new point thresholds and send notifications"""
        # Get all users with their current total points
        cur = await self.db.execute("""
            SELECT user_id, SUM(amount) as total_points 
            FROM points 
            GROUP BY user_id 
            HAVING total_points > 0
        """)
        user_points = await cur.fetchall()
        
        notifications_sent = 0
        
        for user_id, total_points in user_points:
            # Find the highest threshold this user has reached
            highest_reached_threshold = 0
            for threshold in POINT_THRESHOLDS:
                if total_points >= threshold:
                    highest_reached_threshold = threshold
                else:
                    break
            
            if highest_reached_threshold == 0:
                continue
            
            # Check if we've already sent notification for this threshold
            cur = await self.db.execute("""
                SELECT threshold FROM threshold_notifications 
                WHERE user_id = ? AND threshold = ?
            """, (user_id, highest_reached_threshold))
            
            existing_notification = await cur.fetchone()
            
            if not existing_notification:
                # Send notification for this threshold
                await self.send_threshold_notifications(user_id, total_points, highest_reached_threshold, NOTIFICATION_ROLES)
                
                # Record that we sent the notification
                for guild in self.bot.guilds:  # Record for all guilds the bot is in
                    await self.db.execute("""
                        INSERT OR IGNORE INTO threshold_notifications 
                        (user_id, threshold, total_points, notification_sent_at, guild_id)
                        VALUES (?, ?, ?, ?, ?)
                    """, (user_id, highest_reached_threshold, total_points, self.get_time(), guild.id))
                
                notifications_sent += 1
        
        await self.db.commit()
        
        if notifications_sent > 0:
            print(f"Sent {notifications_sent} threshold notifications")

    async def send_threshold_notifications(self, user_id: int, total_points: int, threshold: int, notification_roles: list):
        """Post a notification to the staff chat channel about a user reaching a threshold"""
        user = self.bot.get_user(user_id)
        if not user:
            print(f"Could not find user {user_id} for threshold notification")
            return

        # Create notification embed
        embed = discord.Embed(
            title="🎉 Point Threshold Reached!",
            color=COLOR,
            timestamp=self.get_time()
        )
        embed.add_field(name="User", value=f"{user.display_name} ({user.mention})", inline=True)
        embed.add_field(name="Threshold Reached", value=f"{threshold:,} points", inline=True)
        embed.add_field(name="Current Total", value=f"{total_points:,} points", inline=True)
        embed.set_thumbnail(url=user.display_avatar.url)
        embed.set_footer(text="Daily Threshold Check", icon_url=self.bot.user.display_avatar.url)

        # Get all staff members to mention
        staff_mentions = set()

        for guild in self.bot.guilds:
            try:
                for role_name in notification_roles:
                    role = discord.utils.get(guild.roles, name=role_name)
                    if role:
                        for member in role.members:
                            if not member.bot:
                                staff_mentions.add(member.mention)
            except Exception as e:
                print(f"Error getting staff members from guild {guild.name}: {e}")

        mentions_text = " ".join(staff_mentions) if staff_mentions else ""

        # Find and send to staff chat channel
        notifications_sent = 0

        for guild in self.bot.guilds:
            try:
                staff_channel = guild.get_channel(STAFF_CHAT_CHANNEL_ID)
                if staff_channel:
                    if mentions_text:
                        await staff_channel.send(content=mentions_text, embed=embed)
                    else:
                        await staff_channel.send(embed=embed)
                    notifications_sent += 1
                    break  # Only send to one channel (first found)
            except Exception as e:
                print(f"Error sending to staff channel in guild {guild.name}: {e}")

        if notifications_sent > 0:
            print(f"Threshold notification sent to staff chat for {user.display_name} ({threshold} points)")
        else:
            print(f"Could not find staff chat channel (ID: {STAFF_CHAT_CHANNEL_ID}) for threshold notification")

    def get_embed(self):
        embed = discord.Embed(color=COLOR)
        embed.set_footer(text=self.bot.user.name, icon_url=self.bot.user.display_avatar.url)
        embed.set_image(url='attachment://bar.png')
        file = discord.File('bar.png', filename='bar.png')
        return embed, file
    
    def get_time(self):
        return datetime.datetime.now(datetime.timezone.utc)
    
    def get_user_display_name(self, user_id: int, guild: discord.Guild = None) -> str:
        """Get user's server nickname or fallback to display name"""
        user = self.bot.get_user(user_id)
        if not user:
            return f"Unknown User ({user_id})"
        
        if guild:
            # Try to get the member from the guild to access nickname
            try:
                member = guild.get_member(user_id)
                if member and member.nick:
                    return member.nick  # Server nickname
                elif member:
                    return member.display_name  # Global display name
            except:
                pass
        
        return user.display_name  # Fallback to global display name  
    
    async def get_user_display_name_async(self, user_id: int, guild: discord.Guild = None) -> str:
        """Async version to get user's server nickname"""
        user = self.bot.get_user(user_id)
        if not user:
            return f"Unknown User ({user_id})"
        
        if guild:
            try:
                member = guild.get_member(user_id) or await guild.fetch_member(user_id)
                if member and member.nick:
                    return member.nick  # Server nickname
                elif member:
                    return member.display_name  # Global display name
            except:
                pass
        
        return user.display_name  # Fallback

    # USER COMMANDS (available to everyone)
    @discord.app_commands.command(name="submit-points", description="Submit points for approval")
    @discord.app_commands.describe(
        users="User(s) to award points to. Be sure to include yourself!",
        amount="Amount of points", 
        reason="Reason for the points", 
        proof1="Primary proof (required)",
        proof2="Additional proof (optional)",
        proof3="Additional proof (optional)",
        proof4="Additional proof (optional)"
    )
    async def points_submit(self, 
                            interaction: discord.Interaction, 
                            users: str,
                            amount: int, 
                            reason: str, 
                            proof1: discord.Attachment,
                            proof2: discord.Attachment = None,
                            proof3: discord.Attachment = None,
                            proof4: discord.Attachment = None):
        await interaction.response.defer(ephemeral=True)
        embed, file = self.get_embed()
        
        # Collect all provided attachments
        attachments = [proof1]
        if proof2: attachments.append(proof2)
        if proof3: attachments.append(proof3)
        if proof4: attachments.append(proof4)
        
        # Validate all attachments are images
        for i, proof in enumerate(attachments, 1):
            if not proof.content_type or not proof.content_type.startswith('image'):
                embed.description = f"Proof {i} must be an image."
                await interaction.followup.send(embed=embed)
                return
        
        if len(reason) > 50:
            embed.description = "Reason must be 50 characters or less."
            await interaction.followup.send(embed=embed)
            return
        
        # Build the target list 
        targets = []
        for token in users.split():
            token = token.strip('<@!>')
            try:
                member = await interaction.guild.fetch_member(int(token))
                if not member.bot:
                    targets.append(member)
            except Exception:
                pass

        if not targets:
            embed.description = "No valid members found in `users` field. Make sure to @mention them."
            await interaction.followup.send(embed=embed)
            return
            
        embed.description = (
            f"Your request to submit `{amount:,}` points for {len(targets)} member(s) "
            f"has been received with {len(attachments)} proof image(s). Please wait for approval."
        )        
        await interaction.followup.send(embed=embed, file=file)

        # Create submission embed
        embed, file = self.get_embed()
        embed.title = "Points Submission"
        embed.add_field(name="Submitted By", value=interaction.user.mention, inline=True)
        embed.add_field(name="Amount Each", value=f"{amount:,}", inline=True)
        embed.add_field(name="Reason", value=f'```{reason}```', inline=False)
        embed.add_field(name="Members", value=", ".join(m.mention for m in targets), inline=False)
        embed.add_field(name="Proof Images", value=f"{len(attachments)} image(s) attached", inline=False)
        
        # Set the first image as the main embed image
        embed.set_image(url='attachment://image1.png')

        # Convert all attachments to files
        files = []
        for i, proof in enumerate(attachments, 1):
            proof_file = await proof.to_file(filename=f'image{i}.png')
            files.append(proof_file)

        if channel := interaction.guild.get_channel(POINTS_SUBMISSION_CHANNEL_ID):
            await channel.send(embed=embed, files=files, view=self.get_submission_view())

    def get_submission_view(self, disabled = False):
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Approve", style=discord.ButtonStyle.gray, custom_id="points|approve", emoji="✅", disabled=disabled))
        view.add_item(discord.ui.Button(label="Deny", style=discord.ButtonStyle.gray, custom_id="points|deny", emoji="❌", disabled=disabled))
        return view

    @discord.app_commands.command(name="check-points", description="Check your points or another user's points")
    @discord.app_commands.describe(user="User to check points for (optional)")
    async def check_points(self, interaction: discord.Interaction, user: discord.User = None):
        await interaction.response.defer(ephemeral=True)
        target_user = user if user else interaction.user
        embed = await self.get_profile(target_user, interaction.guild)
        
        if user and user != interaction.user:
            # Use server nickname for title
            display_name = await self.get_user_display_name_async(user.id, interaction.guild)
            embed.title = f"{display_name}'s Points"
        
        await interaction.followup.send(embed=embed)
    
    async def get_profile(self, user: discord.User, guild: discord.Guild=None):
        embed, file = self.get_embed()
        embed.title = "Points"

        # Get total points
        cur = await self.db.execute("SELECT SUM(amount) FROM points WHERE user_id = ?", (user.id,))
        res = await cur.fetchone()
        total_points = res[0] if res and res[0] is not None else 0

        # Get recent history
        cur = await self.db.execute("SELECT amount, reason, stamp FROM points WHERE user_id = ? ORDER BY stamp DESC LIMIT 20", (user.id,))
        history_data = await cur.fetchall()

        # Build history string
        history = ""
        for amount, reason, stamp in history_data:
            timestamp = int(datetime.datetime.fromisoformat(stamp).timestamp())
            history += f"- `{amount:,} Points` for **{reason}** on **<t:{timestamp}:f>**\n"

        embed.description = f"Total Points: **{total_points:,}**"
        if history:
            embed.description += "\n\n**Recent History:**\n" + history

        return embed

    @discord.app_commands.command(name="points-leaderboard", description="View the points leaderboard")
    async def points_leaderboard(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        embed, file = self.get_embed()
        embed.title = "Points Leaderboard"
        
        cur = await self.db.execute("SELECT user_id, SUM(amount) as total FROM points GROUP BY user_id HAVING total > 0 ORDER BY total DESC LIMIT 20")
        results = await cur.fetchall()
        
        if not results:
            embed.description = "```No points submitted yet.```"
        else:
            leaderboard = ""
            for i, (user_id, total) in enumerate(results, 1):
                display_name = await self.get_user_display_name_async(user_id, interaction.guild)
                leaderboard += f"`{i:2d}.` {display_name} | `{total:,} Points`\n"
            embed.description = leaderboard
            
        await interaction.followup.send(embed=embed, file=file)

    def has_admin_permissions(self, member: discord.Member) -> bool:
        if member.guild_permissions.administrator:
            return True
        
        member_roles = [role.name.lower() for role in member.roles]
        authorized_roles = [role.lower() for role in AUTHORIZED_ADMIN_ROLES]

        for auth_role in authorized_roles:
            if auth_role in member_roles:
                return True
    
        return False
    
    def admin_or_events_team():
        def predicate(interaction: discord.Interaction):
            if not interaction.guild:
                return False
            
            # Check if user has administrator permissions
            if interaction.user.guild_permissions.administrator:
                return True
            
            # Check authorized roles
            member_roles = [role.name.lower() for role in interaction.user.roles]
            authorized_roles = [role.lower() for role in AUTHORIZED_ADMIN_ROLES]

            for auth_role in authorized_roles:
                if auth_role in member_roles:
                    return True
            
            return False
        
        return discord.app_commands.check(predicate)
        
    # ADMIN COMMANDS (for admins and events team)
    @discord.app_commands.command(name="add-points", description="Add points to one or more users")
    @admin_or_events_team()
    @discord.app_commands.describe(users="User(s) to add points to", 
                                   amount="Amount of points", 
                                   reason="Reason for the points")
    async def add_points(
                    self, 
                    interaction: discord.Interaction, 
                    users: str, 
                    amount: int, 
                    reason: str):
        await interaction.response.defer(ephemeral=True)
        embed, file = self.get_embed()
        amount = abs(amount)

        targets = []
        for token in users.split():
            token = token.strip('<@!>')
            try:
                member = await interaction.guild.fetch_member(int(token))
                if not member.bot:
                    targets.append(member)
            except Exception:
                pass
        
        if not targets:
            embed.description = "No valid members found in the `users` field."
            await interaction.followup.send(embed=embed, file=file)
            return

        for member in targets:
            await self.db.execute("INSERT INTO points (user_id, amount, reason, stamp) VALUES (?, ?, ?, ?)", 
                                  (member.id, amount, reason, self.get_time()))
            await self.add_logs(member.id, "add", interaction.user.id, amount, reason)

        await self.db.commit()
        embed.description = (
            f"Successfully **added `{amount:,}` points** to "
            f"{', '.join(m.mention for m in targets)}"
        )
        await interaction.followup.send(embed=embed, file=file)
    
    @discord.app_commands.command(name="remove-points", description="Remove points from one or more users")
    @admin_or_events_team()
    @discord.app_commands.describe(users="User(s) to remove points from", 
                                   amount="Amount of points", 
                                   reason="Reason for the points")
    async def remove_points(
                        self, 
                        interaction: discord.Interaction, 
                        users: str, 
                        amount: int, 
                        reason: str):
        await interaction.response.defer(ephemeral=True)
        embed, file = self.get_embed()
        amount = abs(amount)

        targets = []
        for token in users.split():
            token = token.strip('<@!>')
            try:
                member = await interaction.guild.fetch_member(int(token))
                if not member.bot:
                    targets.append(member)
            except Exception:
                pass

        if not targets:
            embed.description = "No valid members found in `users` field."
            await interaction.followup.send(embed=embed, file=file)
            return
        
        for member in targets:
            await self.db.execute("INSERT INTO points (user_id, amount, reason, stamp) VALUES (?, ?, ?, ?)", 
                                  (member.id, -amount, reason, self.get_time()))
            await self.add_logs(member.id, "remove", interaction.user.id, amount, reason)

        await self.db.commit()
        embed.description = (
            f"Successfully **removed `{amount:,}` points** from "
            f"{', '.join(m.mention for m in targets)}"
        )
        await interaction.followup.send(embed=embed, file=file)
        

    @discord.app_commands.command(name="check-user-points", description="Check any user's points (admin only)")
    @admin_or_events_team()
    @discord.app_commands.describe(user="User to view points for")
    async def check_user_points(self, interaction: discord.Interaction, user: discord.User):
        await interaction.response.defer(ephemeral=True)
        embed = await self.get_profile(user, interaction.guild)
        display_name = await self.get_user_display_name_async(user.id, interaction.guild)
        embed.title = f"{display_name}'s Points"
        await interaction.followup.send(embed=embed)
    
    @discord.app_commands.command(name="check-all-points", description="View points for all users with pagination")
    @admin_or_events_team()
    @discord.app_commands.describe(sort="Sort order for the results", filter_zero="Whether to exclude users with 0 points")
    @discord.app_commands.choices(sort=[
        discord.app_commands.Choice(name="Highest to Lowest", value="desc"),
        discord.app_commands.Choice(name="Lowest to Highest", value="asc"),
        discord.app_commands.Choice(name="Most Recent Activity", value="recent"),
        discord.app_commands.Choice(name="Alphabetical", value="alpha")
    ])
    async def check_all_points(self, interaction: discord.Interaction, sort: str = "desc", filter_zero: bool = True):
        await interaction.response.defer()  # Not ephemeral - persistent message
        embed, view = await self.get_all_users_points(0, sort, filter_zero, interaction.guild)
        await interaction.followup.send(embed=embed, view=view)

    async def get_all_users_points(self, page: int, sort_order: str = "desc", filter_zero: bool = True, guild: discord.Guild = None):
        """Get paginated view of all users' points"""
        ITEMS_PER_PAGE = 15
        MAX_TOTAL_ITEMS = 1000
        offset = page * ITEMS_PER_PAGE
        
        if offset >= MAX_TOTAL_ITEMS:
            embed, file = self.get_embed()
            embed.title = "Points - All Users"
            embed.description = "```No more data available (maximum 1000 items).```"
            embed.set_footer(text="Page 1/1")
            return embed, discord.ui.View()

        # Build query based on sort order
        base_query = "SELECT user_id, SUM(amount) as total FROM points GROUP BY user_id"
        if filter_zero:
            base_query += " HAVING total > 0"
        
        if sort_order == "desc":
            query = base_query + " ORDER BY total DESC"
        elif sort_order == "asc":
            query = base_query + " ORDER BY total ASC"
        elif sort_order == "recent":
            query = base_query + " ORDER BY MAX(stamp) DESC"
        else:  # alpha
            query = base_query + " ORDER BY user_id"
        
        # Get total count
        count_query = f"SELECT COUNT(*) FROM ({query} LIMIT {MAX_TOTAL_ITEMS})"
        cur = await self.db.execute(count_query)
        total_count = (await cur.fetchone())[0]
        
        # Get page data
        query += f" LIMIT {ITEMS_PER_PAGE} OFFSET {offset}"
        cur = await self.db.execute(query)
        results = await cur.fetchall()

        # Handle alphabetical sorting by server nicknames
        if sort_order == "alpha":
            user_data = []
            for user_id, total in results:
                display_name = await self.get_user_display_name_async(user_id, guild)
                user_data.append((user_id, total, display_name))
            user_data.sort(key=lambda x: x[2].lower())
            results = [(user_id, total) for user_id, total, _ in user_data]

        total_pages = min(-(-total_count // ITEMS_PER_PAGE), MAX_TOTAL_ITEMS // ITEMS_PER_PAGE)
        
        # Create embed
        embed, file = self.get_embed()
        embed.title = "Points - All Users"
        
        sort_names = {"desc": "Highest to Lowest", "asc": "Lowest to Highest", "recent": "Most Recent Activity", "alpha": "Alphabetical"}
        embed.add_field(name="Sort Order", value=sort_names[sort_order], inline=True)
        embed.add_field(name="Filter Zero Points", value="Yes" if filter_zero else "No", inline=True)
        embed.set_footer(text=f"Page {page + 1}/{total_pages} • {total_count} total users")
        
        if not results:
            embed.description = "```No users found with the current filters.```"
            return embed, discord.ui.View()

        # Build description using server nicknames
        desc = ""
        start_rank = offset + 1
        for i, (user_id, total) in enumerate(results, start=start_rank):
            user_name = await self.get_user_display_name_async(user_id, guild)
            if len(user_name) > 20:
                user_name = user_name[:17] + "..."
            desc += f"`{i:2d}.` {user_name:<20} | `{total:,} pts`\n"
        
        embed.description = f"```\n{desc}```"
        
        # Create navigation view
        view = discord.ui.View(timeout=300)
        view.add_item(discord.ui.Button(label="◀ Previous", style=discord.ButtonStyle.gray, custom_id=f"viewall|prev|{page}|{sort_order}|{filter_zero}", disabled=page == 0))
        view.add_item(discord.ui.Button(label="Next ▶", style=discord.ButtonStyle.gray, custom_id=f"viewall|next|{page}|{sort_order}|{filter_zero}", disabled=page >= total_pages - 1))
        view.add_item(discord.ui.Button(label="Change Sort", style=discord.ButtonStyle.secondary, custom_id=f"viewall|sort|{page}|{sort_order}|{filter_zero}", emoji="🔄"))
        view.add_item(discord.ui.Button(label="Toggle Filter", style=discord.ButtonStyle.secondary, custom_id=f"viewall|filter|{page}|{sort_order}|{filter_zero}", emoji="🔍"))
        
        return embed, view
    

    async def add_logs(self, user_id: int, action: str, action_by: int, amount: int, reason: str, reference: str = ''):
        await self.db.execute("INSERT INTO logs (user_id, action, action_by, amount, reason, reference, stamp) VALUES (?, ?, ?, ?, ?, ?, ?)", (user_id, action, action_by, amount, reason, reference, self.get_time(),))
        await self.db.commit()

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type == discord.InteractionType.component:
            if interaction.data.get('custom_id', '').startswith('points|'):
                action = interaction.data['custom_id'].split('|')[1]
                
                # Get the original submitter ID from the embed (field 0 is "Submitted By")
                submitter_field = interaction.message.embeds[0].fields[0].value
                if "API Automation (ID:" in submitter_field:
                    # Extract ID from "API Automation (ID: 123456789)"
                    submitter_id = int(submitter_field.split("ID: ")[1].rstrip(")"))
                else:
                    # Regular user mention format "<@123456789>"
                    submitter_id = int(submitter_field.strip('<@!>'))                
                
                amount = int(interaction.message.embeds[0].fields[1].value.replace(',', ''))
                reason = interaction.message.embeds[0].fields[2].value.strip('```')  # Remove code block formatting

                if action == 'approve':
                    await interaction.response.defer(ephemeral=True)
                    await interaction.message.edit(view=self.get_submission_view(disabled=True))

                    # Parse "Members" field from embed
                    members_field = interaction.message.embeds[0].fields[3].value  # "Members"
                    member_ids = [int(m.strip('<@!>')) for m in members_field.split(', ')]

                    for uid in member_ids:
                        await self.db.execute(
                            "INSERT INTO points (user_id, amount, reason, stamp) VALUES (?, ?, ?, ?)",
                            (uid, amount, reason, self.get_time())
                        )
                        await self.add_logs(uid, "approve", interaction.user.id, amount, reason, interaction.message.jump_url)

                    await self.db.commit()

                    # DM the original submitter (not the approver)
                    try:
                        submitter = self.bot.get_user(submitter_id)
                        if submitter:
                            embed, file = self.get_embed()
                            embed.description = (
                                f"Your request to submit `{amount:,}` points has been approved "
                                f"for {len(member_ids)} member(s)!"
                            )
                            embed.add_field(name="Approved by", value=interaction.user.mention, inline=True)
                            embed.add_field(name="Reason", value=reason, inline=False)
                            await submitter.send(embed=embed, file=file)
                    except discord.Forbidden:
                        # User has DMs disabled, log this or handle silently
                        print(f"Could not DM user {submitter_id} - DMs may be disabled")
                    except Exception as e:
                        print(f"Error sending DM to submitter {submitter_id}: {e}")

                    # Send confirmation to the approver
                    embed, file = self.get_embed()
                    embed.description = f"Successfully approved submission for `{amount:,}` points to {len(member_ids)} member(s)."
                    await interaction.followup.send(embed=embed, file=file)

                elif action == 'deny':
                    await interaction.response.send_modal(DenyReasonModal(custom_id=f'deny|{submitter_id}|{amount}'))
            
            if interaction.data.get('custom_id', '').startswith('viewall|'):
                if not self.has_admin_permissions(interaction.user):
                    await interaction.response.send_message("You don't have permission to use this.", ephemeral=True)
                    return
                
                await interaction.response.defer()
                parts = interaction.data['custom_id'].split('|')
                action, current_page, sort_order, filter_zero = parts[1], int(parts[2]), parts[3], parts[4] == 'True'
                
                if action == 'prev':
                    page = current_page - 1
                elif action == 'next':
                    page = current_page + 1
                elif action == 'sort':
                    # Cycle through sort options
                    sort_cycle = {"desc": "asc", "asc": "recent", "recent": "alpha", "alpha": "desc"}
                    sort_order = sort_cycle[sort_order]
                    page = 0  # Reset to first page
                elif action == 'filter':
                    filter_zero = not filter_zero
                    page = 0  # Reset to first page
                else:
                    page = current_page
                
                embed, view = await self.get_all_users_points(page, sort_order, filter_zero, interaction.guild)
                await interaction.edit_original_response(embed=embed, view=view)

        elif interaction.type == discord.InteractionType.modal_submit:
            if interaction.data['custom_id'].startswith('deny|'):
                reference = interaction.message.jump_url
                await interaction.message.edit(view=self.get_submission_view(disabled=True))
                
                await interaction.response.defer(ephemeral=True)
                _, submitter_id, amount = interaction.data['custom_id'].split('|')
                submitter_id = int(submitter_id)
                amount = int(amount)
                deny_reason = interaction.data['components'][0]['components'][0]['value'].strip()
                
                await self.add_logs(submitter_id, "deny", interaction.user.id, amount, deny_reason, reference)
                
                # DM the original submitter (not the denier)
                try:
                    submitter = self.bot.get_user(submitter_id)
                    if submitter:
                        embed, file = self.get_embed()
                        embed.description = f"Your request to submit `{amount:,}` points has been denied."
                        embed.add_field(name="Denied by", value=interaction.user.mention, inline=True)
                        embed.add_field(name="Reason", value=deny_reason, inline=False)
                        await submitter.send(embed=embed, file=file)
                except discord.Forbidden:
                    print(f"Could not DM user {submitter_id} - DMs may be disabled")
                except Exception as e:
                    print(f"Error sending DM to submitter {submitter_id}: {e}")

                # Send confirmation to the denier
                embed, file = self.get_embed()
                embed.description = f"Successfully denied submission for `{amount:,}` points."
                await interaction.followup.send(embed=embed, file=file)

    @discord.app_commands.command(name="logs", description="View logs of points actions")
    @admin_or_events_team()
    @discord.app_commands.describe(user="User to view logs for", date_range="Date range for logs (MM-DD-YYYY - MM-DD-YYYY)", action_type="Type of action (add/remove/approve/deny)", staff_member="Staff member who performed the action")
    @discord.app_commands.choices(action_type=[
        discord.app_commands.Choice(name="Add", value="add"),
        discord.app_commands.Choice(name="Remove", value="remove"),
        discord.app_commands.Choice(name="Approve", value="approve"),
        discord.app_commands.Choice(name="Deny", value="deny")
    ])
    async def logs(self, interaction: discord.Interaction, user: discord.User = None, date_range: str = None, action_type: str = None, staff_member: discord.User = None):
        await interaction.response.defer(ephemeral=True)
        if date_range:
            try:
                start_date, end_date = date_range.split(' - ')
                start_date = datetime.datetime.strptime(start_date.strip(), '%m-%d-%Y')
                end_date = datetime.datetime.strptime(end_date.strip(), '%m-%d-%Y')
                date_range = f"{start_date.strftime('%Y-%m-%d')} - {end_date.strftime('%Y-%m-%d')}"
            except:
                embed, file = self.get_embed()
                embed.description = "Invalid date range format. Use MM-DD-YYYY - MM-DD-YYYY."
                await interaction.followup.send(embed=embed, file=file)
                return
        
        embed, file, view = await self.get_log_pages(0, user_id=user.id if user else 0, date_range=date_range if date_range else '', action_type=action_type if action_type else '', staff_member_id=staff_member.id if staff_member else 0)
        await interaction.followup.send(embed=embed, file=file, view=view)
        
    async def get_log_pages(self, page: int, user_id: int, date_range: str, action_type: str, staff_member_id: int):
        query = "SELECT * FROM logs"
        params = []
        conditions = []

        if user_id:
            conditions.append("user_id = ?")
            params.append(user_id)

        if date_range:
            start_date, end_date = date_range.split(' - ')
            conditions.append("DATE(stamp) >= DATE(?) AND DATE(stamp) <= DATE(?)")
            params.append(start_date)
            params.append(end_date)
        
        if action_type:
            conditions.append("action = ?")
            params.append(action_type)
        
        if staff_member_id:
            conditions.append("action_by = ?")
            params.append(staff_member_id)
        
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        
        query += " ORDER BY stamp DESC"

        cur = await self.db.execute(query, params)
        logs = await cur.fetchall()

        total_pages = -(-len(logs) // 10)

        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Previous", style=discord.ButtonStyle.gray, custom_id=f"logs|prev|{page}|{user_id}|{date_range}|{action_type}|{staff_member_id}", disabled=page == 0))
        view.add_item(discord.ui.Button(label="Next", style=discord.ButtonStyle.gray, custom_id=f"logs|next|{page}|{user_id}|{date_range}|{action_type}|{staff_member_id}", disabled=page >= total_pages - 1))

        embed, file = self.get_embed()
        embed.title = "Points Logs"
        embed.set_footer(text=f"Page {page + 1}/{total_pages}")
        
        desc = ""
        i = page * 10
        for item in logs[page * 10:(page + 1) * 10]:
            i += 1
            id, user_id, action, action_by, amount, reason, reference, stamp = item
            user = self.bot.get_user(user_id)
            action_by_user = self.bot.get_user(action_by)
            desc += f"`{i}: `User: `{user.display_name if user else user_id}` | Action: `{action}` | By: `{action_by_user.display_name if action_by_user else action_by}` | Amount: `{amount:,}` |{f' [Reference]({reference}) |' if reference else ''} <t:{int(datetime.datetime.fromisoformat(stamp).timestamp())}:f>\n```Reason: {reason}```\n\n"
        
        if not desc:
            desc = "```No logs found!```"
        
        embed.description = desc
        return embed, file, view

    # ADMIN COMMAND to manually trigger threshold check
    @discord.app_commands.command(name="check-thresholds", description="Manually run the threshold notification check (admin only)")
    async def manual_threshold_check(self, interaction: discord.Interaction):
        if not self.has_admin_permissions(interaction.user):
            embed, file = self.get_embed()
            embed.description = "You don't have permission to use this command."
            await interaction.response.send_message(embed=embed, file=file, ephemeral=True)
            return
        
        await interaction.response.defer(ephemeral=True)
        
        try:
            await self.check_threshold_notifications()
            embed, file = self.get_embed()
            embed.description = "✅ Threshold notification check completed successfully!"
            await interaction.followup.send(embed=embed, file=file)
        except Exception as e:
            embed, file = self.get_embed()
            embed.description = f"❌ Error running threshold check: {str(e)}"
            await interaction.followup.send(embed=embed, file=file)

    # ADMIN COMMAND to view threshold notification history
    @discord.app_commands.command(name="threshold-history", description="View threshold notification history (admin only)")
    @discord.app_commands.describe(user="User to check threshold history for")
    async def threshold_history(self, interaction: discord.Interaction, user: discord.User = None):
        if not self.has_admin_permissions(interaction.user):
            embed, file = self.get_embed()
            embed.description = "You don't have permission to use this command."
            await interaction.response.send_message(embed=embed, file=file, ephemeral=True)
            return
        
        await interaction.response.defer(ephemeral=True)
        
        query = """
            SELECT user_id, threshold, total_points, notification_sent_at 
            FROM threshold_notifications 
        """
        params = []
        
        if user:
            query += " WHERE user_id = ?"
            params.append(user.id)
        
        query += " ORDER BY notification_sent_at DESC LIMIT 50"
        
        cur = await self.db.execute(query, params)
        notifications = await cur.fetchall()
        
        embed, file = self.get_embed()
        embed.title = f"Threshold Notification History{f' - {user.display_name}' if user else ''}"
        
        if not notifications:
            embed.description = "No threshold notifications found."
        else:
            desc = ""
            for user_id, threshold, total_points, sent_at in notifications:
                notification_user = self.bot.get_user(user_id)
                user_name = notification_user.display_name if notification_user else f"Unknown ({user_id})"
                timestamp = int(datetime.datetime.fromisoformat(sent_at).timestamp())
                desc += f"**{user_name}** reached `{threshold:,}` points (total: `{total_points:,}`) - <t:{timestamp}:f>\n"
            
            embed.description = desc
        
        await interaction.followup.send(embed=embed, file=file)


async def setup(bot):
    await bot.add_cog(Manager(bot))


class DenyReasonModal(discord.ui.Modal, title="Deny"):
    def __init__(self, custom_id: str):
        super().__init__()
        self.custom_id = custom_id

        self.add_item(discord.ui.TextInput(label="Reason", required=True, max_length=50, style=discord.TextStyle.long))
