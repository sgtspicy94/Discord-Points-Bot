DISCORD POINTS BOT
===================

A Discord bot cog for managing a community points/rewards system, with
staff-approved submissions, leaderboards, per-user history, detailed
audit logs, and automated staff notifications when users hit point
milestones. Runs on discord.py with an aiosqlite backend.


FEATURES
--------
- User-submitted point requests with proof images, routed to a staff
  approval channel with Approve/Deny buttons
- API-driven submission queue for automated/external point submissions
- Admin commands to directly add or remove points
- Personal and leaderboard point views
- Paginated "view all users" browser with sorting and filtering
- Full audit logging (who did what, when, and why) with search/filter
- DM notifications to submitters when their request is approved or denied
- Daily automated check that posts a staff chat notification whenever a
  user crosses a point milestone (25, 100, 200, 300, 425, 550, 700, 850)


REQUIREMENTS
------------
- discord.py (with app_commands / slash command support, and
  discord.ext.tasks)
- aiosqlite
- A config.py file (see CONFIGURATION below)
- A "bar.png" image file in the bot's working directory (used as a
  banner image on embeds)


CONFIGURATION
-------------
The cog imports the following from config.py:

  COLOR                       Hex/int color used for all embeds
  POINTS_SUBMISSION_CHANNEL_ID   Channel ID where submissions are posted
                                  for staff approval
  AUTHORIZED_ADMIN_ROLES      List of role names (strings) allowed to use
                                  admin commands, in addition to anyone
                                  with the Administrator permission
  POINT_THRESHOLDS            List of point milestones that trigger a
                                  staff notification
  NOTIFICATION_ROLES          List of role names (strings) to @mention
                                  when a threshold notification is posted
  STAFF_CHAT_CHANNEL_ID       Channel ID where threshold notifications
                                  are posted
  CRON_TIME_HOUR              Hour (0-23, UTC) the daily threshold check
                                  runs
  CRON_TIME_MINUTE            Minute (0-59) the daily threshold check
                                  runs

Example:

  COLOR = 0x5865F2
  POINTS_SUBMISSION_CHANNEL_ID = 123456789012345678
  AUTHORIZED_ADMIN_ROLES = ["Events Team", "Moderator"]
  POINT_THRESHOLDS = [25, 100, 200, 300, 425, 550, 700, 850]
  NOTIFICATION_ROLES = ["Lead Governor", "Governor", "Administrator"]
  STAFF_CHAT_CHANNEL_ID = 123456789012345679
  CRON_TIME_HOUR = 9
  CRON_TIME_MINUTE = 0

Getting a channel ID:
  a. Enable Developer Mode: User Settings > Advanced > Developer Mode
  b. Right-click the target channel
  c. Click "Copy Channel ID"

Note: NOTIFICATION_ROLES and AUTHORIZED_ADMIN_ROLES must match your
server's actual role names.


DATABASE
--------
On startup, the cog connects to data.db (SQLite) and creates four
tables if they don't already exist:

  points
    user_id, amount, reason, stamp
    One row per point award/deduction. A user's total is the SUM of
    their rows.

  logs
    id, user_id, action, action_by, amount, reason, reference, stamp
    Full audit trail of add/remove/approve/deny actions.

  submission_queue
    id, user_ids, amount, reason, proof_images, proof_filenames,
    submitter_id, guild_id, status, created_at, processed_at
    Holds submissions coming from an external API. A background loop
    polls this table every 30 seconds and posts pending entries to the
    submission channel for approval.

  threshold_notifications
    id, user_id, threshold, total_points, notification_sent_at, guild_id
    Tracks which user/threshold combinations have already triggered a
    staff notification, so each milestone is only announced once.


COMMANDS
--------

User commands (available to everyone):

  /submit-points
    Submit a request to award points to one or more users, with 1-4
    proof image attachments. Requires @mentioning target users, an
    amount, and a reason (50 characters max). Sent to the submission
    channel for staff approval via Approve/Deny buttons.

  /check-points [user]
    View your own point total and recent history, or optionally another
    user's (public info).

  /points-leaderboard
    View the top 20 users by total points.

Admin / Events Team commands (require Administrator permission or a
role listed in AUTHORIZED_ADMIN_ROLES):

  /add-points <users> <amount> <reason>
    Directly award points to one or more users, no approval needed.

  /remove-points <users> <amount> <reason>
    Directly deduct points from one or more users.

  /check-user-points <user>
    View any user's point total and history.

  /check-all-points [sort] [filter_zero]
    Paginated view of every user's points. Sort by highest-to-lowest,
    lowest-to-highest, most recent activity, or alphabetical. Includes
    Previous/Next, Change Sort, and Toggle Filter buttons.

  /logs [user] [date_range] [action_type] [staff_member]
    Search the audit log. Filter by user, a date range
    (MM-DD-YYYY - MM-DD-YYYY), action type (add/remove/approve/deny),
    or the staff member who performed the action. Paginated with
    Previous/Next buttons.

  /check-thresholds
    Manually run the point threshold check immediately, instead of
    waiting for the daily cron job.

  /threshold-history [user]
    View a log of past threshold notifications, optionally filtered by
    a specific user.


APPROVAL WORKFLOW
------------------
1. A user runs /submit-points (or an external system queues a
   submission via submission_queue).
2. An embed with the request details and proof images is posted to
   POINTS_SUBMISSION_CHANNEL_ID with Approve and Deny buttons.
3. On Approve:
   - Points are recorded for every mentioned member
   - The action is logged
   - The original submitter is DM'd a confirmation
   - The approver gets an ephemeral confirmation
4. On Deny:
   - A modal pops up asking the denier for a reason (required, 50
     characters max)
   - The denial is logged with a reference link back to the original
     message
   - The original submitter is DM'd the denial reason
   - The denier gets an ephemeral confirmation
5. In both cases, the Approve/Deny buttons on the original message are
   disabled to prevent double-processing.


THRESHOLD NOTIFICATION SYSTEM
-------------------------------
1. Once per day, at CRON_TIME_HOUR:CRON_TIME_MINUTE UTC, the bot sums
   every user's total points.
2. For each user, it finds the highest threshold they've reached (e.g.
   a user at 320 points has reached the 300 threshold, not 200).
3. It checks threshold_notifications to see if that exact user/
   threshold pair has already been announced.
4. If it's new, the bot:
   - Builds an embed showing the user, threshold reached, and current
     total points
   - Mentions all members holding any of the NOTIFICATION_ROLES
   - Posts it to STAFF_CHAT_CHANNEL_ID
   - Logs the notification so it's never sent again
5. Thresholds are evaluated cumulatively — if a user jumps from 0 to
   500 points in one submission, they're only notified for 425 (the
   highest threshold crossed), not every threshold in between.
6. If STAFF_CHAT_CHANNEL_ID is missing/invalid, or no channel is found
   in any guild the bot is in, the bot logs a warning and skips
   posting rather than crashing.
7. If no members hold any of the NOTIFICATION_ROLES, the embed is
   still posted, just without mentions.


DISPLAY NAMES
-------------
Wherever possible, the bot displays a user's server nickname instead of
their global Discord username, falling back to their global display
name if no nickname is set, and finally to "Unknown User (id)" if the
user can't be resolved at all.


NOTES / LIMITATIONS
--------------------
- Reasons are capped at 50 characters across all commands.
- check-all-points and logs cap out at 1000 total items / paginate in
  batches of 15 and 10 respectively.
- The submission channel must exist and be accessible to the bot, or
  submissions (including queued API ones) will silently fail to post
  (an error is printed to the console).
- DMs to submitters will fail silently (logged to console) if they have
  DMs disabled or have blocked the bot.
- has_admin_permissions() and the admin_or_events_team() check both
  compare role names against AUTHORIZED_ADMIN_ROLES.
- The threshold notification system searches all guilds the bot is in
  for the staff channel and role members, but only posts to the first
  matching channel found — intended for single-server setups.
```
