# config.py

# =========================
# General Configuration
# =========================

# Discord embed / bot color
COLOR = 0x5865F2


# =========================
# Channel Configuration
# =========================

# Channel where users submit point requests
POINTS_SUBMISSION_CHANNEL_ID = 123456789012345678

# Staff-only chat channel
STAFF_CHAT_CHANNEL_ID = 123456789012345678


# =========================
# Role Configuration
# =========================

# Roles authorized to approve/deny point submissions
AUTHORIZED_ADMIN_ROLES = [
    123456789012345678,  # Admin
    123456789012345678,  # Staff
]

# Roles to notify when someone reaches a point threshold
NOTIFICATION_ROLES = {
    # Example:
    # 100: 123456789012345678,
    # 250: 123456789012345678,
    # 500: 123456789012345678,
}


# =========================
# Point Thresholds
# =========================

# Point milestones and the role awarded at each milestone
POINT_THRESHOLDS = {
    100: 123456789012345678,
    250: 123456789012345678,
    500: 123456789012345678,
    1000: 123456789012345678,
}


# =========================
# Scheduled Tasks
# =========================

# Time for daily/periodic cron task
# Uses 24-hour time
CRON_TIME_HOUR = 20
CRON_TIME_MINUTE = 0
