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

from config import COLOR, POINTS_SUBMISSION_CHANNEL_ID, AUTHORIZED_ADMIN_ROLES

# Add these to your config.py file:
# POINT_THRESHOLDS = [25, 100, 200, 300, 425, 550, 700, 850]
# NOTIFICATION_ROLES = ["Lead Governor", "Governor", "Administrator"]  # Role names to notify
# CRON_TIME_HOUR = 9  # Hour of day to run the check (24-hour format, UTC)
# CRON_TIME_MINUTE = 0  # Minute of the hour to run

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
        
        # Create table to track threshold notifications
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
        
        # Start the threshold check task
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

    @tasks.loop(time=datetime.time(hour=getattr(__import__('config'), 'CRON_TIME_HOUR', 9), 
                                   minute=getattr(__import__('config'), 'CRON_TIME_MINUTE', 0)))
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
        try:
            from config import POINT_THRESHOLDS, NOTIFICATION_ROLES
        except ImportError:
            # Default values if not in config
            POINT_THRESHOLDS = [25, 100, 200, 300, 425, 550, 700, 850]
            NOTIFICATION_ROLES = ["Lead Governor", "Governor", "Administrator"]
            print("Warning: POINT_THRESHOLDS and NOTIFICATION_ROLES not found in config, using defaults")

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
                # Send notifications for this threshold
                await self.send_threshold_notifications(user_id, total_points, highest_reached_threshold, NOTIFICATION_ROLES)
                
                # Record that we sent the notification
                for guild in self.bot.guilds:  # Send for all guilds the bot is in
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
        """Send DM notifications to staff members about a user reaching a threshold"""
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
        
        # Get all staff members to notify
        staff_members = set()
        
        for guild in self.bot.guilds:
            try:
                for role_name in notification_roles:
                    role = discord.utils.get(guild.roles, name=role_name)
                    if role:
                        for member in role.members:
                            if not member.bot:
                                staff_members.add(member)
            except Exception as e:
                print(f"Error getting staff members from guild {guild.name}: {e}")
        
        # Send DMs to staff members
        successful_notifications = 0
        failed_notifications = 0
        
        for staff_member in staff_members:
            try:
                await staff_member.send(embed=embed)
                successful_notifications += 1
            except discord.Forbidden:
                failed_notifications += 1
                print(f"Could not DM {staff_member.display_name} - DMs may be disabled")
            except Exception as e:
                failed_notifications += 1
                print(f"Error sending threshold notification to {staff_member.display_name}: {e}")
        
        print(f"Threshold notification for {user.display_name} ({threshold} points): {successful_notifications} sent, {failed_notifications} failed")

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
            display_name = await