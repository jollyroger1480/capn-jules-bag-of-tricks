"""One-line advice for an agent about to run a wasteful shell command.

Given a command such as `cat build.log` or `grep -r foo .`, `hint()` names the bag
command that answers the same question in fewer tokens, or returns None. It only
advises: it never blocks, never changes the command, and never runs it. It looks at
file sizes and at nothing inside a file.

`hooks/agent-hint.sh` starts this file directly with `python3 -I -S`, so it imports
nothing from the package and little from the standard library.
"""
from __future__ import annotations

import os
import sys

BIG_FILE = 12_000  # bytes: about 3,000 tokens, or a 300-line script
BIG_DATA = 4_000  # JSON, CSV, and logs shrink more, so they are worth a hint sooner
MANY_LINES = 150  # `head -n 20` is already cheap
MAX_COMMAND = 20_000

PREFIXES = {"sudo", "rtk", "time", "nice", "ionice", "env", "command", "stdbuf", "nohup"}
FIND_ACTIONS = {"-exec", "-execdir", "-delete", "-ok", "-okdir", "-quit", "-fprint", "-fprintf", "-fls"}
DIFF_SHORT = {"--stat", "--name-only", "--name-status", "--shortstat", "--numstat", "--quiet", "--exit-code",
              "--check", "--summary", "--dirstat"}
BOX_FACTS = {"free", "lscpu", "nproc", "uptime", "df", "nvidia-smi", "rocm-smi", "lsblk"}
BUILDERS = {
    "cargo": {"test", "build", "check", "clippy"},
    "go": {"test", "build", "vet"},
    "npm": {"test", "run"}, "pnpm": {"test", "run"}, "yarn": {"test", "run"},
    "mvn": set(), "gradle": set(), "make": set(), "pytest": set(), "tox": set(),
}
OPERATORS = set("();<>|&")


def _split(command: str, cwd: str) -> list[tuple[list[str], str]]:
    """Simple commands whose output reaches the agent, each with its working directory.

    A command that is piped, redirected, or captured with $( ) is left out: its output
    does not land in the chat.
    """
    import shlex

    at = command.find("<<")
    if at >= 0:  # a here-document is data, not commands
        end = command.find("\n", at)
        command = command[: end if end >= 0 else len(command)]
    lex = shlex.shlex(command.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""

    out: list[tuple[list[str], str]] = []
    words: list[str] = []
    hidden = False  # output goes to a file
    captured: list[bool] = []  # one entry per open "("
    skip = False  # the next word is a redirect target

    def close(piped: bool) -> None:
        nonlocal words, hidden, cwd
        if words and words[0] == "cd" and len(words) == 2:
            cwd = os.path.join(cwd, os.path.expanduser(words[1]))
        elif words and not piped and not hidden and not any(captured):
            out.append((words, cwd))
        words, hidden = [], False

    for tok in lex:
        if not set(tok) <= OPERATORS:
            if skip:
                skip = False
            else:
                words.append(tok)
            continue
        if ">" in tok or "<" in tok:
            skip = True
            if ">" in tok:
                if words and words[-1] == "2":
                    words.pop()  # only the error stream is redirected
                else:
                    hidden = True
            continue
        was_capture = bool(words) and words[-1].endswith("$")
        close(piped=tok in ("|", "|&"))
        for ch in tok:
            if ch == "(":
                captured.append(was_capture)
            elif ch == ")" and captured:
                captured.pop()
    close(piped=False)
    return out


def _strip_prefix(words: list[str]) -> list[str]:
    """`sudo FOO=1 timeout 60 cat x` -> `cat x`."""
    while words:
        head = words[0]
        if head in PREFIXES or ("=" in head and head.split("=", 1)[0].isidentifier()):
            words = words[1:]
        elif head == "timeout":
            rest = words[1:]
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
            words = rest[1:]
        else:
            break
    return words


def _show(text: str) -> str:
    """An argument quoted for the hint line, or a placeholder when it is long or odd."""
    import shlex

    return shlex.quote(text) if len(text) <= 120 and text.isprintable() else "<file>"


def _short_flags(args: list[str]) -> str:
    return "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))


def _count(args: list[str], default: int) -> int | None:
    """The N of `-n N`, `-nN`, `-N`, `--lines=N`; None when it is not a plain number."""
    value: str | None = None
    for i, arg in enumerate(args):
        if arg in ("-n", "--lines", "--tail"):
            value = args[i + 1] if i + 1 < len(args) else ""
        elif arg.startswith(("--lines=", "--tail=")):
            value = arg.split("=", 1)[1]
        elif arg.startswith("-n") and len(arg) > 2:
            value = arg[2:]
        elif arg[:1] == "-" and arg[1:].isdigit():
            value = arg[1:]
    if value is None:
        return default
    return int(value) if value.isdigit() else None


def _read_hint(files: list[str], cwd: str) -> str | None:
    """What to run instead of printing these files whole."""
    sized = []
    for name in files:
        try:
            path = os.path.join(cwd, os.path.expanduser(name))
            if os.path.isfile(path):
                sized.append((os.path.getsize(path), name))
        except (OSError, ValueError):
            continue
    if not sized:
        return None
    size, name = max(sized)
    ext = os.path.splitext(name)[1].lower()
    shown, kb = _show(name), f"{size / 1000:,.0f} KB"
    if size >= BIG_DATA:
        if ext == ".json":
            return f"`bag json {shown}` prints the schema and sample rows of this {kb} file"
        if ext in (".csv", ".tsv"):
            return f"`bag csv {shown}` prints the columns and sample rows of this {kb} file"
        if ext in (".log", ".out", ".err") or ".log." in os.path.basename(name):
            return f"`bag log {shown}` prints only the errors and their context from this {kb} file"
    if size >= BIG_FILE:
        return f"`bag outline {shown}` lists what is in this {kb} file, then `bag slice {shown} <name or 120-180>` prints a part"
    return None


def _git_hint(args: list[str], cwd: str) -> str | None:
    while args and args[0].startswith("-"):
        if args[0] in ("-C", "-c") and len(args) > 1:
            cwd = os.path.join(cwd, args[1]) if args[0] == "-C" else cwd
            args = args[2:]
        else:
            args = args[1:]
    if args[:1] != ["diff"]:
        return None
    rest = args[1:]
    if any(a.split("=", 1)[0] in DIFF_SHORT or a == "--" for a in rest):
        return None
    if any(os.path.exists(os.path.join(cwd, a)) for a in rest if not a.startswith("-")):
        return None  # one path: bag diff has no path filter
    staged = " --staged" if "--staged" in rest or "--cached" in rest else ""
    return f"`bag diff{staged}` skips lockfiles and binaries, names the changed functions, and caps the size"


def _log_hint(cmd: str, args: list[str]) -> str | None:
    """journalctl, dmesg, docker logs, kubectl logs."""
    if any(a == "--follow" for a in args) or (cmd != "dmesg" and "f" in _short_flags(args)):
        return None
    count = _count(args, 10**9)
    if count is not None and count <= 50:
        return None
    if cmd == "journalctl":
        for i, arg in enumerate(args):
            unit = ""
            if arg in ("-u", "--unit", "--user-unit"):
                unit = args[i + 1] if i + 1 < len(args) else ""
            elif arg.startswith(("--unit=", "--user-unit=")):
                unit = arg.split("=", 1)[1]
            elif arg.startswith("-u"):
                unit = arg[2:]
            if unit:
                return f"`bag svc {_show(unit)}` prints the unit's state and its last relevant log lines"
    return "add `2>&1 | bag log` to keep only the errors and their context"


def _hint_one(words: list[str], cwd: str) -> str | None:
    cmd, args = os.path.basename(words[0]), words[1:]
    plain = [a for a in args if not a.startswith("-")]
    flags = _short_flags(args)
    if cmd == "find":
        if FIND_ACTIONS & set(args):
            return None
        if "-maxdepth" in args:
            depth = args[args.index("-maxdepth") + 1:][:1]
            if depth and depth[0] in ("0", "1", "2"):
                return None
        return "`bag find <words>` looks up known projects and models, `bag tree <dir>` shows a folder, `bag grep` searches contents"
    if (cmd == "ls" and ("R" in flags or "--recursive" in args)) or (cmd == "tree" and "L" not in flags):
        return f"`bag tree{' ' + _show(plain[0]) if plain else ''}` shows the layout with file counts and a line cap"
    if cmd in ("grep", "egrep", "fgrep", "rg"):
        if cmd != "rg" and not (set(flags) & set("rR") or "--recursive" in args):
            return None
        if set(flags) & set("lLcqm") or any(a.startswith(("--files", "--count", "--quiet", "--max-count", "--json")) for a in args):
            return None
        if plain and os.path.isfile(os.path.join(cwd, plain[-1])):
            return None
        return "`bag grep <pattern> [path]` groups the hits per file, names the function, and caps the output"
    if cmd in ("cat", "less", "more", "bat", "batcat"):
        return _read_hint(plain, cwd)
    if cmd in ("head", "tail"):
        if set(flags) & set("fFc") or any(a.startswith(("--follow", "--bytes")) for a in args):
            return None
        count = _count(args, 10)
        return _read_hint(plain, cwd) if count is None or count > MANY_LINES else None
    if cmd == "git":
        return _git_hint(args, cwd)
    if cmd in ("journalctl", "dmesg"):
        return _log_hint(cmd, args)
    if cmd in ("docker", "podman", "kubectl") and args[:1] == ["logs"]:
        return _log_hint(cmd, args[1:])
    if cmd == "systemctl":
        if "--failed" in args:
            return "`bag svc` lists the failed units"
        if plain[:1] == ["status"] and len(plain) == 2:
            return f"`bag svc {_show(plain[1])}` prints the unit's state and its last relevant log lines"
        return None
    if (cmd in ("ss", "netstat") and "l" in flags) or (cmd == "lsof" and "i" in flags):
        return "`bag ports` prints listening ports, the busiest processes, and GPU load"
    if cmd.startswith("python") and args[:1] == ["-m"]:
        cmd, args = (args[1:2] or [""])[0], args[2:]
    if cmd in BUILDERS or cmd == "unittest":
        wanted = BUILDERS.get(cmd) or set()
        if wanted and not (args and args[0] in wanted):
            return None
        if {"--version", "--help", "-h", "-V"} & set(args):
            return None
        return "`bag run -- <command>` prints the result, errors, and last lines, and keeps the full log in a file"
    return None


def hint(command: str, cwd: str | None = None) -> str | None:
    """One line of advice for `command`, or None when bag would not do it cheaper."""
    if not command or len(command) > MAX_COMMAND:
        return None
    try:
        parts = _split(command, cwd or os.getcwd())
        facts = set()
        for words, where in parts:
            words = _strip_prefix(words)
            if not words:
                continue
            found = _hint_one(words, where)
            if found:
                return f"bag hint: {found}."
            facts.add(os.path.basename(words[0]))
    except (ValueError, OSError):  # unbalanced quotes, or a working directory that is gone
        return None
    if len(facts & BOX_FACTS) >= 2:
        return "bag hint: `bag sys` prints cores, RAM, swap, load, GPU, and disks in one go."
    return None


def main(argv: list[str]) -> int:
    """`agent_hint.py "<command>"` prints the line. With no argument it is a hook: JSON in, JSON out.

    Always exits 0: advice must never stop a command.
    """
    if argv:
        line = hint(" ".join(argv))
        if line:
            print(line)
        return 0
    import json

    try:
        event = json.loads(sys.stdin.read())
        tool_input = event.get("tool_input") or {}
        line = hint(str(tool_input.get("command") or ""), event.get("cwd") or None)
    except (ValueError, AttributeError, TypeError):
        return 0
    if line:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": line}}))
    return 0


def hook_command() -> str:
    """Command line for the hook: the fast shell wrapper of a checkout, else this file."""
    import shlex

    here = os.path.dirname(os.path.realpath(__file__))
    script = os.path.join(os.path.dirname(here), "hooks", "agent-hint.sh")
    if os.access(script, os.X_OK):
        return shlex.quote(script)
    return f"python3 -I -S {shlex.quote(os.path.join(here, 'agent_hint.py'))}"


def install_text(command: str) -> str:
    """How to wire the hook. bag never edits an agent's settings itself."""
    import json

    entry = {"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 5}]}
    ]}}
    return (
        "# Agent hint hook: prints one line of advice before a wasteful shell command. It never blocks.\n"
        "# Claude Code: merge this into ~/.claude/settings.json (all projects) or .claude/settings.json (one project).\n"
        "# If PreToolUse already has entries, add this one to the list.\n"
        f"{json.dumps(entry, indent=2)}\n"
        "# Other agents: run this with the command as its argument; it prints the advice or nothing.\n"
        f"#   {command} 'cat build.log'\n"
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
