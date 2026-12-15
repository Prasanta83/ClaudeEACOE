"""Generate realistic-but-synthetic ITSM data. Fully deterministic.

Determinism: all randomness comes from a local random.Random(SEED), and all dates are
anchored to the fixed AS_OF date below (never datetime.now()). Re-running always yields
identical rows, so eval accuracy can be compared before/after later changes.

This module is pure data generation: no database, no encryption. Emails are returned
in PLAINTEXT (synthetic, @example.com); build_db.py encrypts them before insert.
"""
import random
from datetime import datetime, timedelta

SEED = 42
N_USERS = 160
N_AGENTS_PER_GROUP = 4
N_INCIDENTS = 3000
FIRST_INCIDENT_NUMBER = 10001

# Fixed "now" for the dataset. Tickets are opened in the 12 months before this date,
# so "last month" is always November 2026 regardless of when the build is run.
AS_OF = datetime(2026, 11, 30, 23, 59, 59)
WINDOW_START = datetime(2025, 12, 1, 0, 0, 0)

GROUPS = [
    "Service Desk",
    "Network Operations",
    "Desktop Support",
    "Application Support",
    "Identity & Access Management",
    "Database Administration",
    "Security Operations",
    "Infrastructure & Cloud",
]

FIRST_NAMES = [
    "Aarav", "Priya", "Liam", "Emma", "Noah", "Olivia", "Mateo", "Sofia", "Ethan", "Ava",
    "Arjun", "Meera", "Lucas", "Mia", "Oliver", "Isabella", "Rohan", "Ananya", "Daniel",
    "Chloe", "Kenji", "Yuki", "Fatima", "Omar", "Hannah", "Jonas", "Elena", "Marco",
    "Zoe", "Samuel", "Nina", "Viktor", "Leila", "Tomas", "Grace", "Henrik", "Isha", "Paulo",
]
LAST_NAMES = [
    "Sharma", "Patel", "Smith", "Johnson", "Garcia", "Martin", "Rossi", "Muller", "Nguyen",
    "Kim", "Singh", "Khan", "Dubois", "Silva", "Brown", "Wilson", "Taylor", "Anderson",
    "Kowalski", "Novak", "Haddad", "Tanaka", "Iyer", "Reddy", "Fischer", "Jensen", "Costa",
    "Moreau", "Ivanov", "Okafor", "Bennett", "Larsen", "Mehta", "Walker", "Hughes",
]
END_USER_DEPARTMENTS = [
    "Finance", "HR", "Sales", "Marketing", "Legal", "Operations", "Engineering", "Procurement",
]

# category -> (primary group, weight, {subcategory: [description templates]})
CATEGORIES = {
    "Network": ("Network Operations", 14, {
        "VPN": ["Cannot connect to VPN from home", "VPN drops every few minutes"],
        "Wi-Fi": ["Wi-Fi keeps disconnecting on floor 3", "Guest Wi-Fi not reachable"],
        "Connectivity": ["No network in meeting room", "Slow internet at branch office"],
    }),
    "Hardware": ("Desktop Support", 16, {
        "Laptop": ["Laptop will not boot", "Laptop battery drains within an hour"],
        "Printer": ["Printer offline", "Printer jams on every job"],
        "Peripherals": ["Monitor flickering", "Keyboard keys not responding"],
    }),
    "Software": ("Application Support", 18, {
        "Installation": ["Request to install design software", "Installer fails with error 1603"],
        "Licensing": ["License expired for analytics tool", "Need extra license seat"],
        "Application Crash": ["CRM application crashes on login", "ERP freezes when saving"],
    }),
    "Access & Identity": ("Identity & Access Management", 20, {
        "Password Reset": ["Forgot password, need reset", "Password reset link not working"],
        "Account Lockout": ["Account locked after failed attempts", "Locked out of SSO portal"],
        "Permissions": ["Need access to shared finance folder", "Request admin rights for tool"],
    }),
    "Email & Collaboration": ("Service Desk", 12, {
        "Outlook": ["Outlook not syncing", "Calendar invites not arriving"],
        "Teams": ["Teams cannot join meetings", "Teams chat messages delayed"],
        "Shared Mailbox": ["Cannot open shared mailbox", "Add user to shared mailbox"],
    }),
    "Database": ("Database Administration", 7, {
        "Performance": ["Reporting query running very slowly", "Database CPU spikes at noon"],
        "Backup": ["Nightly backup failed", "Restore request for deleted table"],
        "Access": ["Need read access to reporting database", "Database login failing"],
    }),
    "Security": ("Security Operations", 6, {
        "Phishing": ["Suspicious phishing email reported", "Clicked a link in a spam email"],
        "Malware": ["Antivirus flagged a file", "Laptop behaving strangely after download"],
        "Vulnerability": ["Patch required for critical vulnerability", "Outdated TLS on internal site"],
    }),
    "Infrastructure": ("Infrastructure & Cloud", 7, {
        "Server": ["Server unresponsive", "Disk space low on file server"],
        "Storage": ["Shared drive almost full", "Storage mount missing after reboot"],
        "Cloud VM": ["Cloud VM needs resize", "Cloud VM not reachable"],
    }),
}

PRIORITIES = ["1 - Critical", "2 - High", "3 - Moderate", "4 - Low"]
PRIORITY_WEIGHTS = [4, 16, 50, 30]  # most tickets routine, small minority Critical
SLA_TARGET_HOURS = {"1 - Critical": 4, "2 - High": 8, "3 - Moderate": 24, "4 - Low": 72}

# (impact, urgency) pairs consistent with each priority
IMPACT_URGENCY = {
    "1 - Critical": [("High", "High")],
    "2 - High": [("High", "Medium"), ("Medium", "High")],
    "3 - Moderate": [("Medium", "Medium"), ("High", "Low"), ("Low", "High")],
    "4 - Low": [("Medium", "Low"), ("Low", "Medium"), ("Low", "Low")],
}

STATUSES = ["New", "In Progress", "On Hold", "Resolved", "Closed", "Cancelled"]
# Status mix depends on ticket age: old tickets are almost all finished.
STATUS_WEIGHTS_BY_AGE = [
    (7,   [30, 35, 8, 15, 8, 4]),      # opened < 7 days before AS_OF
    (45,  [3, 20, 10, 25, 38, 4]),     # 7-45 days
    (10**6, [0, 2, 2, 4, 88, 4]),      # older
]
# Some groups resolve slower than others, so SLA breaches differ by group.
GROUP_SLOWNESS = [0.85, 1.35, 1.0, 1.15, 0.8, 1.25, 1.05, 1.4]

HOUR_WEIGHTS = [1, 1, 1, 1, 1, 1, 2, 4, 8, 10, 10, 9, 7, 9, 10, 9, 8, 6, 3, 2, 2, 1, 1, 1]


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _hours_between(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 3600.0


def _make_users(rng: random.Random):
    """Return (users, agents_by_group). User ids: agents first, then end users."""
    users = []
    agents_by_group = {gid: [] for gid in range(1, len(GROUPS) + 1)}
    used_emails = set()

    def new_person():
        while True:
            first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
            local = f"{first}.{last}".lower()
            email = f"{local}@example.com"
            n = 1
            while email in used_emails:
                n += 1
                email = f"{local}{n}@example.com"
            used_emails.add(email)
            return f"{first} {last}", email

    uid = 1
    for gid, gname in enumerate(GROUPS, start=1):
        for _ in range(N_AGENTS_PER_GROUP):
            name, email = new_person()
            users.append((uid, name, email, gname, 1))
            agents_by_group[gid].append(uid)
            uid += 1
    end_user_ids = []
    while uid <= N_USERS:
        name, email = new_person()
        users.append((uid, name, email, rng.choice(END_USER_DEPARTMENTS), 0))
        end_user_ids.append(uid)
        uid += 1
    return users, agents_by_group, end_user_ids


def _random_opened_at(rng: random.Random) -> datetime:
    span = int(_hours_between(WINDOW_START, AS_OF - timedelta(hours=1)) * 3600)
    base = WINDOW_START + timedelta(seconds=rng.randrange(span))
    hour = rng.choices(range(24), weights=HOUR_WEIGHTS)[0]
    dt = base.replace(hour=hour, minute=rng.randrange(60), second=rng.randrange(60))
    return min(dt, AS_OF - timedelta(hours=1))


def generate():
    """Return (groups, users, incidents) as lists of row tuples (emails in plaintext)."""
    rng = random.Random(SEED)

    groups = [(gid, name) for gid, name in enumerate(GROUPS, start=1)]
    group_id_by_name = {name: gid for gid, name in groups}
    service_desk_id = group_id_by_name["Service Desk"]

    users, agents_by_group, end_user_ids = _make_users(rng)

    cat_names = list(CATEGORIES)
    cat_weights = [CATEGORIES[c][1] for c in cat_names]

    opened_times = sorted(_random_opened_at(rng) for _ in range(N_INCIDENTS))

    incidents = []
    for i, opened in enumerate(opened_times):
        incident_id = f"INC{FIRST_INCIDENT_NUMBER + i:07d}"  # INC0010001, INC0010002, ...

        category = rng.choices(cat_names, weights=cat_weights)[0]
        primary_group, _, subcats = CATEGORIES[category]
        subcategory = rng.choice(list(subcats))
        short_description = rng.choice(subcats[subcategory])

        priority = rng.choices(PRIORITIES, weights=PRIORITY_WEIGHTS)[0]
        impact, urgency = rng.choice(IMPACT_URGENCY[priority])
        target = SLA_TARGET_HOURS[priority]

        # ~85% reach the category's specialist group; the rest sit with the Service Desk.
        group_id = group_id_by_name[primary_group] if rng.random() < 0.85 else service_desk_id
        caller_id = rng.choice(end_user_ids)

        age_days = _hours_between(opened, AS_OF) / 24.0
        for max_age, weights in STATUS_WEIGHTS_BY_AGE:
            if age_days < max_age:
                status = rng.choices(STATUSES, weights=weights)[0]
                break

        assigned_to_id = rng.choice(agents_by_group[group_id])
        if status == "New" and rng.random() < 0.25:
            assigned_to_id = None  # not yet picked up

        resolved_at = closed_at = None
        if status in ("Resolved", "Closed"):
            res_hours = target * rng.lognormvariate(-0.7, 0.6) * GROUP_SLOWNESS[group_id - 1]
            # A ticket can't be resolved after AS_OF: squeeze into the time available.
            res_hours = min(res_hours, _hours_between(opened, AS_OF) * rng.uniform(0.3, 0.9))
            resolved_dt = opened + timedelta(seconds=max(60, int(res_hours * 3600)))
            resolved_at = _fmt(resolved_dt)
            if status == "Closed":
                closed_dt = resolved_dt + timedelta(hours=rng.uniform(4, 7 * 24))
                closed_at = _fmt(min(closed_dt, AS_OF))
        elif status == "Cancelled":
            cancel_dt = opened + timedelta(hours=rng.uniform(1, 72))
            closed_at = _fmt(min(cancel_dt, AS_OF))

        # Precomputed SLA flag. Resolved/Closed: resolution time vs target.
        # Open tickets (New/In Progress/On Hold): elapsed time to AS_OF vs target
        # (simplification: On Hold does not pause the clock). Cancelled: never breached.
        if resolved_at is not None:
            elapsed = _hours_between(opened, datetime.strptime(resolved_at, "%Y-%m-%d %H:%M:%S"))
            sla_breached = int(elapsed > target)
        elif status == "Cancelled":
            sla_breached = 0
        else:
            sla_breached = int(_hours_between(opened, AS_OF) > target)

        reopen_count = 0
        if status in ("Resolved", "Closed"):
            reopen_count = rng.choices([0, 1, 2], weights=[90, 8, 2])[0]

        incidents.append((
            incident_id, short_description, category, subcategory, priority, impact, urgency,
            status, group_id, assigned_to_id, caller_id, _fmt(opened), resolved_at, closed_at,
            target, sla_breached, reopen_count,
        ))

    return groups, users, incidents


if __name__ == "__main__":
    g, u, inc = generate()
    print(f"{len(g)} groups, {len(u)} users, {len(inc)} incidents")
