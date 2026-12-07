import asyncio

from litewriter import LiteWriter
from stario import App, Relay, Span, serve
from stario.http import same_origin, security_headers

from app import lock, urls
from app.accounts import Accounts
from app.api import Api
from app.avatars import Avatars
from app.config import Config
from app.connectors import Connections
from app.data import schema
from app.dictation import Dictation
from app.engine import Engine
from app.guard import guard, open_page
from app.layout import ASSETS, FONT_FILES, Chrome
from app.notify import Notifier
from app.pages.accounts import CallbackPage
from app.pages.activity import ActivityPage
from app.pages.branches import BranchesPage
from app.pages.chat import ChatPage, LogPage, Talk
from app.pages.design import DesignPage
from app.pages.memory import MemoryPage
from app.pages.output import OutputPage
from app.pages.runs import RunsPage
from app.pages.schedule import SchedulePage
from app.pages.search import SearchPage
from app.pages.setup import SetupPage
from app.pages.tasks import TasksPage
from app.workspace import Workspace, WorkspaceError, private_state


async def bootstrap(app: App, span: Span):
    config = Config.from_env()
    ws = Workspace(config.home)
    private_state(config.state_dir)
    # Under the supervisor, `bench serve` holds the lock; without it, the server does.
    held = None if config.bench_supervised else lock.take(config.state_dir, config.stario_port)
    try:
        async with LiteWriter(config.db_path, schema=schema, claim=30) as db:
            relay: Relay[str] = Relay()
            accounts = Accounts(ws, db, config.url, relay)
            accounts.start(app)
            connections = Connections(ws, relay, accounts=accounts)
            engine = Engine(
                ws,
                db,
                relay,
                config.url,
                release=config.bench_release,
                connections=connections,
                accounts=accounts,
                notifier=Notifier(ws, db) if config.bench_engine else None,
                db_path=config.db_path,
            )
            app.use("/", guard(ws, db, config.stario_port), same_origin(), security_headers())
            app.add(urls.OPEN, open_page(db, config.stario_port))
            span.attrs(await ASSETS.attach(app))
            await FONT_FILES.attach(app)
            span.attrs({"bench.home": str(ws.home), "bench.release": config.bench_release})

            def describe(name: str) -> str:
                try:
                    agent = ws.settings().agents.get(name)
                except WorkspaceError:
                    return ""
                return agent.description if agent else ""

            avatars = Avatars(ws.home, describe)
            chrome = Chrome(db, connections, avatars, ws)
            Api(ws, db, engine, config.bench_supervised, connections, accounts).register(app)
            CallbackPage(accounts).register(app)
            talk = Talk(ws, db, engine, chrome, Dictation(ws))
            LogPage(talk).register(app)
            ChatPage(talk).register(app)
            TasksPage(ws, db, engine, chrome).register(app)
            RunsPage(ws, db, engine, relay, chrome).register(app)
            SchedulePage(ws, db, engine, chrome).register(app)
            MemoryPage(ws, chrome).register(app)
            BranchesPage(ws, db, chrome, engine).register(app)
            OutputPage(ws, db, chrome).register(app)
            SearchPage(ws, db, chrome).register(app)
            ActivityPage(db).register(app)
            DesignPage(chrome).register(app)
            SetupPage(
                ws, db, engine, config.bench_supervised, connections, relay, chrome, accounts
            ).register(app)
            if config.bench_engine:
                engine.start(app)
                connections.start(app)
            yield

    finally:
        if held is not None:
            lock.release(held)


if __name__ == "__main__":
    try:
        asyncio.run(serve(bootstrap))  # listens on STARIO_HOST:STARIO_PORT, default 127.0.0.1:8000
    except lock.AlreadyRunning as e:
        raise SystemExit(f"bench: {e}") from None
