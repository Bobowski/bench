"""Bench agent avatars, concept "hats": one friendly gumdrop body, the role is the headgear.

Every agent shares the same flat, ink-outlined body with big eyes. What it does sits on its
head, so the outline alone tells agents apart: a conductor's cap with a baton for the lead, a
hard hat for the engineering head, a welding mask for the engineer, a crown for whoever signs
things off, and so on. The eyes carry the state; the body adds a small motion hint.

    draw("lead", "running", 32)                          -> "<svg ...>"
    draw(None, hat="wizard", color="#3d86f0", label="Prompt bot")
    role_of("tax-bot", "checks VAT returns")              -> "finance"

Inside the SVG, CSS hooks for animation:
    svg.av.av-{state}   root (plus extra_class)
    g.av-body           the whole figure (body, eyes, hat); the state pose sits inside it
    g.av-face           both eyes; g.av-eye each eye; circle.av-pupil each pupil
    g.av-hat            the headgear
    ellipse.av-shadow   the ground shadow

Stdlib only.
"""

import math
import re

INK = "#2b2622"
PAPER = "#fff8e8"
WOOD = "#f3d6a4"
PALETTE = {
    "ink": "#34302c",
    "cocoa": "#8d5b3e",
    "tomato": "#e8473f",
    "tangerine": "#f07a2e",
    "amber": "#f2a33a",
    "sun": "#f5c93a",
    "leaf": "#4cbf6b",
    "teal": "#2fb3a0",
    "azure": "#3d86f0",
    "violet": "#8b5cf6",
    "berry": "#e64598",
    "slate": "#7b8088",
}
STATES = ("idle", "running", "waiting", "done", "failed")

# hat key -> picker label, in picker order: leading, building, data, ops, guarding, talking,
# planning, writing, thinking; fun last.
HATS: dict[str, str] = {
    "cap": "Conductor cap",
    "crown": "Crown",
    "hardhat": "Hard hat",
    "visor": "Welding mask",
    "safari": "Explorer hat",
    "deerstalker": "Deerstalker",
    "snorkel": "Snorkel mask",
    "mortarboard": "Mortarboard",
    "antenna": "Branch antenna",
    "bricks": "Brick stack",
    "knit": "Slouchy beanie",
    "tophat": "Top hat",
    "cube": "Grid cube",
    "cowboy": "Cowboy hat",
    "viking": "Viking helmet",
    "cloud": "Cloud",
    "propeller": "Propeller cap",
    "siren": "Siren light",
    "check": "Tick mohawk",
    "cone": "Traffic cone",
    "padlock": "Padlock",
    "eyeshade": "Green visor",
    "wig": "Judge's wig",
    "plane": "Paper plane",
    "bubble": "Speech bubbles",
    "headset": "Headset",
    "bell": "Bell",
    "dish": "Satellite dish",
    "calendar": "Calendar page",
    "alarm": "Alarm clock",
    "flag": "Milestone flag",
    "sticky": "Sticky notes",
    "book": "Open book",
    "beret": "Beret",
    "pencil": "Tall pencil",
    "mug": "Coffee mug",
    "bulb": "Lightbulb",
    "wizard": "Wizard hat",
    "toque": "Chef's toque",
    "horns": "Devil horns",
    "halo": "Halo",
    "party": "Party hat",
    "flowers": "Flower crown",
    "cat": "Cat ears",
    "sprout": "Sprout",
}

# role -> (label, three-word job, body colour, headgear)
ROLES: dict[str, tuple[str, str, str, str]] = {
    # the core crew
    "lead": ("Lead", "plans and delegates", "violet", "cap"),
    "engineering-head": ("Engineering head", "reviews the build", "azure", "hardhat"),
    "engineer": ("Engineer", "writes the code", "tangerine", "visor"),
    "researcher": ("Researcher", "digs up answers", "leaf", "safari"),
    "github": ("GitHub", "branches and PRs", "ink", "antenna"),
    "databricks": ("Databricks", "runs data jobs", "sun", "bricks"),
    "fabric": ("Fabric", "builds BI reports", "teal", "knit"),
    "scribe": ("Scribe", "writes things down", "berry", "beret"),
    # headgear for custom agents, picked from their name or description
    "manager": ("Manager", "signs things off", "berry", "crown"),
    "detective": ("Detective", "finds the cause", "teal", "deerstalker"),
    "deepdive": ("Deep diver", "reads every source", "azure", "snorkel"),
    "teacher": ("Teacher", "explains new things", "azure", "mortarboard"),
    "data": ("Data", "queries the tables", "cocoa", "tophat"),
    "excel": ("Spreadsheets", "reconciles the sheets", "slate", "cube"),
    "wrangler": ("Wrangler", "cleans messy data", "tangerine", "cowboy"),
    "migrator": ("Migrator", "moves legacy systems", "tomato", "viking"),
    "cloud": ("Cloud", "runs the infra", "azure", "cloud"),
    "deploy": ("Deploy", "ships to production", "azure", "propeller"),
    "oncall": ("On call", "handles the incidents", "ink", "siren"),
    "test": ("Test", "runs the tests", "leaf", "check"),
    "gate": ("Gatekeeper", "flags the blockers", "slate", "cone"),
    "security": ("Security", "guards the access", "slate", "padlock"),
    "finance": ("Finance", "checks the numbers", "sun", "eyeshade"),
    "legal": ("Legal", "reads the contracts", "ink", "wig"),
    "mail": ("Mail", "sends the mail", "tomato", "plane"),
    "comms": ("Comms", "chats and translates", "violet", "bubble"),
    "support": ("Support", "helps the people", "teal", "headset"),
    "alerts": ("Alerts", "pings when needed", "tomato", "bell"),
    "integrations": ("Integrations", "connects the APIs", "teal", "dish"),
    "calendar": ("Calendar", "books the meetings", "azure", "calendar"),
    "reminders": ("Reminders", "keeps the deadlines", "teal", "alarm"),
    "pm": ("Project manager", "tracks the milestones", "sun", "flag"),
    "tasks": ("Tasks", "keeps the todos", "azure", "sticky"),
    "docs": ("Docs", "keeps the docs", "amber", "book"),
    "design": ("Design", "sketches the screens", "violet", "pencil"),
    "news": ("Briefing", "brews the digest", "tangerine", "mug"),
    "ideas": ("Ideas", "brainstorms new angles", "violet", "bulb"),
    "wizard": ("Automation", "automates the chores", "sun", "wizard"),
    "chef": ("Chef", "cooks up packs", "tomato", "toque"),
    "critic": ("Red team", "argues the opposite", "ink", "horns"),
    "helper": ("Helper", "lends a hand", "azure", "halo"),
    "announcer": ("Announcer", "shares the news", "teal", "party"),
    "people": ("People", "looks after people", "leaf", "flowers"),
    "buddy": ("Buddy", "keeps you company", "tangerine", "cat"),
    "agent": ("Custom agent", "learns new tricks", "amber", "sprout"),
}
HAT_ROLE = {hat: role for role, (_l, _j, _c, hat) in ROLES.items()}  # hat -> its own role

# exact agent names (normalised: lower case, words joined by "-")
ALIASES = {
    **{role: role for role in ROLES},
    **{hat: role for hat, role in HAT_ROLE.items()},
    "conductor": "lead",
    "orchestrator": "lead",
    "boss": "manager",
    "approver": "manager",
    "owner": "manager",
    "partner": "manager",
    "eng-head": "engineering-head",
    "head-of-engineering": "engineering-head",
    "architect": "engineering-head",
    "tech-lead": "engineering-head",
    "coder": "engineer",
    "developer": "engineer",
    "dev": "engineer",
    "research": "researcher",
    "analyst": "researcher",
    "gh": "github",
    "git": "github",
    "writer": "scribe",
    "notes": "scribe",
    "minutes": "scribe",
    "pbi": "fabric",
    "powerbi": "fabric",
    "power-bi": "fabric",
    "accountant": "finance",
    "tax": "finance",
    "billing": "finance",
    "lawyer": "legal",
    "compliance": "legal",
    "redteam": "critic",
    "red-team": "critic",
    "devils-advocate": "critic",
    "translator": "comms",
    "teams": "comms",
    "inbox": "mail",
    "mailer": "mail",
    "outlook": "mail",
    "planner": "calendar",
    "scheduler": "calendar",
    "digest": "news",
    "brief": "news",
    "briefing": "news",
    "morning": "news",
    "jira": "tasks",
    "todo": "tasks",
    "todos": "tasks",
    "hr": "people",
    "assistant": "helper",
    "qa": "test",
}

# Rules, first match wins: (role, word starts). Matched against the agent's name first, then
# its description. Specific beats generic: products and narrow jobs come before broad verbs.
# A key with a trailing space must be a whole word ("pr " does not match "prepare").
KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # named tools and platforms
    (
        "excel",
        ("excel", "spreadsheet", "xlsx", "workbook", "pivot", "vlookup", "sheets ", "reconcil"),
    ),
    ("github", ("github", "git ", "pull request", "pr ", "prs ", "repo", "branch", "commit")),
    (
        "migrator",
        ("migrat", "legacy", "upgrade", "lift and shift", "moderni", "cutover", "port to"),
    ),
    (
        "databricks",
        ("databricks", "spark", "lakehouse", "delta table", "unity catalog", "notebook", "hive"),
    ),
    ("fabric", ("fabric", "power bi", "powerbi", "pbi ", "onelake", "semantic model", "dax ")),
    # narrow jobs
    ("scribe", ("meeting notes", "minutes", "transcri", "notetak", "note tak", "takes notes")),
    (
        "critic",
        (
            "red team",
            "redteam",
            "critic",
            "devil",
            "advocate",
            "argue",
            "challeng",
            "adversar",
            "poke holes",
            "push back",
            "pushback",
            "counterargument",
            "against my",
        ),
    ),
    (
        "finance",
        (
            "tax",
            "vat ",
            "invoice",
            "billing",
            "budget",
            "financ",
            "accounting",
            "accountant",
            "ledger",
            "expense",
            "payroll",
            "revenue",
            "forecast",
            "transfer pricing",
            "cost ",
            "costs ",
            "spend",
            "p l ",
            "gl ",
            "journal entr",
        ),
    ),
    (
        "legal",
        (
            "legal",
            "contract",
            "complian",
            "policy",
            "policies",
            "regulat",
            "gdpr",
            "law ",
            "laws ",
            "clause",
            "nda ",
            "terms ",
            "licen",
            "dora ",
            "sox ",
            "aml ",
            "kyc ",
        ),
    ),
    (
        "security",
        (
            "secur",
            "access",
            "permission",
            "secret",
            "vault",
            "password",
            "credential",
            "vulnerab",
            "threat",
            "iam ",
            "rbac",
            "entra",
            "firewall",
            "pentest",
            "phish",
        ),
    ),
    (
        "detective",
        (
            "investigat",
            "debug",
            "audit",
            "forensic",
            "root cause",
            "diagnos",
            "anomal",
            "fraud",
            "detect",
            "sleuth",
            "trace ",
        ),
    ),
    (
        "oncall",
        (
            "on call",
            "oncall",
            "incident",
            "pager",
            "outage",
            "monitor",
            "uptime",
            "watch",
            "sre ",
            "ops ",
            "health check",
        ),
    ),
    ("reminders", ("remind", "deadline", "due ", "timer", "alarm", "nudge", "follow up")),
    ("alerts", ("alert", "notif", "ping", "bell ", "heads up")),
    (
        "calendar",
        (
            "calendar",
            "meeting",
            "schedul",
            "booking",
            "invite",
            "agenda",
            "availab",
            "slot",
            "planner",
            "appointment",
        ),
    ),
    (
        "teacher",
        (
            "teach",
            "explain",
            "onboard",
            "tutor",
            "learn",
            "lesson",
            "training",
            "course",
            "coach",
            "mentor",
            "quiz",
        ),
    ),
    (
        "announcer",
        (
            "release notes",
            "announce",
            "celebrat",
            "changelog",
            "launch",
            "party",
            "kudos",
            "shout out",
            "newsletter",
        ),
    ),
    (
        "news",
        (
            "news",
            "digest",
            "brief",
            "morning",
            "headline",
            "roundup",
            "round up",
            "recap",
            "daily ",
            "weekly ",
        ),
    ),
    (
        "wrangler",
        (
            "wrangl",
            "clean",
            "etl ",
            "elt ",
            "dedup",
            "tidy",
            "normalis",
            "normaliz",
            "transform",
            "ingest",
            "scrub",
            "messy",
        ),
    ),
    ("deepdive", ("deep dive", "deep ", "dive", "thorough", "literature", "whitepaper", "papers ")),
    (
        "pm",
        (
            "project",
            "status",
            "track",
            "milestone",
            "roadmap",
            "progress",
            "sprint",
            "raid ",
            "pmo ",
            "timeline",
            "gantt",
            "delivery plan",
        ),
    ),
    (
        "tasks",
        (
            "todo",
            "to do",
            "task",
            "ticket",
            "jira",
            "backlog",
            "issue",
            "checklist",
            "chore",
            "kanban",
            "errand",
        ),
    ),
    ("ideas", ("idea", "brainstorm", "innovat", "ideat", "invent", "what if", "creative")),
    (
        "integrations",
        (
            "integrat",
            "api ",
            "apis ",
            "webhook",
            "hook",
            "connector",
            "sync",
            "listen",
            "endpoint",
            "event ",
            "events ",
        ),
    ),
    (
        "wizard",
        (
            "automat",
            "prompt",
            "magic",
            "llm",
            "gpt",
            "copilot",
            "ai ",
            "macro",
            "workflow",
            "power automate",
            "bot ",
        ),
    ),
    (
        "cloud",
        (
            "cloud",
            "azure",
            "aws ",
            "gcp ",
            "infra",
            "terraform",
            "bicep",
            "kubernetes",
            "k8s",
            "serverless",
            "cluster",
        ),
    ),
    ("deploy", ("deploy", "release", "ship", "rollout", "pipeline", "ci ", "cd ")),
    ("gate", ("block", "risk", "hazard", "gate", "go no go", "caution", "stop ")),
    (
        "manager",
        (
            "approv",
            "sign off",
            "signs off",
            "signoff",
            "owner",
            "decide",
            "decision",
            "director",
            "escalat",
            "manag",
            "exec",
        ),
    ),
    ("test", ("test", "qa ", "verify", "check", "lint", "bug", "validat", "assert")),
    ("mail", ("mail", "email", "inbox", "outlook", "gmail", "reply", "replies", "correspondence")),
    (
        "comms",
        (
            "teams ",
            "chat",
            "slack",
            "translat",
            "message",
            "comms",
            "communicat",
            "language",
            "dm ",
            "dms ",
            "post ",
        ),
    ),
    ("support", ("support", "help desk", "helpdesk", "customer", "service desk", "faq", "answer")),
    (
        "people",
        (
            "hr ",
            "people",
            "wellbeing",
            "well being",
            "recruit",
            "hiring",
            "hire",
            "interview",
            "talent",
            "staff",
            "morale",
            "holiday",
            "vacation",
            "leave ",
        ),
    ),
    ("helper", ("assist", "helper", "help", "ethic", "concierge", "aide", "butler")),
    ("chef", ("chef", "prepar", "cook", "recipe", "pack", "assembl", "bake", "template")),
    (
        "design",
        (
            "design",
            "ui ",
            "ux ",
            "figma",
            "sketch",
            "mockup",
            "wireframe",
            "brand",
            "slide",
            "deck",
            "powerpoint",
            "ppt",
        ),
    ),
    (
        "docs",
        (
            "doc",
            "readme",
            "wiki",
            "manual",
            "guide",
            "spec",
            "confluence",
            "sharepoint",
            "knowledge",
            "kb ",
        ),
    ),
    ("scribe", ("note", "summar", "journal", "write", "draft", "memo")),
    (
        "data",
        (
            "data",
            "sql",
            "query",
            "table",
            "warehouse",
            "csv",
            "metric",
            "dashboard",
            "snowflake",
            "bigquery",
            "parquet",
        ),
    ),
    (
        "researcher",
        ("research", "search", "explore", "analy", "read", "find", "look up", "lookup", "compare"),
    ),
    ("engineering-head", ("review", "architect", "standard", "head ")),
    (
        "engineer",
        (
            "code",
            "build",
            "implement",
            "fix",
            "refactor",
            "program",
            "engineer",
            "develop",
            "python",
            "script",
        ),
    ),
    ("lead", ("plan", "coordinat", "delegat", "orchestrat", "lead", "conduct")),
    (
        "buddy",
        (
            "fun",
            "personal",
            "buddy",
            "pet ",
            "cat ",
            "friend",
            "joke",
            "play",
            "game",
            "music",
            "chill",
            "companion",
        ),
    ),
)


def _words(text: str) -> str:
    return " " + " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split()) + " "


def role_of(name: str, description: str = "") -> str:
    """Any agent -> a role key in ROLES. Known names first, then keywords (name, then
    description), else 'agent'."""
    key = "-".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split())
    if key in ALIASES:
        return ALIASES[key]
    for text in (name, description):
        words = _words(text)
        for role, keys in KEYWORDS:
            if any(" " + k in words for k in keys):
                return role
    return "agent"


# colour -----------------------------------------------------------------------------------


def _mix(a: str, b: str, t: float) -> str:
    x = [int(a[i : i + 2], 16) for i in (1, 3, 5)]
    y = [int(b[i : i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(p + (q - p) * t):02x}" for p, q in zip(x, y))


def _dark(c: str) -> bool:
    r, g, b = (int(c[i : i + 2], 16) for i in (1, 3, 5))
    return 0.299 * r + 0.587 * g + 0.114 * b < 110


def _near(a: str, b: str) -> bool:
    x = [int(a[i : i + 2], 16) for i in (1, 3, 5)]
    y = [int(b[i : i + 2], 16) for i in (1, 3, 5)]
    return sum((p - q) ** 2 for p, q in zip(x, y)) < 70**2


def _hex(color: str | None, default: str) -> str:
    if color and color.startswith("#") and len(color) == 7:
        return color.lower()
    return PALETTE.get(color or default, PALETTE.get(default, PALETTE["amber"]))


# shapes -----------------------------------------------------------------------------------


def _smooth(pts: list[tuple[float, float]]) -> str:
    """A closed Catmull-Rom curve through the points, as cubic Beziers."""
    n = len(pts)
    d = [f"M{pts[0][0]:.1f} {pts[0][1]:.1f}"]
    for i in range(n):
        p0, p1, p2, p3 = pts[i - 1], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        d.append(
            f"C{p1[0] + (p2[0] - p0[0]) / 6:.1f} {p1[1] + (p2[1] - p0[1]) / 6:.1f} "
            f"{p2[0] - (p3[0] - p1[0]) / 6:.1f} {p2[1] - (p3[1] - p1[1]) / 6:.1f} "
            f"{p2[0]:.1f} {p2[1]:.1f}"
        )
    return "".join(d) + "Z"


def _blob(
    cx: float, cy: float, r: float, lobes: int, depth: float, turn: float = 0, petals: bool = False
) -> str:
    """A round shape with soft bumps: pom-poms; with petals=True, round petals and tucked-in gaps."""
    n = lobes * 8

    def rad(t):
        if petals:
            return r - depth + 2 * depth * abs(math.cos(lobes * t / 2)) ** 0.6
        return r + depth * math.cos(lobes * t)

    return _smooth(
        [
            (cx + rad(t) * math.cos(t + turn), cy + rad(t) * math.sin(t + turn))
            for t in (2 * math.pi * i / n for i in range(n))
        ]
    )


def _body() -> str:
    """The shared gumdrop: a superellipse, a little wider at the bottom."""
    pts = []
    for i in range(48):
        t = 2 * math.pi * i / 48
        c, s = math.cos(t), math.sin(t)
        w = 33 * (1 + 0.07 * s)
        pts.append(
            (50 + w * math.copysign(abs(c) ** 0.72, c), 65 + 29 * math.copysign(abs(s) ** 0.8, s))
        )
    return _smooth(pts)


BODY = _body()


def _clip(poly, a, b):
    """Keep the part of a polygon below the line through a and b (y grows downward)."""

    def side(p):
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

    out, cut = [], []
    for i, p in enumerate(poly):
        q = poly[(i + 1) % len(poly)]
        sp, sq = side(p), side(q)
        if sp >= 0:
            out.append(p)
        if (sp >= 0) != (sq >= 0):
            t = sp / (sp - sq)
            x = (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
            out.append(x)
            cut.append(x)
    return out, cut


def _star(x: float, y: float, r: float, fill: str, w: float = 2) -> str:
    q = r * 0.28
    d = f"M{x} {y - r} Q{x + q} {y - q} {x + r} {y} Q{x + q} {y + q} {x} {y + r} Q{x - q} {y + q} {x - r} {y} Q{x - q} {y - q} {x} {y - r}Z"
    return (
        f'<path d="{d}" fill="{fill}" stroke="{INK}" stroke-width="{w}" stroke-linejoin="round"/>'
    )


# headgear: each returns SVG for the top of the head (head top is at y=36) --------------------


def _hat(kind: str, c, sw: float, state: str, body: str) -> str:
    def P(d, fill, w=sw, extra=""):
        return (
            f'<path d="{d}" fill="{fill}" stroke="{INK}" stroke-width="{w:.2f}" '
            f'stroke-linejoin="round" stroke-linecap="round"{extra}/>'
        )

    def L(d, w, color=INK):
        return f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{w:.2f}" stroke-linecap="round" stroke-linejoin="round"/>'

    def C(x, y, r, fill, w=sw):
        return f'<circle cx="{x}" cy="{y}" r="{r}" fill="{fill}" stroke="{INK}" stroke-width="{w:.2f}"/>'

    def G(transform, *parts):
        return f'<g transform="{transform}">' + "".join(parts) + "</g>"

    def T(v):  # a hat colour, nudged darker when it would vanish into the body colour
        return c(_mix(v, INK, 0.3) if _near(v, body) else v)

    k = PALETTE
    running = state == "running"
    match kind:
        # ---- leading -------------------------------------------------------------------------
        case "cap":  # conductor's cap with a baton tucked in the band
            return "".join(
                (
                    L("M36 37 L13 13", sw + 5),
                    L("M36 37 L13 13", 4.5, c(PAPER)),
                    C(12, 12, 4.4, c(k["sun"])),
                    P("M31 44 L30 33 Q21 29 22 22 Q50 11 78 22 Q79 29 70 33 L69 44 Z", T(k["ink"])),
                    P("M30.5 33 Q50 30 69.5 33 L69 43 L31 43 Z", c(k["sun"])),
                    P("M26 42 Q50 56 74 42 Q50 47 26 42 Z", c(INK)),
                    C(50, 37.5, 3.6, c(k["tomato"]), sw * 0.6),
                )
            )
        case "crown":  # three tall points with balls, a jewelled band
            gold = T(k["sun"])
            return "".join(
                (
                    P("M26 46 L22 17 L37 31 L50 9 L63 31 L78 17 L74 46 Q50 41 26 46 Z", gold),
                    P(
                        "M25 37 Q50 33 75 37 L74 46 Q50 41 26 46 Z",
                        c(_mix(k["sun"], k["tangerine"], 0.45)),
                    ),
                    C(22, 16, 4.2, gold, sw * 0.8),
                    C(50, 8, 4.6, gold, sw * 0.8),
                    C(78, 16, 4.2, gold, sw * 0.8),
                    C(50, 40, 3.4, c(k["tomato"]), sw * 0.6),
                    C(36, 41.3, 2.5, c(k["teal"]), sw * 0.5),
                    C(64, 41.3, 2.5, c(k["teal"]), sw * 0.5),
                )
            )
        # ---- building ------------------------------------------------------------------------
        case "hardhat":  # hard hat with a big lamp that shines while it works
            rays = "".join(
                L(d, sw, c(k["amber"]))
                for d in ("M50 1.5 L50 5", "M35 6 L38.5 9.5", "M65 6 L61.5 9.5")
            )
            return "".join(
                (
                    P("M27 44 Q27 22 50 22 Q73 22 73 44 Z", T(k["sun"])),
                    P("M44.5 23 Q50 21.4 55.5 23 L56 41 L44 41 Z", c(k["amber"]), sw * 0.7),
                    P("M13 47 Q13 40 24 40 L76 40 Q87 40 87 47 Q50 51 13 47 Z", T(k["sun"])),
                    P("M42 24 L42 15 Q42 10 47 10 L53 10 Q58 10 58 15 L58 24 Z", c(k["slate"])),
                    C(50, 16.5, 5, c("#ffe79a"), sw * 0.6),
                    rays if running else "",
                )
            )
        case "visor":  # welding mask flipped up, leaning back on its side bolts
            return "".join(
                (
                    G(
                        "rotate(-13 50 44)",
                        P("M26 44 L28 14 Q29 9 34 9 L66 9 Q71 9 72 14 L74 44 Z", T(k["slate"])),
                        P("M35 17 L65 17 L63 29 L37 29 Z", c(k["ink"])),
                        L("M40 21 L48 21", sw * 0.7, c(k["teal"])),
                    ),
                    C(23, 46, 6, c(k["slate"])),
                    C(77, 46, 6, c(k["slate"])),
                )
            )
        case "safari":  # explorer hat, wide brim, goggles up on the crown
            g = c(_mix(k["azure"], "#ffffff", 0.62))
            return "".join(
                (
                    P("M6 45 Q8 37 28 37 L72 37 Q92 37 94 45 Q50 52 6 45 Z", T(k["amber"])),
                    P("M29 40 Q29 17 50 16 Q71 17 71 40 Z", T(k["amber"])),
                    L("M43 18.5 Q50 23 57 18.5", sw * 0.7),
                    P("M29.3 33 Q50 30 70.7 33 L71 40 L29 40 Z", c(k["cocoa"])),
                    C(41, 29, 6.2, g),
                    C(59, 29, 6.2, g),
                    L("M47 29 L53 29", sw * 0.8),
                )
            )
        case "deerstalker":  # side view: peaks fore and aft, flaps tied in a bow on top
            tweed = T(_mix(k["amber"], k["cocoa"], 0.4))
            line = c(_mix(k["cocoa"], INK, 0.3))
            return "".join(
                (
                    P("M31 38 Q18 37 9 46 Q22 48 33 44 Z", tweed),
                    P("M69 38 Q82 37 91 46 Q78 48 67 44 Z", tweed),
                    P("M29 44 Q29 21 50 21 Q71 21 71 44 Z", tweed),
                    L("M38 26 L44 43 M50 22 L50 43 M62 26 L56 43", sw * 0.45, line),
                    L("M31 34 Q50 30 69 34", sw * 0.45, line),
                    P("M50 21 Q40 9 36 16 Q38 23 50 21 Z", tweed, sw * 0.85),
                    P("M50 21 Q60 9 64 16 Q62 23 50 21 Z", tweed, sw * 0.85),
                    C(50, 21, 3, tweed, sw * 0.7),
                )
            )
        case "snorkel":  # dive mask pushed up, the tube standing tall on one side
            return "".join(
                (
                    L("M76 44 L80 11 Q81 4 73 4", sw + 5),
                    L("M76 44 L80 11 Q81 4 73 4", 5, c(k["sun"])),
                    P("M71 6 L73 0.8 L76 7 Z", c(k["tomato"]), sw * 0.6),
                    P("M26 45 Q24 30 36 29 L64 29 Q76 30 74 45 Q50 49 26 45 Z", T(k["tomato"])),
                    P(
                        "M32 43 Q31 34 38 34 L48 34 Q50 37 52 34 L62 34 Q69 34 68 43 Q50 46 32 43 Z",
                        c(_mix(k["azure"], "#ffffff", 0.6)),
                        sw * 0.75,
                    ),
                )
            )
        case "mortarboard":  # graduation cap: the board, a skullcap, a tassel
            board = T(k["ink"])
            return "".join(
                (
                    P(
                        "M31 44 L32 29 Q50 25 68 29 L69 44 Q50 40 31 44 Z",
                        c(_mix(k["ink"], "#ffffff", 0.12)),
                    ),
                    P("M50 11 L91 23 L50 34 L9 23 Z", board),
                    L("M50 22.5 Q70 22 80 27 L81 40", sw * 0.8, c(k["sun"])),
                    P("M77.5 38 L84.5 38 L86 50 L76 50 Z", c(k["sun"]), sw * 0.7),
                    C(50, 22.5, 3, c(k["sun"]), sw * 0.6),
                )
            )
        # ---- data -----------------------------------------------------------------------------
        case "antenna":  # a stalk that forks like a branch, commits as knobs
            return "".join(
                (
                    L("M50 34 L50 12", sw + 2.6),
                    L("M50 30 C50 22 66 25 66 15", sw + 2.6),
                    C(50, 10, 5.6, c(k["sun"])),
                    C(66, 13, 5.6, c(k["leaf"])),
                    P("M39 41 Q39 31 50 31 Q61 31 61 41 Z", c(k["slate"])),
                )
            )
        case "bricks":  # three layers of bricks, 3-2-1: a stepped little ziggurat
            out = []
            w, hh = 19.0, 12.5
            for row, n in enumerate((3, 2, 1)):
                y, x0 = 32.5 - row * hh, 50 - n * w / 2
                for i in range(n):
                    x, fill = x0 + i * w, ("tomato", "tangerine")[(i + row) % 2]
                    out.append(
                        f'<rect x="{x:.1f}" y="{y:.1f}" width="{w}" height="{hh}" rx="2.6" '
                        f'fill="{T(k[fill])}" stroke="{INK}" stroke-width="{sw:.2f}" '
                        'stroke-linejoin="round"/>'
                    )
                    out.append(
                        L(
                            f"M{x + 4.5:.1f} {y + 3.8:.1f} L{x + 9:.1f} {y + 3.8:.1f}",
                            sw * 0.5,
                            c(_mix(k[fill], "#ffffff", 0.45)),
                        )
                    )
            return "".join(out)
        case "knit":  # tall slouchy beanie flopping over to the right, pom at the tip
            wool = T(k["tomato"])
            rib = c(_mix(k["tomato"], INK, 0.3))
            return "".join(
                (
                    P(
                        "M27 40 Q21 14 44 8 Q68 3 80 16 Q86 23 84 31 Q76 25 69 28 Q73 33 73 40 Z",
                        wool,
                    ),
                    L("M37 36 Q33 22 42 13", sw * 0.6, rib),
                    L("M50 35 Q48 20 56 10", sw * 0.6, rib),
                    L("M62 34 Q63 24 70 16", sw * 0.6, rib),
                    P(
                        "M23 37 Q50 32 77 37 L77 46 Q50 42 23 46 Z",
                        c(_mix(k["tomato"], "#ffffff", 0.22)),
                    ),
                    "".join(
                        L(f"M{x} {37.6 - 0.002 * (x - 50) ** 2 - 1.5:.1f} l0 5.5", sw * 0.55, rib)
                        for x in range(30, 72, 7)
                    ),
                    P(_blob(85, 33, 8.6, 11, 0.9), c(PAPER)),
                )
            )
        case "tophat":  # a tall top hat striped like a database drum
            band = c(k["teal"])
            return "".join(
                (
                    P("M37 39 L37 6 L63 6 L63 39 Z", T(k["ink"])),
                    L("M37 17 Q50 21 63 17", sw * 0.9, band),
                    L("M37 27 Q50 31 63 27", sw * 0.9, band),
                    f'<ellipse cx="50" cy="6" rx="13" ry="3.6" fill="{c(_mix(k["ink"], "#ffffff", 0.3))}" stroke="{INK}" stroke-width="{sw:.2f}"/>',
                    P("M16 43 Q16 37 27 37 L73 37 Q84 37 84 43 Q50 49 16 43 Z", T(k["ink"])),
                )
            )
        case "cube":  # a block of spreadsheet: green grid on three faces
            top, left, right = (
                c(_mix(k["leaf"], "#ffffff", 0.4)),
                T(k["leaf"]),
                c(_mix(k["leaf"], INK, 0.3)),
            )
            grid = c(_mix(k["leaf"], INK, 0.55))
            return "".join(
                (
                    P("M50 6 L71 15 L50 24 L29 15 Z", top),
                    P("M29 15 L50 24 L50 46 L29 37 Z", left),
                    P("M50 24 L71 15 L71 37 L50 46 Z", right),
                    L(
                        "M36 18 L36 40 M43 21 L43 43 M29 22.3 L50 31.3 M29 29.6 L50 38.6",
                        sw * 0.4,
                        grid,
                    ),
                    L(
                        "M57 21 L57 43 M64 18 L64 40 M50 31.3 L71 22.3 M50 38.6 L71 29.6",
                        sw * 0.4,
                        PAPER if not running else c(k["sun"]),
                    ),
                    L("M39.5 9.5 L60.5 18.5 M60.5 9.5 L39.5 18.5", sw * 0.4, grid),
                )
            )
        case "cowboy":  # dented crown, brim curling up at both ends
            felt = T(_mix(k["cocoa"], k["amber"], 0.35))
            return "".join(
                (
                    P("M32 40 Q29 22 36 15 Q43 11 50 17 Q57 11 64 15 Q71 22 68 40 Z", felt),
                    P("M31.5 32 Q50 29 68.5 32 L68.6 38 L31.4 38 Z", c(k["ink"])),
                    P(
                        "M6 27 Q9 40 28 40 L72 40 Q91 40 94 27 Q93 46 72 48 Q50 52 28 48 Q7 46 6 27 Z",
                        felt,
                    ),
                )
            )
        case "viking":  # round helmet, two big horns
            horn = c(_mix(PAPER, k["amber"], 0.25))
            return "".join(
                (
                    P("M30 36 Q16 33 12 10 Q26 20 34 26 Z", horn),
                    P("M70 36 Q84 33 88 10 Q74 20 66 26 Z", horn),
                    P("M27 44 Q27 21 50 21 Q73 21 73 44 Z", T(k["slate"])),
                    P("M46 22 Q50 21 54 22 L54.5 40 L45.5 40 Z", c(k["sun"]), sw * 0.7),
                    P("M25 38 Q50 34 75 38 L75 45 Q50 41 25 45 Z", c(k["sun"])),
                    "".join(
                        C(x, 41.2 - 0.0016 * (x - 50) ** 2, 1.5, c(INK), 0)
                        for x in (32, 41, 59, 68)
                    ),
                )
            )
        # ---- ops -------------------------------------------------------------------------------
        case "cloud":  # a small cloud hovering over the head
            return P(
                "M22 30 A9 9 0 0 1 27 14 A12 12 0 0 1 49 7 A12 12 0 0 1 72 12 A9 9 0 0 1 78 30 Q50 33 22 30 Z",
                c(_mix(k["azure"], "#ffffff", 0.72)),
            ) + L("M33 22 Q35 16 41 15", sw * 0.55, c("#ffffff"))
        case "propeller":  # propeller beanie: ready for lift-off
            return "".join(
                (
                    L("M50 26 L50 13", sw + 2),
                    P("M30 44 Q30 25 50 25 Q70 25 70 44 Z", T(k["sun"])),
                    P("M44 26 Q50 24.4 56 26 L58 43 L42 43 Z", c(k["tomato"]), sw * 0.7),
                    P("M50 13 Q38 6 25 10 Q30 16 50 13 Z", c(k["tomato"])),
                    P("M50 13 Q62 20 75 16 Q70 10 50 13 Z", c(k["azure"])),
                    C(50, 13, 3.6, c(k["sun"]), sw * 0.8),
                )
            )
        case "siren":  # a rotating beacon throwing light both ways
            beam = c("#ffe79a")
            left, right = ("M41 22 L6 12 L6 34 Z", "M59 22 L94 12 L94 34 Z")
            return "".join(
                (
                    P(left, beam, sw * 0.7),
                    P(right, beam, sw * 0.7),
                    P("M34 44 L37 35 L63 35 L66 44 Z", c(k["ink"])),
                    P("M39 35 L39 23 Q39 11 50 11 Q61 11 61 23 L61 35 Z", T(k["tomato"])),
                    L("M45 17 Q47 14 50 14", sw * 0.6, c(_mix(k["tomato"], "#ffffff", 0.55))),
                )
            )
        case "check":  # a mohawk shaped like a tick
            return L("M29 29 L44 41 L73 9", 16) + L(
                "M29 29 L44 41 L73 9", 16 - 2 * sw, T(k["leaf"])
            )
        case "cone":  # a traffic cone: two white stripes, square foot
            orange = T(k["tangerine"])

            def ex(y):  # the left edge x at height y
                return 34 + (42 - y) * 11 / 34

            def stripe(y0, y1):
                return (
                    f"M{ex(y0):.1f} {y0} L{100 - ex(y0):.1f} {y0} L{100 - ex(y1):.1f} {y1}"
                    f" L{ex(y1):.1f} {y1} Z"
                )

            return "".join(
                (
                    P("M34 42 L44 10 Q50 6 56 10 L66 42 Z", orange),
                    P(stripe(17, 23), c(PAPER), sw * 0.6),
                    P(stripe(29, 35), c(PAPER), sw * 0.6),
                    P("M20 47 Q20 41 25 41 L75 41 Q80 41 80 47 Z", orange),
                )
            )
        # ---- guarding --------------------------------------------------------------------------
        case "padlock":  # a padlock: the shackle arch leaves a hole you can see through
            return "".join(
                (
                    L("M38 28 L38 19 Q38 5 50 5 Q62 5 62 19 L62 28", sw + 6.5),
                    L("M38 28 L38 19 Q38 5 50 5 Q62 5 62 19 L62 28", 6.5, c(k["slate"])),
                    P(
                        "M33 24 L67 24 Q72 24 72 29 L72 43 Q50 47 28 43 L28 29 Q28 24 33 24 Z",
                        T(k["amber"]),
                    ),
                    C(50, 32, 3.6, c(INK), 0),
                    P("M48.4 33 L51.6 33 L52.6 40 L47.4 40 Z", c(INK), 0),
                )
            )
        case "eyeshade":  # green accountant's visor, a coin tucked in the band
            green = T(k["leaf"])
            return "".join(
                (
                    C(66, 28, 9.5, c(k["sun"])),
                    C(66, 28, 5.5, c(k["sun"]), sw * 0.55),
                    P("M27 41 Q50 32 73 41 L73 45 Q50 37 27 45 Z", c(_mix(k["leaf"], INK, 0.4))),
                    P("M24 44 Q50 34 76 44 L86 53 Q50 45 14 53 Z", green),
                )
            )
        case "wig":  # judge's wig: curly top, rolled curls down both sides
            wool = c(_mix(PAPER, k["slate"], 0.14))
            curl = c(_mix(PAPER, k["slate"], 0.5))
            rolls = "".join(C(x, y, 6.6, wool) for y in (44, 55, 66) for x in (20, 80))
            return "".join(
                (
                    rolls,
                    P("M24 47 Q21 24 50 21 Q79 24 76 47 Q50 38 24 47 Z", wool),
                    L(
                        "M31 34 Q36 29 41 33 Q46 28 50 32 Q54 28 59 33 Q64 29 69 34",
                        sw * 0.55,
                        curl,
                    ),
                    L("M35 41 Q40 37 45 40 Q50 36 55 40 Q60 37 65 41", sw * 0.55, curl),
                )
            )
        # ---- talking ---------------------------------------------------------------------------
        case "plane":  # a paper plane come to land
            return "".join(
                (
                    P("M20 30 L88 12 L48 34 Z", c(PAPER)),
                    P("M48 34 L88 12 L53 45 Z", c(_mix(PAPER, k["slate"], 0.28))),
                    P("M48 34 L53 45 L44 40 Z", c(_mix(PAPER, k["slate"], 0.45)), sw * 0.8),
                )
            )
        case "bubble":  # two speech bubbles, two voices
            return "".join(
                (
                    P(
                        "M12 9 L36 9 Q43 9 43 16 L43 22 Q43 29 36 29 L30 29 L32 37 L22 29 L12 29 Q5 29 5 22 L5 16 Q5 9 12 9 Z",
                        T(k["azure"]),
                    ),
                    L("M15 19 L33 19", sw * 0.8, c("#ffffff")),
                    P(
                        "M50 3 L86 3 Q94 3 94 11 L94 22 Q94 30 86 30 L64 30 L54 41 L56 30 L50 30 Q42 30 42 22 L42 11 Q42 3 50 3 Z",
                        c(PAPER),
                    ),
                    "".join(C(x, 16.5, 2.8, c(INK), 0) for x in (57, 68, 79)),
                )
            )
        case "headset":  # headset: band over the top, ear cups, a mic
            return "".join(
                (
                    L("M21 56 Q21 25 50 25 Q79 25 79 56", sw + 6),
                    L("M21 56 Q21 25 50 25 Q79 25 79 56", 6, c(k["slate"])),
                    L("M81 66 Q81 82 63 83", sw + 1.6),
                    C(61, 83, 3.8, c(k["ink"]), sw * 0.7),
                    P(
                        "M12 52 Q12 46 18 46 L24 46 Q28 46 28 52 L28 64 Q28 70 24 70 L18 70 Q12 70 12 64 Z",
                        T(k["tomato"]),
                    ),
                    P(
                        "M72 52 Q72 46 76 46 L82 46 Q88 46 88 52 L88 64 Q88 70 82 70 L76 70 Q72 70 72 64 Z",
                        T(k["tomato"]),
                    ),
                )
            )
        case "bell":  # a bell, swinging, with a clapper and two ring marks
            gold = T(k["sun"])
            tilt = "rotate(16 50 8)" if running else "rotate(11 50 8)"
            return G(
                tilt,
                C(50, 8, 3.8, gold, sw * 0.8),
                C(50, 41, 4.4, c(k["amber"]), sw * 0.8),
                P("M35 37 Q37 33 37 24 Q37 11 50 11 Q63 11 63 24 Q63 33 65 37 Z", gold),
                P("M31 37 L69 37 Q71 42 50 42 Q29 42 31 37 Z", gold),
                L("M43 17 Q44 14 47 13.5", sw * 0.6, c("#ffffff")),
            ) + L("M24 16 Q20 22 22 29 M17 13 Q11 22 14 32", sw * 0.7)
        case "dish":  # satellite dish listening up and to the left, waves coming in
            white = c(_mix(PAPER, k["slate"], 0.12))
            return "".join(
                (
                    L("M52 44 L53 37", sw + 3.4),
                    L("M52 44 L53 37", 3.4, c(k["slate"])),
                    P("M44 46 Q52 40 60 46 Z", c(k["slate"]), sw * 0.8),
                    G(
                        "rotate(-32 46 26)",
                        P("M27 22 A19 19 0 0 0 65 22 Z", white),
                        L("M33 26 Q46 33 59 26", sw * 0.5, c(_mix(PAPER, k["slate"], 0.45))),
                        L("M46 22 L46 9", sw * 0.9),
                        C(46, 7.5, 3.4, c(k["tomato"]), sw * 0.7),
                    ),
                    L("M12 14 Q14 8 20 6 M6 12 Q8 2 18 0", sw * 0.8),
                )
            )
        # ---- planning --------------------------------------------------------------------------
        case "calendar":  # a tear-off calendar page, two rings on top
            return G(
                "rotate(7 50 44)",
                P(
                    "M30 14 L70 14 Q73 14 73 17 L73 42 Q73 45 70 45 L30 45 Q27 45 27 42 L27 17 Q27 14 30 14 Z",
                    c(PAPER),
                ),
                P("M27 24 L27 17 Q27 14 30 14 L70 14 Q73 14 73 17 L73 24 Z", T(k["tomato"])),
                "".join(
                    f'<rect x="{x}" y="{y}" width="6" height="5" rx="1" fill="{c(INK if (x, y) != (56, 29) else k["tomato"])}"/>'
                    for y in (29, 37)
                    for x in (35, 45.5, 56)
                    if (x, y) != (56, 37)
                ),
                L("M40 19 L40 8 M60 19 L60 8", sw + 3),
                L("M40 19 L40 8 M60 19 L60 8", 3, c(k["slate"])),
            )
        case "alarm":  # alarm clock: two bells, a hammer, little legs
            red = T(k["tomato"])
            shake = "rotate(-8 50 22)" if running else ""
            return G(
                shake,
                L("M39 35 L35 41 M61 35 L65 41", sw + 1.6),
                P("M31 16 A8 8 0 0 1 44 5 Z", c(k["sun"])),
                P("M69 16 A8 8 0 0 0 56 5 Z", c(k["sun"])),
                L("M50 8 L50 4", sw + 1.4),
                C(50, 22, 14.5, red),
                C(50, 22, 10, c(PAPER), sw * 0.6),
                L("M50 22 L50 15.5 M50 22 L55 24.5", sw * 0.8),
            )
        case "flag":  # a milestone flag planted on the head
            return "".join(
                (
                    L("M40 41 L40 6", sw + 3),
                    L("M40 41 L40 6", 3, c(k["cocoa"])),
                    P(
                        "M41 7 Q53 2 63 7 Q74 12 87 7 L87 27 Q74 32 63 27 Q53 22 41 27 Z",
                        T(k["tomato"]),
                    ),
                    L("M57 17 L62 21.5 L71 12.5", sw * 0.9, c("#ffffff")),
                    C(40, 5, 3.4, c(k["sun"]), sw * 0.8),
                    P("M31 44 Q40 34 49 44 Q40 46 31 44 Z", c(k["leaf"]), sw * 0.8),
                )
            )
        case "sticky":  # two sticky notes, fanned out
            return "".join(
                (
                    G("rotate(-16 40 30)", P("M24 12 L54 12 L54 42 L24 42 Z", c(k["berry"]))),
                    G(
                        "rotate(12 60 28)",
                        P("M45 10 L76 10 L76 33 L67 42 L45 42 Z", T(k["sun"])),
                        P("M76 33 L67 33 L67 42 Z", c(_mix(k["sun"], INK, 0.25)), sw * 0.8),
                        L("M51 19 L69 19 M51 26 L69 26 M51 33 L61 33", sw * 0.6),
                    ),
                )
            )
        # ---- writing ---------------------------------------------------------------------------
        case "book":  # an open book worn as a tent
            return "".join(
                (
                    P("M19 45 L50 25 L81 45 Q65 40 50 43 Q35 40 19 45 Z", c(PAPER)),
                    L("M27 41.5 L50 31", sw * 0.45),
                    L("M73 41.5 L50 31", sw * 0.45),
                    P("M58 30 L58 47 L61.5 44 L65 47 L65 34.5 Z", c(k["tomato"]), sw * 0.7),
                    P("M50 14 L14 38 L18 45 L50 24 L82 45 L86 38 Z", T(k["azure"])),
                )
            )
        case "beret":  # beret worn at an angle, quill tucked in
            return "".join(
                (
                    P("M68 37 Q74 15 93 3 Q92 23 68 37 Z", c(PAPER)),
                    L("M68 37 Q79 19 93 3", sw * 0.55),
                    P("M22 43 Q14 34 27 27 Q46 17 70 23 Q87 28 81 38 Q76 45 22 43 Z", T(k["ink"])),
                    L("M47 21 L48.5 15", sw + 1.5),
                )
            )
        case "pencil":  # a tall pencil stuck through a headband
            return "".join(
                (
                    G(
                        "rotate(9 50 44)",
                        P("M41.5 44 L41.5 17 L58.5 17 L58.5 44 Z", T(k["sun"])),
                        L("M50 19 L50 42", sw * 0.5, c(_mix(k["sun"], INK, 0.35))),
                        P("M41.5 17 L58.5 17 L50 0.5 Z", c(WOOD)),
                        P("M46.8 7 L53.2 7 L50 0.5 Z", c(k["ink"]), sw * 0.7),
                    ),
                    P("M27 41 Q50 33 73 41 L74 46 Q50 38 26 46 Z", c(k["tomato"]), sw * 0.85),
                )
            )
        case "mug":  # a steaming coffee mug: the morning brief
            return "".join(
                (
                    L(
                        "M44 12 Q40 8 44 5 Q48 2 44 -1 M55 12 Q51 8 55 5 Q59 2 55 -1",
                        sw * 0.9,
                        c(k["slate"]),
                    ),
                    L("M63 22 Q75 21 75 29 Q75 37 63 36", sw + 4.5),
                    L("M63 22 Q75 21 75 29 Q75 37 63 36", 4.5, T(k["azure"])),
                    P("M34 15 L66 15 L64 40 Q63 44 59 44 L41 44 Q37 44 36 40 Z", T(k["azure"])),
                    P("M35 24 L65 24 L64.3 32 L35.7 32 Z", c(PAPER), sw * 0.7),
                    f'<ellipse cx="50" cy="15.5" rx="16" ry="3.6" fill="{c(k["cocoa"])}" stroke="{INK}" stroke-width="{sw * 0.8:.2f}"/>',
                )
            )
        # ---- thinking --------------------------------------------------------------------------
        case "bulb":  # a lightbulb that glows: rays always, brighter when running
            glow = c("#ffe79a") if running else T(k["sun"])
            return "".join(
                (
                    L(
                        "M28 9 L23 6 M72 9 L77 6 M24 22 L18 22 M76 22 L82 22 M50 1 L50 -2",
                        sw * 0.9,
                        c(k["amber"]),
                    ),
                    P("M41 32 Q35 28 35 20 A15 15 0 1 1 65 20 Q65 28 59 32 L59 35 L41 35 Z", glow),
                    L("M46 33 L46 26 Q50 20 54 26 L54 33", sw * 0.55),
                    P("M40 35 L60 35 L59 42 Q57 45 50 45 Q43 45 41 42 Z", c(k["slate"]), sw * 0.85),
                    L("M41 38.5 L59 38.5", sw * 0.45),
                )
            )
        case "wizard":  # a tall starry wizard hat, the tip folding over
            blue = T(_mix(k["azure"], INK, 0.3))
            star = c(k["sun"])
            return "".join(
                (
                    P("M12 44 Q12 37 29 37 L71 37 Q88 37 88 44 Q50 50 12 44 Z", blue),
                    P("M31 40 Q40 26 44 15 Q39 10 27 9 Q46 -2 57 12 Q63 26 69 40 Z", blue),
                    P("M31.5 36 Q50 32 68.5 36 L69.5 41 Q50 38 30.5 41 Z", star, sw * 0.8),
                    _star(54, 24, 5.4, star, sw * 0.5),
                    _star(43, 30, 3.2, star, sw * 0.4),
                    _star(27, 9, 3.6, star, sw * 0.5),
                )
            )
        case "toque":  # chef's toque: three puffs on a pleated band
            white = c(PAPER)
            return "".join(
                (
                    P("M33 31 A10 10 0 0 1 37 12 A13 13 0 0 1 63 12 A10 10 0 0 1 67 31 Z", white),
                    L(
                        "M42 30 Q40 22 44 16 M58 30 Q60 22 56 16",
                        sw * 0.5,
                        c(_mix(PAPER, k["slate"], 0.45)),
                    ),
                    P("M32 44 L33 29 Q50 26 67 29 L68 44 Q50 40 32 44 Z", white),
                    L(
                        "M40 30 L39.5 42 M50 28.5 L50 41 M60 30 L60.5 42",
                        sw * 0.5,
                        c(_mix(PAPER, k["slate"], 0.45)),
                    ),
                )
            )
        case "horns":  # two little devil horns curling inward
            red = T(k["tomato"])
            return "".join(
                (
                    P("M30 42 Q24 26 34 9 Q34 22 45 37 Z", red),
                    P("M70 42 Q76 26 66 9 Q66 22 55 37 Z", red),
                )
            )
        case "halo":  # a halo floating over the head
            gold = T(k["sun"])
            return (
                f'<ellipse cx="50" cy="17" rx="23" ry="7" fill="none" stroke="{INK}" stroke-width="{sw + 6:.2f}"/>'
                f'<ellipse cx="50" cy="17" rx="23" ry="7" fill="none" stroke="{gold}" stroke-width="6"/>'
                + (_star(80, 7, 4.2, c("#ffffff"), sw * 0.45) if running else "")
            )
        # ---- fun -------------------------------------------------------------------------------
        case "party":  # a party hat at a jaunty angle, dots and a pom-pom
            pink = T(k["berry"])
            return G(
                "rotate(16 50 43)",
                P("M35 42 L50 9 L65 42 Q50 47 35 42 Z", pink),
                C(49, 24, 2.6, c(k["sun"]), 0),
                C(56, 34, 2.6, c(k["sun"]), 0),
                C(43, 36, 2.6, c(k["sun"]), 0),
                P(_blob(50, 8, 6.4, 9, 0.9), c(k["sun"])),
            ) + (
                L("M14 18 L18 15 M22 6 L22 11 M86 30 L90 34", sw * 0.8, c(k["teal"]))
                if running
                else ""
            )
        case "flowers":  # a crown of flowers
            out = [
                L("M23 46 Q50 30 77 46", sw + 4.6),
                L("M23 46 Q50 30 77 46", 4.6, c(k["leaf"])),
                P(
                    "M30 36 Q24 30 28 24 Q34 30 30 36 Z M70 36 Q76 30 72 24 Q66 30 70 36 Z",
                    c(k["leaf"]),
                    sw * 0.7,
                ),
            ]
            for x, y, r, fill in (
                (24, 41, 8, "sun"),
                (76, 41, 8, "sun"),
                (36, 29, 9, "berry"),
                (64, 29, 9, "berry"),
                (50, 21, 10, "violet"),
            ):
                out.append(
                    P(_blob(x, y, r, 5, r * 0.22, x * 0.1, petals=True), T(k[fill]), sw * 0.8)
                )
                out.append(C(x, y, r * 0.32, c(PAPER if fill != "sun" else k["tangerine"]), 0))
            return "".join(out)
        case "cat":  # cat ears in the body colour, pink inside, a bow on one
            fur = c(body)
            pink = c(_mix(k["berry"], "#ffffff", 0.45))
            return "".join(
                (
                    P("M24 48 L25 15 L48 37 Z", fur),
                    P("M29 38 L29.5 24 L40 35 Z", pink, 0),
                    P("M76 48 L75 15 L52 37 Z", fur),
                    P("M71 38 L70.5 24 L60 35 Z", pink, 0),
                    P("M72 27 L83 21 L82 33 Z", c(k["tomato"]), sw * 0.75),
                    P("M72 27 L62 22 L63 33 Z", c(k["tomato"]), sw * 0.75),
                    C(72, 27, 2.6, c(k["tomato"]), sw * 0.6),
                )
            )
    # sprout: the default for an agent we cannot place
    return "".join(
        (
            L("M50 38 Q48.5 30 51 21", sw + 1.4),
            P("M50 29 Q37 31 31 19 Q45 15 50 29 Z", T(k["leaf"])),
            P("M51 23 Q57 7 73 9 Q71 25 51 23 Z", T(k["leaf"])),
        )
    )


# eyes ----------------------------------------------------------------------------------------


def _eyes(state: str, style: str, body: str, sw: float, small: bool) -> str:
    dark = _dark(body)
    mark = "#ffffff" if dark else INK
    y, gap = 64.5, 13.5
    if state == "done":
        return "".join(
            f'<g class="av-eye"><path d="M{x - 7.5} {y + 3} Q{x} {y - 9} {x + 7.5} {y + 3}" fill="none" stroke="{mark}" '
            f'stroke-width="{sw + 1.2:.2f}" stroke-linecap="round"/></g>'
            for x in (50 - gap, 50 + gap)
        )
    out = []
    for side in (-1, 1):
        x = 50 + side * gap
        if style == "capsule":
            fill = INK if not dark and body in (PALETTE["sun"], PALETTE["amber"]) else "#ffffff"
            if state == "failed":
                out.append(
                    f'<g class="av-eye"><path d="M{x - side * 6} {y - 1} L{x + side * 5} {y + 3}" stroke="{fill}" '
                    f'stroke-width="{sw + 1.4:.2f}" stroke-linecap="round"/></g>'
                )
                continue
            h, dy, dx = {"running": (11, 4, 2), "waiting": (24, -2.5, 0)}.get(state, (20, 0, 0))
            out.append(
                f'<g class="av-eye"><rect class="av-pupil" x="{x - 4.6 + dx}" y="{y - h / 2 + dy}" width="9.2" height="{h}" '
                f'rx="4.6" fill="{fill}" transform="rotate({-12 if side < 0 else -6} {x} {y})"/></g>'
            )
            continue
        rx, ry = (9.8, 12) if state == "waiting" else (9.2, 10.8)
        ell = [
            (x + rx * math.cos(t), y + ry * math.sin(t))
            for t in (2 * math.pi * i / 40 for i in range(40))
        ]
        px, py, pr = {
            "running": (0.8, 5.4, 4.2),
            "waiting": (0.3, -4.6, 4.3),
            "failed": (-side * 0.8, 4.6, 3.9),
        }.get(state, (1.0, 0.8, 4.7))
        lid = None
        cut: list = []
        if state == "running":
            lid = ((x - 10, y - 0.5), (x + 10, y - 0.5))
        elif state == "failed":  # outer corner low: tired, sad
            lid = ((x + side * 10, y + 1.5), (x - side * 10, y - 4.5))
        if lid:
            if lid[0][0] > lid[1][0]:
                lid = (lid[1], lid[0])
            ell, cut = _clip(ell, lid[0], lid[1])
        sclera = " ".join(f"{a:.1f},{b:.1f}" for a, b in ell)
        eye = [
            f'<polygon points="{sclera}" fill="#ffffff" stroke="{INK}" stroke-width="{sw * 0.62:.2f}" stroke-linejoin="round"/>'
            f'<circle class="av-pupil" cx="{x + px}" cy="{y + py}" r="{pr}" fill="{INK}"/>'
        ]
        if not small and state != "failed":
            eye.append(
                f'<circle class="av-glint" cx="{x + px + 1.6}" cy="{y + py - 1.7}" r="1.5" fill="#ffffff"/>'
            )
        if lid:
            (a, b) = cut if len(cut) == 2 else (lid[0], lid[1])
            eye.append(
                f'<path d="M{a[0]:.1f} {a[1]:.1f} L{b[0]:.1f} {b[1]:.1f}" stroke="{INK}" '
                f'stroke-width="{sw * (0.95 if state == "failed" else 0.7):.2f}" stroke-linecap="round"/>'
            )
        out.append('<g class="av-eye">' + "".join(eye) + "</g>")
    return "".join(out)


# the avatar ------------------------------------------------------------------------------------


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def draw(
    role: str | None,
    state: str = "idle",
    size: int = 32,
    color: str | None = None,
    eyes: str = "pupil",
    hat: str | None = None,
    label: str = "",
    extra_class: str = "",
    style: str = "",
) -> str:
    """One avatar as a self-contained <svg>.

    role         a ROLES key (None or unknown -> the custom-agent sprout)
    hat          a HATS key; overrides the role's headgear
    color        a PALETTE name or #rrggbb (default: the role's colour)
    label        accessible name (role="img" + aria-label); empty -> aria-hidden
    extra_class  appended to the svg class; style is copied to the svg style attribute
    """
    _label, _job, default, role_hat = ROLES.get(role or "agent", ROLES["agent"])
    hat = hat if hat in HATS else role_hat
    state = state if state in STATES else "idle"
    body = _hex(color, default)
    sw = 3.6 if size >= 72 else 4.3 if size >= 44 else 5.2  # thicker ink when small
    small, big = size < 36, size >= 48
    failed = state == "failed"
    c = (lambda v: _mix(v, "#a9acb0", 0.7)) if failed else (lambda v: v)
    fill = c(body)
    feet = c(_mix(body, INK, 0.35))

    figure = [
        f'<ellipse cx="38" cy="93" rx="8" ry="4.6" fill="{feet}" stroke="{INK}" stroke-width="{sw}"/>',
        f'<ellipse cx="62" cy="93" rx="8" ry="4.6" fill="{feet}" stroke="{INK}" stroke-width="{sw}"/>',
        f'<path d="{BODY}" fill="{fill}" stroke="{INK}" stroke-width="{sw}" stroke-linejoin="round"/>',
    ]
    if state == "done" or (big and not failed):
        a = 0.5 if state == "done" else 0.22
        for x in (27, 73):
            figure.append(
                f'<ellipse cx="{x}" cy="76" rx="5.6" ry="3.4" fill="{PALETTE["berry"]}" opacity="{a}"/>'
            )
    figure.append('<g class="av-face">' + _eyes(state, eyes, fill, sw, small) + "</g>")
    hat_svg = _hat(hat, c, sw, state, body)
    if failed:  # the hat slips askew
        hat_svg = f'<g transform="translate(-3 5) rotate(-13 50 42)">{hat_svg}</g>'
    figure.append(f'<g class="av-hat">{hat_svg}</g>')

    move = {
        "running": "rotate(5 50 97)",
        "waiting": "translate(0 -2)",
        "done": "translate(0 -3)",
        "failed": "translate(50 98) scale(1.04 0.93) translate(-50 -98)",
    }.get(state, "")
    shadow_rx = 24 if state == "done" else 31
    extra = []
    if big and state == "running":  # speed lines: busy
        extra += [
            f'<path d="M{x0} {y} l7 0" stroke="{INK}" stroke-width="3" stroke-linecap="round" opacity=".55"/>'
            for x0, y in ((2, 58), (0, 68), (3, 78))
        ]
    if big and state == "done":
        extra += [_star(9, 52, 6, PALETTE["sun"]), _star(91, 62, 4.6, PALETTE["sun"])]
    cls = f"av av-{state}" + (f" {_esc(extra_class)}" if extra_class else "")
    a11y = f'role="img" aria-label="{_esc(label)}"' if label else 'aria-hidden="true"'
    css = f' style="{_esc(style)}"' if style else ""
    pose = f'<g transform="{move}">' if move else "<g>"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="1 0 98 98" width="{size}" height="{size}" '
        f'class="{cls}" {a11y}{css}>'
        f'<ellipse class="av-shadow" cx="50" cy="96.5" rx="{shadow_rx}" ry="2.6" fill="{INK}" opacity=".1"/>'
        + "".join(extra)
        + '<g class="av-body">'
        + pose
        + "".join(figure)
        + "</g></g></svg>"
    )


# role_of checks: (name, description, expected role)
EXAMPLES: tuple[tuple[str, str, str], ...] = (
    ("tax-bot", "checks VAT returns", "finance"),
    ("inbox", "triages my Outlook", "mail"),
    ("standup", "writes Teams meeting notes", "scribe"),
    ("pbi", "refreshes Power BI reports", "fabric"),
    ("migrator", "moves Hive tables to Unity Catalog", "migrator"),
    ("redteam", "argues against my proposals", "critic"),
    ("planner", "books meetings", "calendar"),
    ("excel", "reconciles spreadsheets", "excel"),
    ("oncall", "watches the alerts", "oncall"),
    ("mailer", "sends the weekly digest by email", "mail"),
    ("morning", "summarises overnight news and my calendar", "news"),
    ("nda-check", "reviews NDAs against our policy", "legal"),
    ("sleuth", "finds why the nightly job failed", "detective"),
    ("budget", "tracks project spend against budget", "finance"),
    ("onboarder", "explains our codebase to new joiners", "teacher"),
    ("deck-chef", "prepares the monthly board pack", "chef"),
    ("prompt-smith", "writes and tunes prompts", "wizard"),
    ("cleaner", "dedups the customer master data", "wrangler"),
    ("infra", "watches Azure costs and resources", "cloud"),
    ("jira-groomer", "triages tickets in the backlog", "tasks"),
    ("status", "writes the weekly project status for the client", "pm"),
    ("access-review", "checks who has access to the lakehouse", "security"),
    ("notifier", "pings me when a PR needs me", "alerts"),
    ("hooks", "listens for webhooks from GitHub", "integrations"),
    ("nudger", "reminds me of deadlines", "reminders"),
    ("idea-box", "brainstorms names for the pitch", "ideas"),
    ("translator", "translates client mails into Polish", "comms"),
    ("approver", "signs off expense claims", "manager"),
    ("release-party", "writes release notes and announces them", "announcer"),
    ("hr-buddy", "answers questions about leave and wellbeing", "people"),
    ("paper-diver", "does a deep dive into the regulation", "deepdive"),
    ("go-no-go", "blocks a release when the risk is high", "gate"),
    ("whiskers", "just for fun", "buddy"),
    ("bob", "odd jobs", "agent"),
)


if __name__ == "__main__":
    misses = 0
    for n, d, want in EXAMPLES:
        got = role_of(n, d)
        misses += got != want
        print(f"{'ok ' if got == want else 'MISS'} {n:16} {d:52} -> {got:14} {ROLES[got][3]}")
    print(
        f"{len(EXAMPLES) - misses}/{len(EXAMPLES)} as expected; {len(HATS)} hats; {len(ROLES)} roles"
    )
    assert set(HATS) == {r[3] for r in ROLES.values()}, set(HATS) ^ {r[3] for r in ROLES.values()}
