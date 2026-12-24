"""Shared safety helpers used by every command.

One place for: which filenames hold secrets, the secret patterns and the
`redact()` that keeps them out of printed output, a git command prefix that
stops a hostile repo from running its own programs, bounded file reads that
refuse symlinks leaving the root, and private (0700/0600) cache writes.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

# --- secret-bearing file names -------------------------------------------------

SECRET_FILENAMES = frozenset({
    ".env", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials", "credentials.json",
    "service_account.json", "client_secret.json", ".netrc", "_netrc", ".htpasswd", ".pgpass",
})
SECRET_FILE_EXTS = frozenset({".pem", ".key", ".p12", ".pfx", ".kdbx", ".jks", ".keystore"})
# Globs for tools that filter by pattern (ripgrep, rsync). Keep in step with is_secret_name().
SECRET_GLOBS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "*.jks", "*.keystore",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "credentials", "credentials.json",
    "service_account*.json", "client_secret*.json", ".netrc", "_netrc", ".htpasswd", ".pgpass",
)
ENV_TEMPLATE_SUFFIXES = ("example", "sample", "template", "dist", "defaults", "tmpl")
BACKUP_SUFFIXES = (".bak", ".orig", ".old", ".save", ".swp", ".swo", ".rej", ".tmp", "~")


def strip_backup_suffix(name: str) -> str:
    """`.env.bak~` -> `.env`: a backup copy of a secret file is still a secret file."""
    changed = True
    while changed and name:
        changed = False
        for suf in BACKUP_SUFFIXES:
            if name.endswith(suf) and len(name) > len(suf):
                name = name[: -len(suf)]
                changed = True
    return name


def is_secret_name(name: str) -> bool:
    """True when a file of this name normally holds credentials (never read or print it)."""
    low = strip_backup_suffix(name.lower())
    if low.endswith(".pub"):
        return False
    if low in SECRET_FILENAMES:
        return True
    if low.startswith(".env."):
        return low.rsplit(".", 1)[-1] not in ENV_TEMPLATE_SUFFIXES
    if os.path.splitext(low)[1] in SECRET_FILE_EXTS:
        return True
    return any(fnmatch(low, g) for g in ("id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
                                         "service_account*.json", "client_secret*.json"))


# --- secret patterns -----------------------------------------------------------

_KEY_WORDS = (
    r"api[_-]?key|api[_-]?secret|secret[_-]?key|access[_-]?key|access[_-]?token|auth[_-]?token|"
    r"client[_-]?secret|db[_-]?password|private[_-]?key|_authtoken"
)
# (rule name, pattern). When a pattern has group 1, group 1 is the secret value.
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    # A key holds an unbroken run of 20 characters, or 12 with a digit (UUID style). A slug such
    # as "desk-sk-6000-ergonomic-keyboard" has neither.
    ("openai-key", re.compile(
        r"\bsk-(?:proj-)?(?=[A-Za-z0-9_-]{0,200}?(?:[A-Za-z0-9]{20}|(?=[A-Za-z]{0,11}[0-9])[A-Za-z0-9]{12}))"
        r"[A-Za-z0-9_-]{24,}"
    )),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{28,}|\bgithub_pat_[A-Za-z0-9_]{30,}")),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("aws-secret-key", re.compile(r"(?i)aws_secret_access_key[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9/+]{40})(?![A-Za-z0-9/+])")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{16,}")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}|\bxapp-[A-Za-z0-9-]{16,}")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}")),
    ("huggingface-token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("telegram-bot-token", re.compile(r"\b[0-9]{8,11}:AA[A-Za-z0-9_-]{30,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("url-credentials", re.compile(r"\b[a-z][a-z0-9+.-]{1,20}://[^\s/:@\"']{1,64}:([^\s/@\"']{6,128})@[A-Za-z0-9.-]+")),
    ("generic-secret-assign", re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-]){0,6}(?:" + _KEY_WORDS + r")[\"']?\s*[:=]\s*[\"']([A-Za-z0-9/+_.=-]{16,})[\"']"
    )),
    ("password-assign", re.compile(
        r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-]){0,6}(?:password|passwd)[\"']?\s*[:=]\s*[\"']([^\"'\s]{8,})[\"']"
    )),
    ("env-secret-assign", re.compile(
        r"^[ \t]*(?:export[ \t]+)?[A-Z][A-Z0-9_]{0,60}(?:API_?KEY|SECRET|SECRET_KEY|ACCESS_KEY|PRIVATE_KEY|TOKEN|PASSWORD|PASSWD)"
        r"=[\"']?([A-Za-z0-9/+_.:@%=-]{12,})[\"']?[ \t]*$",
        re.M,
    )),
]

# Text that every match of a rule must contain, folded with fold(). Looking for it first is far
# cheaper than running the pattern. Every rule needs an entry.
_KEY_LITERALS = tuple(
    f"{a}{sep}{b}" for a, b in (
        ("api", "key"), ("api", "secret"), ("secret", "key"), ("access", "key"), ("access", "token"),
        ("auth", "token"), ("client", "secret"), ("db", "password"), ("private", "key"),
    ) for sep in ("", "_", "-")
)
RULE_LITERALS: dict[str, tuple[str, ...]] = {
    "private-key": ("private key",),
    "anthropic-key": ("sk-ant-",),
    "openai-key": ("sk-",),
    "github-token": ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_"),
    "gitlab-token": ("glpat-",),
    "aws-access-key": ("akia", "asia"),
    "aws-secret-key": ("aws_secret_access_key",),
    "google-api-key": ("aiza",),
    "stripe-key": ("k_live_",),
    "slack-token": ("xox", "xapp-"),
    "npm-token": ("npm_",),
    "huggingface-token": ("hf_",),
    "telegram-bot-token": (":aa",),
    "jwt": (".eyj",),
    "url-credentials": ("://",),
    "generic-secret-assign": _KEY_LITERALS,  # covers _authtoken
    "password-assign": ("password", "passwd"),
    "env-secret-assign": ("key=", "secret=", "token=", "password=", "passwd="),
}


def fold(text: str) -> str:
    """Lower case the way `(?i)` compares: a dotted, dotless, or long-s letter equals the plain one.

    Newlines stay where they are, so line numbers in the folded text fit the original.
    """
    if text.isascii():
        return text.lower()
    return text.casefold().replace("\u0307", "").replace("\u0131", "i")


def rules_for(folded: str) -> list[tuple[str, re.Pattern[str]]]:
    """The patterns that can match a text, given the text folded with fold()."""
    return [(rule, rx) for rule, rx in SECRET_PATTERNS
            if any(lit in folded for lit in RULE_LITERALS[rule])]


PLACEHOLDER_HINTS = ("example", "placeholder", "your_", "your-", "replace_me", "changeme", "dummy", "xxxx", "000000", "redacted")
ALLOW_PRAGMA = "bag-scrub: allow"


def is_placeholder(value: str) -> bool:
    low = value.lower()
    if any(h in low for h in PLACEHOLDER_HINTS):
        return True
    return value[:1] in "$<{%" or "${" in value or "{{" in value


def secret_value(m: re.Match[str]) -> str:
    return m.group(1) if m.re.groups and m.group(1) else m.group(0)


def find_secrets(line: str) -> list[tuple[str, re.Match[str]]]:
    """Every real (non-placeholder) secret match on one line; overlapping rules report once."""
    if ALLOW_PRAGMA in line:
        return []
    out: list[tuple[str, re.Match[str]]] = []
    taken: list[tuple[int, int]] = []
    for rule, rx in rules_for(fold(line)):
        for m in rx.finditer(line):
            val = secret_value(m)
            if is_placeholder(val):
                continue
            idx = 1 if m.re.groups and m.group(1) else 0
            span = m.span(idx)
            if any(span[0] < e and s < span[1] for s, e in taken):
                continue
            taken.append(span)
            out.append((rule, m))
    return out


def mask(value: str) -> str:
    return value[:4] + "…[redacted]" if len(value) > 8 else "[redacted]"


_KEY_BLOCK_RE = re.compile(
    r"(-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----)(.*?)"
    r"(-----END (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.S,
)


def _mask_key_block(m: re.Match[str]) -> str:
    head, body, end = m.groups()
    if not body.strip():
        return m.group(0)
    nl = "\n" if "\n" in body else ""
    tail = nl + end if end else ("\n" if body.endswith("\n") else "")
    return f"{head}{nl}[redacted]{tail}"


def redact(text: str) -> str:
    """Mask secret values in text that is about to be printed.

    A private key is masked from its BEGIN line through its END line, or to the end of
    the text when the END line is missing (a cut-off key is still a key).
    """
    if not text:
        return text
    rules = rules_for(fold(text))
    if not rules:
        return text
    text = _KEY_BLOCK_RE.sub(_mask_key_block, text)
    for _rule, rx in rules:
        text = rx.sub(_mask_match, text)
    return text


def _mask_match(m: re.Match[str]) -> str:
    if m.re.groups and m.group(1):
        s, e = m.span(1)
        whole = m.group(0)
        return whole[: s - m.start()] + mask(m.group(1)) + whole[e - m.start():]
    if m.group(0).startswith("-----BEGIN"):
        return m.group(0)
    return mask(m.group(0))


# --- untrusted text ------------------------------------------------------------

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x80-\x9f\u202a-\u202e\u2066-\u2069]")


def strip_control(text: str) -> str:
    """Drop terminal escapes and bidi overrides from text taken from a repo (names, README)."""
    return _CONTROL_RE.sub("", text)


# --- git -----------------------------------------------------------------------

# Reading a repo must not run programs the repo names in its own .git/config.
# Closed here, for every command built by git_cmd():
#   core.fsmonitor, core.pager        switched off
#   core.hooksPath and .git/hooks     `git status` can fire post-index-change
#   log.showSignature                 would start gpg.program
#   core.sshCommand, remote.*         a partial clone fetches missing objects while it
#                                     diffs; with every transport refused, nothing starts
#   diff.<x>.textconv/command, diff.external, and `git status` inside submodules, which
#                                     have a config of their own: GIT_SAFE_FLAGS
#   filter.<x>.clean/smudge/process   blanked by name: _filter_overrides()
# Not closed:
#   - core.worktree and include.path can point git at other files you can read. git runs
#     nothing from them, but their names or content can show up in a diff.
#   - filters in your own ~/.gitconfig or /etc/gitconfig still run (git-lfs needs that).
#     A filter set in the repo's config is off, so a touched file under
#     `git lfs install --local` shows as changed.
#   - uncommitted edits inside a submodule are not reported; a moved submodule commit is.
#   - a .git/config rewritten between the filter lookup and the command.
#   - git commands not built with git_cmd().
GIT_SAFE_OPTS = (
    "--no-pager", "--no-optional-locks",
    "-c", "safe.bareRepository=explicit",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "log.showSignature=false",
    # A repo can set protocol.<name>.allow itself, so each transport is refused by name.
    *(opt for name in ("ext", "file", "git", "ssh", "http", "https")
      for opt in ("-c", f"protocol.{name}.allow=never")),
)
_NO_DIFF_PROGRAMS = ("--no-ext-diff", "--no-textconv")
GIT_SAFE_FLAGS = {
    "diff": (*_NO_DIFF_PROGRAMS, "--ignore-submodules=dirty"),
    "log": _NO_DIFF_PROGRAMS,
    "show": _NO_DIFF_PROGRAMS,
    "status": ("--ignore-submodules=dirty",),
}
_EMPTY_ENV = "BAG_GIT_EMPTY"


def _filter_overrides(repo: Path | str) -> list[str]:
    """Options that blank every filter program set in the repo's own config.

    git has no switch for "no filters", so their names are read first (that runs nothing).
    """
    lookup = ["git", *GIT_SAFE_OPTS, "-C", str(repo), "config", "-z", "--name-only"]
    pattern = r"^filter\..*\.(clean|smudge|process|required)$"
    try:
        proc = subprocess.run([*lookup, "--show-scope", "--get-regexp", pattern], capture_output=True, timeout=5)
        scoped = proc.returncode != 129
        if not scoped:  # git older than 2.26 has no --show-scope: blank them all
            proc = subprocess.run([*lookup, "--get-regexp", pattern], capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []  # no git, or git hangs: the caller's own command reports it
    fields = os.fsdecode(proc.stdout or b"").split("\0")[:-1]
    if scoped:
        keys = [key for scope, key in zip(fields[::2], fields[1::2]) if scope in ("local", "worktree")]
    else:
        keys = fields
    out: list[str] = []
    for key in dict.fromkeys(keys):
        value = "false" if key.endswith(".required") else ""
        if "=" not in key:
            out += ["-c", f"{key}={value}"]
        elif not value:
            # `-c` would cut the name at its first "="; --config-env cuts at the last one.
            # Should the variable be missing, git stops with an error instead of running it.
            os.environ[_EMPTY_ENV] = ""
            out.append(f"--config-env={key}={_EMPTY_ENV}")
    return out


def git_cmd(repo: Path | str, *args: str) -> list[str]:
    """argv for a read-only git command that runs no program named by the repo."""
    at = 0
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at] == "-c" else 1
    flags = GIT_SAFE_FLAGS.get(args[at], ()) if at < len(args) else ()
    return ["git", *GIT_SAFE_OPTS, *_filter_overrides(repo), "-C", str(repo),
            *args[: at + 1], *flags, *args[at + 1:]]


def git_root(folder: Path) -> Path | None:
    """Nearest git checkout at or above a folder. An empty `.git` folder, which some sandboxes
    leave behind in /tmp, does not make one."""
    for d in (folder, *folder.parents):
        mark = d / ".git"
        if mark.is_file() or (mark / "HEAD").exists():
            return d
    return None


def safe_ssh_target(target: str) -> bool:
    """A host from config goes on an ssh/rsync command line: it must not read as an option."""
    return bool(target) and not target.startswith("-") and not re.search(r"[\s\x00-\x1f]", target)


def python_cmd() -> list[str]:
    """This interpreter in isolated mode: the current directory is not on the import path."""
    return [sys.executable or "python3", "-I"]


# --- bounded reads -------------------------------------------------------------

def inside(path: Path, root: Path) -> bool:
    try:
        rp = path.resolve()
        rr = root.resolve()
    except (OSError, RuntimeError):
        return False
    return rp == rr or rr in rp.parents


def read_capped(path: Path, *, root: Path | None = None, max_bytes: int = 2_000_000) -> str:
    """Read at most `max_bytes` of a regular file. Raises OSError for devices, pipes,
    and (when `root` is given) paths that lead outside it."""
    if root is not None and not inside(path, root):  # any folder on the way may be the link
        raise OSError(f"{path}: leads out of {root}")
    st = path.stat()
    if not stat.S_ISREG(st.st_mode):
        raise OSError(f"{path}: not a regular file")
    with path.open("rb") as fh:
        data = fh.read(max_bytes)
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", errors="replace")


def file_tokens(path: str | Path) -> int | None:
    """Rough token cost of a whole file, or None when it is gone. Only feeds `bag stats`,
    so it must never fail a command that has already done its work."""
    try:
        return Path(path).stat().st_size // 4
    except OSError:
        return None


# --- private cache -------------------------------------------------------------

def private_dir(path: Path) -> Path:
    """Create a directory only its owner can read (indexes list paths and hosts)."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            path.chmod(0o700)
    except OSError:
        pass
    return path


def write_private(path: Path, text: str) -> None:
    """Atomic 0600 write; the temp name is per-process so parallel runs do not collide."""
    private_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
