#!/usr/bin/env python3
"""Sets up the version that current points at: the subagent and its skill for Claude Code, then the MCP clients found
on this machine: Claude Desktop, Codex, and a plugin in the personal marketplace that ChatGPT Desktop installs. Then
runs the link server as a service of the user, and warns if Docker gives a session's network an address on the host.
With remove, takes all of that out, and exits with 1 if a client still has something. Run by release.py; safe to run
again. Python 3.9, as macOS ships it.
Usage: install_clients.py CURRENT [remove]"""
import contextlib
import copy
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time

# Not realpath: clients must keep current, and not the version it points at today, which a later update deletes
REPO = os.path.abspath(sys.argv[1])
FLIGHTS = os.path.join(REPO, "bin", "flights")
HOME = os.path.expanduser("~")
# Clients other than Claude Code start servers with a short environment, so the Docker endpoint goes with them
DOCKER = {k: os.environ[k] for k in ("DOCKER_HOST", "DOCKER_CONTEXT") if os.environ.get(k)}
SERVER = {"command": FLIGHTS, "args": ["mcp"], **({"env": DOCKER} if DOCKER else {})}
sys.path.insert(0, os.path.join(REPO, "src"))
from letsfly.links import BASE, LABEL, UNIT, answers  # noqa: E402  stdlib only, so it runs on the host
# The service runs the installed command, whatever it points at
SERVE = [os.path.join(HOME, ".local", "bin", "flights"), "links"]
KEEPS = "it keeps what it had until the next update"


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(f"{path}.tmp", path)


def merge_json(path, update):
    """Applies update to the JSON at path, keeping everything else it holds, and returns it. A file with nothing to
    change stays as it is."""
    data = {}
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        before = copy.deepcopy(data)
        update(data)
    # Also valid JSON of another shape, which only shows when update reaches into it
    except (ValueError, AttributeError, TypeError) as e:
        raise ValueError(f"{path}: {e}") from e
    if data != before:
        write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return data


def claude_code():
    # Copies, not links: whatever backs up or syncs ~/.claude keeps the files and not links into a version
    claude = os.path.join(HOME, ".claude")
    shutil.copyfile(os.path.join(REPO, "agent", "flights.md"), _made(os.path.join(claude, "agents", "flights.md")))
    shutil.copyfile(os.path.join(REPO, "skills", "broad-search", "SKILL.md"),
                    _made(os.path.join(claude, "skills", "broad-search", "SKILL.md")))
    return "Claude Code: subagent and skill copied"


def _desktop_folder():
    return os.path.join(HOME, "Library", "Application Support", "Claude") if sys.platform == "darwin" \
        else os.path.join(_config(), "Claude")


def claude_desktop():
    folder = _desktop_folder()
    if not os.path.isdir(folder):
        return "Claude Desktop: not installed, skipped"
    merge_json(os.path.join(folder, "claude_desktop_config.json"),
               lambda d: d.setdefault("mcpServers", {}).__setitem__("flights", SERVER))
    return "Claude Desktop: flights added; restart the app"


def codex():
    if not shutil.which("codex"):
        return "Codex: not installed, skipped"
    error = _run("codex", "mcp", "add", "flights", "--", FLIGHTS, "mcp")
    if error:
        return f"Codex: skipped, codex mcp add failed: {error}; {KEEPS}"
    # codex mcp add has no flag for env_vars, which passes variables through Codex's filtered environment
    path = _codex_config()
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    at = lines.index("[mcp_servers.flights]") + 1
    table = lines[at:next((i for i in range(at, len(lines)) if lines[i].startswith("[")), len(lines))]
    if not any(line.startswith("env_vars") for line in table):
        lines.insert(at, 'env_vars = ["DOCKER_HOST", "DOCKER_CONTEXT"]')
        write(path, "\n".join(lines) + "\n")
    skills(os.path.join(HOME, ".agents", "skills"))
    return "Codex: flights added, with the flights and broad-search skills"


def skills(folder):
    """The agent prompt becomes the flights skill, so outside Claude Code it has one source too."""
    with open(os.path.join(REPO, "agent", "flights.md"), encoding="utf-8") as f:
        _, front, body = f.read().split("---\n", 2)
    description = next((line for line in front.splitlines() if line.startswith("description: ")), None)
    if not description:
        raise ValueError(f"{f.name}: no description line")
    write(os.path.join(folder, "flights", "SKILL.md"), f"---\nname: flights\n{description}\n---\n{body}")
    shutil.copyfile(os.path.join(REPO, "skills", "broad-search", "SKILL.md"),
                    _made(os.path.join(folder, "broad-search", "SKILL.md")))


def plugin():
    """The plugin lives in ~/.codex/plugins, where the personal marketplace of Codex and ChatGPT Desktop points."""
    root = os.path.join(HOME, ".codex", "plugins", "flights")
    shutil.copyfile(os.path.join(REPO, "plugin", "plugin.json"), _made(os.path.join(root, "plugin.json")))
    write(os.path.join(root, "mcp.json"), json.dumps({
        "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "mcpServers": {"flights": {"type": "stdio", **SERVER}}}, indent=2) + "\n")
    skills(os.path.join(root, "skills"))
    entry = {"name": "flights", "source": {"source": "local", "path": "./.codex/plugins/flights"},
             "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"}

    def add(market):
        market.setdefault("name", "personal")
        market["plugins"] = [p for p in market.get("plugins", []) if p.get("name") != "flights"] + [entry]
    merge_json(os.path.join(HOME, ".agents", "plugins", "marketplace.json"), add)
    return "Plugin: flights in the personal marketplace; install it from ChatGPT Desktop's Plugins Directory"


def links():
    """Started at login and again if it fails: systemd on Linux, launchd on macOS. Restarted, so an update counts."""
    return launchd() if sys.platform == "darwin" else systemd()


def systemd():
    path = _unit()
    write(path, f"[Unit]\nDescription=flights: short links on {BASE}\n\n"
                "[Service]\nExecStart=%h/.local/bin/flights links\nRestart=on-failure\nRestartSec=2\n\n"
                "[Install]\nWantedBy=default.target\n")
    for step in (["daemon-reload"], ["enable", UNIT], ["restart", UNIT]):
        error = _run("systemctl", "--user", *step)
        if error:
            return f"Links: wrote {path}, but systemctl --user {step[0]} failed: {error}"
    return f"Links: {BASE}, served by the systemd user service {UNIT}"


def launchd():
    """Written to the launchd docs, not yet run on a Mac."""
    path = _unit()
    write(path, plistlib.dumps({"Label": LABEL, "ProgramArguments": SERVE, "RunAtLoad": True,
                                "KeepAlive": True}).decode())
    domain = f"gui/{os.getuid()}"
    _run("launchctl", "bootout", domain, path)  # fails when it was not loaded, which is fine
    for _ in range(10):  # bootout returns before the job is gone, and bootstrap fails until it is
        error = _run("launchctl", "bootstrap", domain, path)
        if not error:
            return f"Links: {BASE}, served by the launchd agent {LABEL}"
        time.sleep(0.5)
    return f"Links: wrote {path}, but launchctl bootstrap failed: {error}"


def remove_claude_code():
    claude = os.path.join(HOME, ".claude")
    return "subagent and skill removed" if _drop(
        os.path.join(claude, "agents", "flights.md"),
        os.path.join(claude, "skills", "broad-search", "SKILL.md")) else "not there, skipped"


def remove_claude_desktop():
    folder, found = _desktop_folder(), []
    if not os.path.isdir(folder):
        return "not installed, skipped"
    merge_json(os.path.join(folder, "claude_desktop_config.json"),
               lambda d: found.append(d.get("mcpServers", {}).pop("flights", None)))
    return "flights removed; restart the app" if any(found) else "not there, skipped"


def remove_codex():
    for name in ("flights", "broad-search"):
        _drop(os.path.join(HOME, ".agents", "skills", name, "SKILL.md"))
    if shutil.which("codex"):
        error = _run("codex", "mcp", "remove", "flights")
        if error:
            raise ValueError(f"codex mcp remove: {error}")
        return "flights removed, with its skills"
    path = _codex_config()
    with contextlib.suppress(FileNotFoundError), open(path, encoding="utf-8") as f:
        if "[mcp_servers.flights]" in f.read():
            return f"not installed, skipped; {path} still names flights"
    return "not installed, skipped"


def remove_plugin():
    root = os.path.join(HOME, ".codex", "plugins", "flights")
    market = os.path.join(HOME, ".agents", "plugins", "marketplace.json")
    there, found = os.path.isdir(root), []

    def drop(data):
        kept = [p for p in data.get("plugins", []) if p.get("name") != "flights"]
        if len(kept) < len(data.get("plugins", [])):
            found.append(True)
            data["plugins"] = kept
    left = merge_json(market, drop)
    # All plugin() writes where there was no marketplace
    if found and left == {"name": "personal", "plugins": []}:
        os.remove(market)
    if there:
        shutil.rmtree(root)
    return "removed; if ChatGPT Desktop has it installed, remove it there too" if there or found else "not there, skipped"


def remove_links():
    path = _unit()
    if not os.path.exists(path):
        return "not there, skipped"
    if sys.platform == "darwin":
        error = _run("launchctl", "bootout", f"gui/{os.getuid()}", path)
    else:
        error = _run("systemctl", "--user", "disable", "--now", UNIT)
    # It also fails where nothing could start it
    if error and answers():
        raise ValueError(f"{error}; the link server still runs")
    os.remove(path)
    if sys.platform != "darwin":
        _run("systemctl", "--user", "daemon-reload")
    return "service removed"


def _drop(*paths):
    """Whether any of the files was there. A skill's folder goes too, unless it holds something else."""
    there = [path for path in paths if os.path.lexists(path)]
    for path in there:
        os.remove(path)
        if os.path.basename(path) == "SKILL.md":
            with contextlib.suppress(OSError):
                os.rmdir(os.path.dirname(path))
    return bool(there)


def _config():
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")


def _codex_config():
    return os.path.join(os.environ.get("CODEX_HOME") or os.path.join(HOME, ".codex"), "config.toml")


def _unit():
    return os.path.join(HOME, "Library", "LaunchAgents", f"{LABEL}.plist") if sys.platform == "darwin" \
        else os.path.join(_config(), "systemd", "user", UNIT)


def _run(*args):
    """The error of a command, or None when it worked."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    return ((r.stderr or r.stdout).strip() or f"exit {r.returncode}") if r.returncode else None


def _made(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def main():
    print(claude_code())
    for setup in (claude_desktop, codex, plugin, links):
        try:
            print(setup())
        except (OSError, ValueError) as e:
            # A client set up before follows current anyway. One set up by an older install keeps a clone's path
            print(f"{setup.__name__}: skipped: {e}; {KEEPS}")
    # Here, not in release.py: an update runs the release.py of the version it leaves, and this file is the new one's
    subprocess.run([FLIGHTS, "_isolation"], stdin=subprocess.DEVNULL)


def remove():
    """Takes every client's setup out, and returns 1 if one still has something."""
    left = 0
    for client, undo in (("Claude Code", remove_claude_code), ("Claude Desktop", remove_claude_desktop),
                         ("Codex", remove_codex), ("Plugin", remove_plugin), ("Links", remove_links)):
        try:
            print(f"{client}: {undo()}")
        except (OSError, ValueError) as e:
            print(f"{client}: failed: {e}")
            left = 1
    return left


if __name__ == "__main__":
    sys.exit(remove() if sys.argv[2:] == ["remove"] else main())
