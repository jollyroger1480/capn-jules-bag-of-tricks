"""`bag do`: a private cheat sheet of shell commands, run by name.

The entries live in `commands.json` next to bag's config.json (mode 0600), never in the repo.
Without that file a few generic examples are used. An entry:

    {"name": "tail-log", "what": "Follow a log file.", "cmd": "tail -n {lines} -F {file}",
     "args": {"lines": "50", "file": null}, "tags": ["logs"], "box": "nas", "danger": false}

`args` names the {placeholders} of `cmd`; null means required. Each value is shell-quoted, so a
placeholder has to stand outside quotes. `box` (an ssh name, or "{arg}") runs the command there.
`danger` entries ask first, and need --yes without a terminal.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import signal
import subprocess
import sys
from typing import Any

from . import config
from .safety import find_secrets, safe_ssh_target, write_private

FILE_NAME = "commands.json"
EXAMPLES: list[dict[str, Any]] = [
    {"name": "disk-free", "what": "Free space on every mounted disk.", "cmd": "df -h", "tags": ["disk"]},
    {"name": "disk-biggest", "what": "Biggest folders under a path.",
     "cmd": "du -xh --max-depth=1 {path} 2>/dev/null | sort -rh | head -n {count}",
     "args": {"path": ".", "count": "15"}, "tags": ["disk"]},
    {"name": "ports-listening", "what": "Listening TCP ports and their processes.", "cmd": "ss -ltnp",
     "tags": ["network"]},
    {"name": "mem-free", "what": "RAM and swap in use.", "cmd": "free -h", "tags": ["memory"]},
    {"name": "mem-top", "what": "Processes using the most memory.", "cmd": "ps aux --sort=-%mem | head -n {count}",
     "args": {"count": "11"}, "tags": ["memory"]},
]

# {name} or {name=default}; ${name}, %{name} (curl) and \{name} are not placeholders.
PLACEHOLDER_RE = re.compile(r"(?<![$\\%])\{([A-Za-z][A-Za-z0-9_-]*)(?:=([^{}]*))?\}")
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
# Words after which the shell reads an argument a second time, so quoting it once is not enough.
REPARSERS = frozenset({"ssh", "eval", "watch", "su", "let", "[["})


class SheetError(Exception):
    """A message for the user; nothing was run or written."""


def sheet_path() -> Any:
    return config.CONFIG_DIR / FILE_NAME


def load() -> tuple[dict[str, Any], bool]:
    """The whole document and whether it came from the private file."""
    path = sheet_path()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {"commands": [dict(e) for e in EXAMPLES]}, False
    except (OSError, ValueError) as exc:
        raise SheetError(f"cannot read {path}: {exc}") from exc
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise SheetError(f"{path} is not valid JSON, left untouched: {exc}") from exc
    entries = doc.get("commands") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        raise SheetError(f'{path} must hold {{"commands": [...]}}, left untouched')
    seen: set[str] = set()
    for i, e in enumerate(entries, 1):
        ok = (isinstance(e, dict) and all(isinstance(e.get(k), str) and e[k] for k in ("name", "cmd"))
              and isinstance(e.get("args", {}), dict) and isinstance(e.get("tags", []), list)
              and isinstance(e.get("what", ""), str) and isinstance(e.get("box", ""), str))
        if not ok or e["name"] in seen:
            raise SheetError(f"{path}: entry {i} is incomplete, mistyped, or a repeated name")
        seen.add(e["name"])
    return doc, True


def save(doc: dict[str, Any]) -> None:
    path = sheet_path()
    if path.is_symlink():  # replace the file it points at, not the link
        path = path.resolve()
    write_private(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def check_template(cmd: str, names: set[str]) -> None:
    """Refuse a placeholder where one layer of quoting would not keep the value inert."""
    spots = {m.start(): m.group(1) for m in PLACEHOLDER_RE.finditer(cmd) if m.group(1) in names}
    if not spots:
        return
    if re.search(r"(?<!<)<<(?!<)", cmd):
        raise SheetError("placeholders cannot be used with a here-document")
    quote, word, words, i = "", "", [], 0
    while i < len(cmd):
        ch = cmd[i]
        if i in spots:
            if quote:
                raise SheetError(f"{{{spots[i]}}} is inside quotes; take the quotes off, bag quotes the value")
            bad = REPARSERS.intersection(w.rsplit("/", 1)[-1] for w in words)
            if bad:
                raise SheetError(f"{{{spots[i]}}} follows `{min(bad)}`, which reads it again; use the box field")
        if quote:
            if ch == "\\" and quote != "'":
                i += 1
            elif ch == quote[-1]:
                quote = ""
        elif ch == "\\":
            word += cmd[i:i + 2]
            i += 1
        elif ch in "'\"`":
            quote = "$'" if ch == "'" and word.endswith("$") else ch
        elif ch == "#" and not word:
            end = cmd.find("\n", i)
            end = len(cmd) if end < 0 else end
            if any(i < at < end for at in spots):
                raise SheetError("a placeholder cannot sit in a comment")
            i = end
            continue
        elif ch in " \t;|&()<>\n":
            if word:
                words.append(word)
                word = ""
            if ch in ";|&()\n":
                words = []
        else:
            word += ch
        i += 1


def quote(value: str) -> str:
    """shlex.quote that still lets a leading ~/ mean the home folder."""
    if value == "~":
        return value
    if value.startswith("~/"):
        return "~/" + (shlex.quote(value[2:]) if value[2:] else "")
    return shlex.quote(value)


def fill(entry: dict[str, Any], given: list[str], ask: bool = False, ask_all: bool = False) -> list[str]:
    """The argv for an entry: values from `given` (positional or key=value), defaults, or a prompt."""
    declared: dict[str, Any] = entry.get("args", {})
    values: dict[str, str] = {}
    positional: list[str] = []
    for item in given:
        key, sep, val = item.partition("=")
        if sep and key in declared:
            values[key] = val
        else:
            positional.append(item)
    free = [k for k in declared if k not in values]
    if len(positional) > len(free):
        takes = " ".join(f"{{{k}}}" for k in declared) or "no arguments"
        raise SheetError(f"{entry['name']} takes {takes}; too many given")
    values.update(zip(free, positional))
    for key, default in declared.items():
        if key in values:
            continue
        if ask and (default is None or ask_all):
            hint = "" if default is None else f" [{default}]"
            print(f"{key}{hint}: ", end="", file=sys.stderr, flush=True)
            answer = sys.stdin.readline().rstrip("\n")
            if answer:
                values[key] = answer
                continue
        if default is None:
            raise SheetError(f"{entry['name']} needs {key}=...")
        values[key] = str(default)

    cmd = entry["cmd"]
    check_template(cmd, set(declared))
    cmd = PLACEHOLDER_RE.sub(lambda m: quote(values[m.group(1)]) if m.group(1) in declared else m.group(0), cmd)
    box = entry.get("box", "")
    if not box:
        return ["bash", "-c", cmd]
    m = PLACEHOLDER_RE.fullmatch(box)
    if m and m.group(1) in declared:
        box = values[m.group(1)]
    if not safe_ssh_target(box):
        raise SheetError(f"not an ssh host name: {box!r}")
    return ["ssh", *(["-t"] if sys.stdin.isatty() and sys.stdout.isatty() else []), box, cmd]


def run_entry(entry: dict[str, Any], given: list[str], yes: bool, ask_all: bool = False) -> int:
    tty = sys.stdin.isatty()
    argv = fill(entry, given, ask=tty, ask_all=ask_all)
    shown = argv[2] if argv[0] == "bash" else shlex.join(argv)
    print(f"$ {shown}", file=sys.stderr, flush=True)
    if entry.get("danger") and not yes:
        if not tty:
            raise SheetError(f"{entry['name']} is marked danger and there is no terminal to ask; pass --yes")
        print("Run it? [y/N] ", end="", file=sys.stderr, flush=True)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            print("not run", file=sys.stderr)
            return 1
    sys.stdout.flush()
    # Ctrl-C ends the command (a followed log, say), not bag before it has the exit code.
    old = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        code = subprocess.call(argv)
    except OSError as exc:
        raise SheetError(f"cannot start {argv[0]}: {exc}") from exc
    finally:
        signal.signal(signal.SIGINT, old)
    return code if code >= 0 else 128 - code


def search(entries: list[dict[str, Any]], words: list[str]) -> list[dict[str, Any]]:
    """Entries holding any of the words, best first: a hit in the name counts most."""
    ranked = []
    for e in entries:
        fields = ((e["name"], 4), (" ".join(map(str, e.get("tags", []))), 3), (e.get("what", ""), 2), (e["cmd"], 1))
        score = sum(max((w for text, w in fields if word.lower() in text.lower()), default=0) for word in words)
        if score:
            ranked.append((-score, e["name"], e))
    return [e for _, _, e in sorted(ranked, key=lambda r: r[:2])]


def by_tag(entries: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        groups.setdefault(str((e.get("tags") or ["other"])[0]), []).append(e)
    return sorted(groups.items())


def line(e: dict[str, Any], width: int) -> str:
    mark = "!" if e.get("danger") else " "
    return f"{mark} {e['name']:<{width}s}  {e.get('what', '')}"


def print_list(entries: list[dict[str, Any]], numbered: bool = False) -> list[dict[str, Any]]:
    width = max((len(e["name"]) for e in entries), default=0)
    order: list[dict[str, Any]] = []
    for tag, group in by_tag(entries):
        print(f"{tag}:")
        for e in group:
            order.append(e)
            print((f"{len(order):>3d}" if numbered else "") + line(e, width))
    return order


def pick(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    fzf = shutil.which("fzf")
    if fzf:
        width = max(len(e["name"]) for e in entries)
        rows, lookup = [], {}
        for tag, group in by_tag(entries):
            for e in group:
                row = f"{tag:<10s} {line(e, width)}"
                rows.append(row)
                lookup[row] = e
        done = subprocess.run([fzf, "--prompt=bag do> ", "--no-sort", "--reverse"], input="\n".join(rows),
                              stdout=subprocess.PIPE, text=True, check=False)
        return lookup.get(done.stdout.rstrip("\n"))
    order = print_list(entries, numbered=True)
    print("number or name (Enter quits): ", end="", flush=True)
    answer = sys.stdin.readline().strip()
    if not answer:
        return None
    if answer.isdecimal() and 0 < int(answer) <= len(order):
        return order[int(answer) - 1]
    for e in order:
        if e["name"] == answer:
            return e
    raise SheetError(f"no entry {answer!r}")


def add(name: str, cmd: str, what: str, tags: list[str], box: str, danger: bool) -> None:
    if not NAME_RE.match(name):
        raise SheetError("a name is short kebab-case, like disk-free")
    if not what:
        raise SheetError("--add needs --what \"one sentence\"")
    if find_secrets(cmd) or find_secrets(what):
        raise SheetError("that looks like it holds a key or password; not saved")
    args: dict[str, str | None] = {}
    for m in PLACEHOLDER_RE.finditer(f"{cmd}\n{box}"):
        if args.get(m.group(1)) is None:
            args[m.group(1)] = m.group(2)
    cmd = PLACEHOLDER_RE.sub(lambda m: f"{{{m.group(1)}}}", cmd)
    box = PLACEHOLDER_RE.sub(lambda m: f"{{{m.group(1)}}}", box)
    check_template(cmd, set(args))
    entry: dict[str, Any] = {"name": name, "what": what, "cmd": cmd}
    if args:
        entry["args"] = args
    if tags:
        entry["tags"] = tags
    if box:
        entry["box"] = box
    if danger:
        entry["danger"] = True
    doc, private = load()
    entries = doc["commands"] if private else []
    old = [i for i, e in enumerate(entries) if e["name"] == name]
    if old:
        entries[old[0]] = entry
    else:
        entries.append(entry)
    doc["commands"] = entries
    save(doc)
    print(f"{'replaced' if old else 'added'} {name} in {sheet_path()}")


def cli_args(p: argparse.ArgumentParser) -> None:
    p.description += (
        f". Entries are read from {FILE_NAME} next to bag's config.json. A name runs that entry with "
        "positional or key=value arguments; other words only list matches."
    )
    p.add_argument("words", nargs="*", help="Entry name and its arguments, or words to search for")
    act = p.add_mutually_exclusive_group()
    act.add_argument("--list", nargs="?", const="", metavar="TAG", help="List entries, or those with one tag")
    act.add_argument("--show", metavar="NAME", help="Print one entry without running it")
    act.add_argument("--add", nargs=2, metavar=("NAME", "CMD"), help="Add or replace; CMD may hold {arg=default}")
    act.add_argument("--remove", metavar="NAME")
    p.add_argument("--what", default="", help="With --add: one sentence")
    p.add_argument("--tag", action="append", default=[], help="With --add (repeatable)")
    p.add_argument("--box", default="", help="With --add: ssh host to run on, or {arg=default}")
    p.add_argument("--danger", action="store_true", help="With --add: ask before running")
    p.add_argument("--yes", action="store_true", help="Run a danger entry without asking")
    p.add_argument("--json", action="store_true")


def cli_run(args: argparse.Namespace) -> int:
    try:
        return _run(args)
    except SheetError as exc:
        print(f"bag do: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"bag do: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130


def _run(args: argparse.Namespace) -> int:
    if args.add:
        add(args.add[0], args.add[1], args.what, args.tag, args.box, args.danger)
        return 0
    doc, private = load()
    entries: list[dict[str, Any]] = doc["commands"]
    names = {e["name"]: e for e in entries}
    wanted = args.show or args.remove
    if wanted and wanted not in names:
        raise SheetError(f"no entry {wanted!r}")
    if args.remove:
        if not private:
            raise SheetError("there is no private file yet; the examples are built in")
        doc["commands"] = [e for e in entries if e["name"] != args.remove]
        save(doc)
        print(f"removed {args.remove}")
        return 0
    if args.show:
        entry = names[args.show]
        if args.json:
            print(json.dumps(entry, indent=2))
            return 0
        for key in ("name", "what", "cmd", "box"):
            if entry.get(key):
                print(f"{key + ':':<8s}{entry[key]}")
        for key, default in entry.get("args", {}).items():
            print(f"{'arg:':<8s}{key}" + (" (required)" if default is None else f" = {default}"))
        if entry.get("tags"):
            print(f"{'tags:':<8s}{', '.join(map(str, entry['tags']))}")
        if entry.get("danger"):
            print(f"{'danger:':<8s}yes, asks first")
        return 0
    if args.list is not None:
        shown = [e for e in entries if not args.list or args.list in e.get("tags", [])]
        if args.json:
            print(json.dumps(shown, indent=2))
        else:
            print_list(shown)
        if not shown:
            print(f"no entries tagged {args.list!r}", file=sys.stderr)
        return 0 if shown else 1
    if not args.words:
        if args.json:
            print(json.dumps(entries, indent=2))
            return 0
        if not (sys.stdin.isatty() and sys.stdout.isatty()) or not entries:
            print_list(entries)
            return 0
        entry = pick(entries)
        return run_entry(entry, [], args.yes, ask_all=True) if entry else 0
    if args.words[0] in names and not args.json:
        return run_entry(names[args.words[0]], args.words[1:], args.yes)
    hits = search(entries, args.words)
    if args.json:
        print(json.dumps(hits, indent=2))
    elif hits:
        width = max(len(e["name"]) for e in hits[:10])
        for e in hits[:10]:
            print(line(e, width))
        print("nothing run; use: bag do <name>", file=sys.stderr)
    else:
        print(f"no entry matches {' '.join(args.words)!r}; see: bag do --list", file=sys.stderr)
    return 1
