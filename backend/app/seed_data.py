"""The synthetic demo set: seven invented accounts and twenty-four invented IT tickets.

This is the manifest the seed command creates and later recognises. Every address is under
example.com, which is reserved for examples. There is no password here.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Account:
    key: str
    email: str
    full_name: str
    role: str
    active: bool = True


ADMIN = Account("admin", "admin.demo@example.com", "Admin Demo", "admin")
LEAVER = "lina"  # IT support who resolves some tickets and is deactivated at the end

ACCOUNTS: tuple[Account, ...] = (
    ADMIN,
    Account("farid", "farid.demo@example.com", "Farid Demo", "it_support"),
    Account("mei", "mei.demo@example.com", "Mei Demo", "it_support"),
    Account(LEAVER, "lina.demo@example.com", "Lina Demo", "it_support", active=False),
    Account("aina", "aina.demo@example.com", "Aina Demo", "employee"),
    Account("ben", "ben.demo@example.com", "Ben Demo", "employee"),
    Account("chitra", "chitra.demo@example.com", "Chitra Demo", "employee"),
)

EMPLOYEES = tuple(a.key for a in ACCOUNTS if a.role == "employee")
PRIORITIES = ("low", "medium", "high", "urgent")

# What happens to a ticket after it is created. ("assign", who) is done by the administrator.
# The others are status changes: (actor, new status, note).
ADMIN_KEY = ADMIN.key


def _start(who: str):
    return (who, "in_progress", None)


def _resolve(who: str):
    return (who, "resolved", "Demo: fixed and checked with the requester.")


STORIES: dict[str, tuple] = {
    "unassigned": (),
    "assigned": (("assign", "farid"),),
    "working_farid": (("assign", "farid"), _start("farid")),
    "working_mei": (("assign", "mei"), _start("mei")),
    "reopened": (
        ("assign", "mei"), _start("mei"), _resolve("mei"),
        ("mei", "in_progress", "Demo: the problem came back."),
    ),
    "resolved_farid": (("assign", "farid"), _start("farid"), _resolve("farid")),
    "resolved_leaver": (("assign", LEAVER), _start(LEAVER), _resolve(LEAVER)),
    "closed_mei": (
        ("assign", "mei"), _start("mei"), _resolve("mei"), (ADMIN_KEY, "closed", None),
    ),
    "closed_leaver": (
        ("assign", LEAVER), _start(LEAVER), _resolve(LEAVER), (ADMIN_KEY, "closed", None),
    ),
    "cancelled": ((ADMIN_KEY, "closed", "Demo: raised twice by mistake."),),
}

# (title, story). Requesters and priorities rotate, giving eight each and six each.
_TICKETS: tuple[tuple[str, str], ...] = (
    ("Laptop cannot join the office Wi-Fi", "unassigned"),
    ("Shared printer shows as offline", "working_farid"),
    ("Password prompt repeats in the mail client", "resolved_farid"),
    ("Second monitor stays black after docking", "closed_mei"),
    ("Keyboard types the wrong characters", "assigned"),
    ("VPN disconnects every few minutes", "working_mei"),
    ("Cannot open the shared finance folder", "unassigned"),
    ("Headset microphone is not detected", "resolved_leaver"),
    ("Calendar invites arrive an hour late", "cancelled"),
    ("Software update fails with a disk error", "reopened"),
    ("Mouse pointer jumps across the screen", "unassigned"),
    ("Scanner saves blank pages", "working_farid"),
    ("Meeting room display has no sound", "assigned"),
    ("Browser warns about the intranet page", "closed_leaver"),
    ("Docking station does not charge the laptop", "working_mei"),
    ("New starter needs a mailbox set up", "unassigned"),
    ("Spreadsheet freezes when saving", "resolved_farid"),
    ("Phone does not receive sign-in codes", "working_farid"),
    ("Webcam image is upside down", "unassigned"),
    ("Battery drains within one hour", "assigned"),
    ("Remote desktop session shows a black screen", "closed_mei"),
    ("Antivirus reports an outdated definition", "resolved_farid"),
    ("Print jobs stay in the queue", "cancelled"),
    ("Laptop fan runs loudly all day", "unassigned"),
)


@dataclass(frozen=True)
class DemoTicket:
    title: str
    description: str
    priority: str
    requester: str
    story: str


TICKETS: tuple[DemoTicket, ...] = tuple(
    DemoTicket(
        title=title,
        description=f"Demo data: {title.lower()}. Invented for the portfolio demonstration.",
        priority=PRIORITIES[index % len(PRIORITIES)],
        requester=EMPLOYEES[index % len(EMPLOYEES)],
        story=story,
    )
    for index, (title, story) in enumerate(_TICKETS)
)

# What the administrator's dashboard shows after seeding.
EXPECTED_BY_STATUS = {"open": 9, "in_progress": 6, "resolved": 4, "closed": 5}
EXPECTED_UNASSIGNED = 6
