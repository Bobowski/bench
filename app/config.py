import os
import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class Config:
    """Every setting. A new setting is one field with a default.

    `from_env` reads each field from the env var of the same name in capitals
    (`bench_home` from `BENCH_HOME`) and casts it to the type of the default.
    """

    # The workspace folder: bench.toml, memory, agents, projects. See app/workspace.py.
    bench_home: Path = Path("~/Bench")
    # Off in tests that drive the inbox by hand.
    bench_engine: bool = True
    # Set by the supervisor: the commit of Bench's source this server runs, and that it is supervised.
    bench_release: str = "installed"
    bench_supervised: bool = False
    # The address the agents call back on. Stario reads the same two variables.
    stario_host: str = "127.0.0.1"
    stario_port: int = 8000
    # PROJECT_DATA_DIR; empty: <bench_home>/.bench.
    data_dir: Path = Path("")
    # The database file from DATABASE_PATH; empty: data_dir / "bench.sqlite3".
    database_path: str = ""

    @property
    def home(self) -> Path:
        return self.bench_home.expanduser()

    @property
    def state_dir(self) -> Path:
        return self.data_dir if str(self.data_dir) not in ("", ".") else self.home / ".bench"

    @property
    def db_path(self) -> Path:
        return Path(self.database_path) if self.database_path else self.state_dir / "bench.sqlite3"

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.stario_host in ("0.0.0.0", "") else self.stario_host
        return f"http://{host}:{self.stario_port}"

    @classmethod
    def from_env(cls) -> Config:
        values: dict[str, Any] = {}
        for f in fields(cls):
            raw = os.environ.get("PROJECT_DATA_DIR" if f.name == "data_dir" else f.name.upper())
            if raw is None:
                continue
            if isinstance(f.default, bool):
                values[f.name] = raw.lower() in ("1", "true", "yes")
            else:
                convert: Any = type(f.default)  # str, int, float or Path
                values[f.name] = convert(raw)
        config = cls(**values)
        config.state_dir.mkdir(parents=True, exist_ok=True)
        return config


def child_env() -> dict[str, str]:
    """Bench's own environment, for the processes Bench itself runs (the server, git, gh)."""
    return dict(os.environ)


# A variable whose name looks like a secret: an agent does not get it unless it is in pass_env.
SECRET_NAME = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|API_?KEY|ACCESS_KEY(_ID)?|PRIVATE_KEY|CREDENTIALS?"
    r"|CONNECTION_STRING|_PAT|_SAS|COOKIE)$",
    re.IGNORECASE,
)
# What the agent CLIs themselves sign in with; replaced by `pass_env` in bench.toml.
PASS_ENV = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "COPILOT_GITHUB_TOKEN",
    "ANTHROPIC_API_KEY",
    "CURSOR_API_KEY",
    "XAI_API_KEY",
)


def agent_env(passed: tuple[str, ...] = PASS_ENV) -> dict[str, str]:
    """The environment an agent run starts with: Bench's own minus anything that looks like a
    secret (a cloud key, a database password), except the names in `passed`."""
    keep = set(passed)
    return {k: v for k, v in os.environ.items() if k in keep or not SECRET_NAME.search(k)}


@dataclass(frozen=True, slots=True)
class CliConfig:
    """What the `bench` command reads. An agent run sets the first five; you set none."""

    bench_url: str = ""
    bench_token: str = ""
    bench_agent: str = ""
    bench_task: str = ""
    bench_thread: str = ""
    bench_home: str = "~/Bench"
    bench_port: str = "7380"
    stario_port: str = ""

    @classmethod
    def from_env(cls) -> CliConfig:
        return cls(
            **{
                f.name: os.environ[f.name.upper()]
                for f in fields(cls)
                if f.name.upper() in os.environ
            }
        )
