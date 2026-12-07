"""Microsoft Graph source: Teams transcripts, Teams chats, and mail, as files in drop/.

The source writes what it finds as files into the drop folder, so a downloaded transcript and a
fetched one take the same path: the drop watcher turns each file into a task for the scribe.

Sign-in uses your own Entra app registration (a public client). Settings → Accounts → Microsoft
365 → Sign in is the authorization code flow with PKCE: the browser comes back to
`http://127.0.0.1:<port>/oauth/callback` (add that redirect URI under "Mobile and desktop
applications"). `bench graph login` is the device code flow, for a terminal. Bench keeps the
tokens in the private store (`app/keys.py`, account `graph`); an old `.bench/graph.json` moves
there once. Delegated permissions:

- `Calendars.Read`, `OnlineMeetings.Read`: find your meetings (user consent is usually enough).
- `OnlineMeetingTranscript.Read.All`: read transcripts. Microsoft requires admin consent.
- `Chat.Read`: your Teams chats. `Mail.Read`: your mail. Your tenant may require admin consent.

Untested against a live tenant: the endpoints follow the Graph v1.0 documentation.
"""

import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from stario.json import dumps, loads

from app.accounts import load_secret, save_secret
from app.oauth import Token, token_from
from app.workspace import GraphSource, Workspace

GRAPH = "https://graph.microsoft.com/v1.0"
LOGIN = "https://login.microsoftonline.com"


class GraphError(Exception):
    """A Graph or sign-in call failed; the message holds the status and the Graph error code."""


def scopes(src: GraphSource) -> list[str]:
    out = ["offline_access", "User.Read"]
    if src.transcripts:
        out += ["Calendars.Read", "OnlineMeetings.Read", "OnlineMeetingTranscript.Read.All"]
    if src.chats:
        out.append("Chat.Read")
    if src.mail:
        out.append("Mail.Read")
    return out


def _post_form(url: str, fields: dict[str, str]) -> dict[str, Any]:
    body = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return cast(dict[str, Any], loads(r.read()))
    except urllib.error.HTTPError as e:
        payload = cast(dict[str, Any], loads(e.read() or b"{}"))
        if payload.get("error") in ("authorization_pending", "slow_down"):
            return payload
        raise GraphError(
            f"{e.code} {payload.get('error')}: {payload.get('error_description', '')[:300]}"
        ) from e


@dataclass(slots=True)
class GraphClient:
    ws: Workspace
    src: GraphSource

    @property
    def token_file(self) -> Path:
        """Where older Bench kept the token; `stored` moves it to the private store."""
        return self.ws.state / "graph.json"

    @property
    def state_file(self) -> Path:
        return self.ws.state / "graph-state.json"

    # Sign-in ---------------------------------------------------------------------

    def login(self, say: Any = print) -> None:
        """Device code flow, for the CLI: prints the code, waits for the sign-in."""
        base = f"{LOGIN}/{self.src.tenant}/oauth2/v2.0"
        start = _post_form(
            f"{base}/devicecode",
            {"client_id": self.src.client_id, "scope": " ".join(scopes(self.src))},
        )
        say(start.get("message", start))
        interval = int(start.get("interval", 5))
        deadline = time.time() + int(start.get("expires_in", 900))
        while time.time() < deadline:
            time.sleep(interval)
            token = _post_form(
                f"{base}/token",
                {
                    "client_id": self.src.client_id,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": start["device_code"],
                },
            )
            if token.get("error") == "slow_down":
                interval += 5
            elif "access_token" in token:
                self._save(token)
                say(f"Signed in. Granted scopes: {token.get('scope', '')}")
                return
        raise GraphError("the sign-in code expired: run `bench graph login` again")

    def _save(self, token: dict[str, Any]) -> None:
        old = self.stored()
        fresh = token_from(token, old.refresh_token if old else "")
        secret = load_secret(self.ws, "graph")
        secret["token"] = fresh.to_json()
        save_secret(self.ws, "graph", secret)

    def stored(self) -> Token | None:
        """The token in the private store; an old `.bench/graph.json` moves there once."""
        secret = load_secret(self.ws, "graph")
        raw = secret.get("token")
        if isinstance(raw, dict):
            return Token.from_json(cast(dict[str, Any], raw))
        if self.token_file.is_file():
            try:
                old = cast(dict[str, Any], loads(self.token_file.read_text()))
            except ValueError:
                old = {}
            if old.get("access_token"):
                token = Token(
                    str(old["access_token"]),
                    str(old.get("refresh_token", "")),
                    float(old.get("expires_at") or 0),
                    str(old.get("scope", "")),
                )
                secret["token"] = token.to_json()
                save_secret(self.ws, "graph", secret)
                self.token_file.unlink(missing_ok=True)
                return token
            self.token_file.unlink(missing_ok=True)
        return None

    def access_token(self) -> str:
        token = self.stored()
        if token is None:
            raise GraphError("not signed in: Settings → Accounts, or `bench graph login`")
        if not token.expires_within(120):
            return token.access_token
        fresh = _post_form(
            f"{LOGIN}/{self.src.tenant}/oauth2/v2.0/token",
            {
                "client_id": self.src.client_id,
                "grant_type": "refresh_token",
                "refresh_token": token.refresh_token,
                "scope": " ".join(scopes(self.src)),
            },
        )
        if "access_token" not in fresh:
            raise GraphError(f"token refresh failed: {fresh.get('error')}")
        self._save(fresh)
        return str(fresh["access_token"])

    # Calls -----------------------------------------------------------------------

    def get(self, path: str, raw: bool = False) -> Any:
        url = path if path.startswith("https://") else f"{GRAPH}{path}"
        req = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {self.access_token()}"}
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:600].decode(errors="replace")
            raise GraphError(f"GET {path}: {e.code} {detail}") from e
        return body.decode(errors="replace") if raw else loads(body)

    def _state(self) -> dict[str, Any]:
        if self.state_file.exists():
            return cast(dict[str, Any], loads(self.state_file.read_text()))
        return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        self.state_file.write_text(dumps(state))

    # Poll ------------------------------------------------------------------------

    def poll(self, now: datetime | None = None) -> list[str]:
        """One pass: write new items into drop/. Returns a line per file or problem."""
        now = now or datetime.now(UTC)
        state = self._state()
        report: list[str] = []
        for enabled, name, fn in (
            (self.src.transcripts, "transcripts", self._transcripts),
            (self.src.chats, "chats", self._chats),
            (self.src.mail, "mail", self._mail),
        ):
            if not enabled:
                continue
            try:
                report += fn(state, now)
            except GraphError as e:
                report.append(f"{name}: {e}")
        self._save_state(state)
        return report

    def _drop(self, name: str, text: str) -> str:
        safe = re.sub(r"[^\w.-]+", "-", name).strip("-")[:120]
        path = self.ws.drop_dir / safe
        self.ws.drop_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return f"wrote {path.name}"

    def _transcripts(self, state: dict[str, Any], now: datetime) -> list[str]:
        seen: list[str] = state.setdefault("transcripts", [])
        start = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        end = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        q = urllib.parse.urlencode(
            {
                "startDateTime": start,
                "endDateTime": end,
                "$top": "50",
                "$select": "subject,start,onlineMeeting,isOnlineMeeting",
            }
        )
        out: list[str] = []
        for ev in self.get(f"/me/calendarView?{q}").get("value", []):
            join = ((ev.get("onlineMeeting") or {}).get("joinUrl")) or ""
            if not join:
                continue
            filt = urllib.parse.quote(f"JoinWebUrl eq '{join}'")
            meetings = self.get(f"/me/onlineMeetings?$filter={filt}").get("value", [])
            for m in meetings:
                try:
                    items = self.get(f"/me/onlineMeetings/{m['id']}/transcripts").get("value", [])
                except GraphError as e:
                    out.append(f"transcripts of {ev.get('subject')}: {e}")
                    continue
                for t in items:
                    if t["id"] in seen:
                        continue
                    vtt = self.get(
                        f"/me/onlineMeetings/{m['id']}/transcripts/{t['id']}/content?$format=text/vtt",
                        raw=True,
                    )
                    day = str(ev.get("start", {}).get("dateTime", ""))[:10]
                    head = f"NOTE Teams meeting: {ev.get('subject', '')} on {day}\n\n"
                    out.append(
                        self._drop(
                            f"transcript-{day}-{ev.get('subject', 'meeting')}.vtt",
                            vtt.replace("WEBVTT", "WEBVTT\n\n" + head, 1),
                        )
                    )
                    seen.append(t["id"])
        del seen[:-500]
        return out

    def _chats(self, state: dict[str, Any], now: datetime) -> list[str]:
        since = str(state.get("chats_since", (now - timedelta(hours=4)).isoformat()))
        me = str(state.get("me") or self.get("/me?$select=id")["id"])
        state["me"] = me
        chats = self.get("/me/chats?$expand=lastMessagePreview&$top=50").get("value", [])
        lines: list[str] = []
        for chat in chats:
            preview = chat.get("lastMessagePreview") or {}
            if str(preview.get("createdDateTime", "")) <= since:
                continue
            msgs = self.get(f"/chats/{chat['id']}/messages?$top=20").get("value", [])
            topic = chat.get("topic") or chat.get("chatType", "chat")
            for msg in reversed(msgs):
                created = str(msg.get("createdDateTime", ""))
                sender = (msg.get("from") or {}).get("user") or {}
                if (
                    created <= since
                    or sender.get("id") == me
                    or msg.get("messageType") != "message"
                ):
                    continue
                body = re.sub(
                    r"<[^>]+>", "", str((msg.get("body") or {}).get("content", ""))
                ).strip()
                lines.append(
                    f"- [{created[:16]}] {topic} / {sender.get('displayName', '?')}: {body[:2000]}"
                )
        state["chats_since"] = now.isoformat()
        if not lines:
            return []
        stamp = now.strftime("%Y-%m-%dT%H%M")
        return [
            self._drop(
                f"teams-chats-{stamp}.md",
                f"# New Teams messages since {since[:16]}\n\n" + "\n".join(lines) + "\n",
            )
        ]

    def _mail(self, state: dict[str, Any], now: datetime) -> list[str]:
        since = str(
            state.get("mail_since", (now - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        )
        q = urllib.parse.urlencode(
            {
                "$filter": f"receivedDateTime gt {since}",
                "$select": "subject,from,receivedDateTime,bodyPreview,webLink,importance",
                "$orderby": "receivedDateTime asc",
                "$top": "50",
            }
        )
        msgs = self.get(f"/me/mailFolders/{self.src.mail_folder}/messages?{q}").get("value", [])
        state["mail_since"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        if not msgs:
            return []
        lines = []
        for m in msgs:
            sender = (m.get("from") or {}).get("emailAddress") or {}
            lines.append(
                f"## {m.get('subject', '(no subject)')}\n"
                f"From: {sender.get('name', '')} <{sender.get('address', '')}>, {m.get('receivedDateTime', '')[:16]}, "
                f"importance {m.get('importance', 'normal')}\nLink: {m.get('webLink', '')}\n\n{m.get('bodyPreview', '')}\n"
            )
        stamp = now.strftime("%Y-%m-%dT%H%M")
        return [
            self._drop(f"mail-{stamp}.md", f"# New mail since {since[:16]}\n\n" + "\n".join(lines))
        ]
