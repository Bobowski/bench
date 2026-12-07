import sys

from stario import Relay

from app.connectors import Connections, mcp_configs, parse_mcp_list, probe_mcp
from app.workspace import Workspace

TINY_MCP = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18",
               "capabilities": {"tools": {}}, "serverInfo": {"name": "tiny", "version": "1.0"}}}
    elif msg.get("method") == "tools/list":
        out = {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "a"}, {"name": "b"}]}}
    else:
        continue
    print(json.dumps(out), flush=True)
"""


def test_mcp_list_lines_from_claude_and_cursor():
    text = (
        "Checking MCP server health…\n\n"
        "claude.ai Claude Docs: https://api.anthropic.com/v1/pages/mcp - ✔ Connected\n"
        "github: npx -y @modelcontextprotocol/server-github - ✗ Failed to connect\n"
        "jira: https://mcp.example/jira - ⏸ Pending approval\n"
    )
    got = parse_mcp_list(text)
    assert got["Claude Docs"][0] == "ok"
    assert got["github"] == ("error", "✗ Failed to connect")
    assert got["jira"][0] == "warn"
    assert parse_mcp_list("cosmo: Error: Connection failed")["cosmo"][0] == "error"
    assert parse_mcp_list("databricks: ready")["databricks"][0] == "ok"


def test_configs_per_provider(tmp_path):
    home, ws = tmp_path / "home", tmp_path / "ws"
    (home / ".copilot").mkdir(parents=True)
    (home / ".copilot" / "mcp-config.json").write_text(
        '{"mcpServers": {"fabric": {"type": "local", "command": "npx", "args": ["@microsoft/fabric-mcp"]}}}'
    )
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text('{"mcpServers": {"dbx": {"url": "https://x/mcp"}}}')
    copilot = mcp_configs("copilot", home, ws)
    assert (
        set(copilot) == {"fabric", "github-mcp-server"} and copilot["github-mcp-server"]["builtin"]
    )
    assert mcp_configs("cursor", home, ws)["dbx"]["url"] == "https://x/mcp"
    assert mcp_configs("claude", home, ws) == {}


async def test_bench_handshake_with_a_stdio_server(tmp_path):
    script = tmp_path / "tiny_mcp.py"
    script.write_text(TINY_MCP)
    status, detail = await probe_mcp({"command": sys.executable, "args": [str(script)]}, timeout=10)
    assert status == "ok" and detail == "tiny 1.0: 2 tools"
    status, detail = await probe_mcp({"command": "no-such-mcp-server"})
    assert status == "error" and "not found" in detail


async def test_refresh_lists_everything_and_flags_a_missing_mcp_server(home, tmp_path):
    (home / "bench.toml").write_text(
        f"""
[providers.fake]
kind = "fake"
[providers.cp]
kind = "copilot"
command = "{tmp_path}/no-copilot"
[agents.lead]
provider = "fake"
[agents.github]
provider = "cp"
mcp = ["github-mcp-server", "jira"]
shell = ["bench", "git"]
[agents.scribe]
provider = "fake"
"""
    )
    fake_home = tmp_path / "fakehome"
    fake_home.mkdir()
    conns = Connections(Workspace(home), Relay(), home=fake_home)
    await conns.refresh()
    items = conns.items
    assert items["provider:fake"].status == "ok"
    assert items["provider:cp"].status == "error" and "not installed" in items["provider:cp"].detail
    assert items["mcp:copilot:github-mcp-server"].used_by == ("github",)
    missing = items["missing:github:jira"]
    assert missing.status == "error" and "no MCP server with this name" in missing.detail
    assert items["tool:git"].status == "ok"
    assert items["source:graph"].status == "off" and items["source:drop"].status == "ok"
    assert conns.ordered()[0].group == "Providers"
