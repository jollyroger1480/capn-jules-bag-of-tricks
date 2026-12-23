"""Runs one job on the picked box, then deletes its scratch dir. Sent as `python3 -c`, stdlib only.

The box lock comes first and goes last. A job with files to copy says READY once it has the lock, the caller
copies and answers GO; and the lock is let go only after every process the job started has ended, those
in a session of their own too.
stdin is the line to the caller: when it closes (caller gone, interrupted, network lost) the job is killed.
"""
import ctypes
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

FAILED = 125
FLOOR_DIRS = (
    tuple(filter(None, os.environ["FLEET_PICK_FLOOR_DIRS"].split(os.pathsep)))
    if "FLEET_PICK_FLOOR_DIRS" in os.environ
    else ("~/bench-floor", "/srv/bench-floor")
)
READY, GO = "fleet-pick runner: ready", b"go\n"
STOPS = (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)
PR_SET_CHILD_SUBREAPER = 36


class CallerGone(Exception):
    pass


def main(job):
    root = os.path.join(os.path.expanduser("~/fleet-pick-jobs"), job["id"])
    held = hold_box(job.get('floor_dirs'))
    if held is False:
        print("fleet-pick runner: a timing session started on this box; the job did not run", file=sys.stderr, flush=True)
        return FAILED

    def stop(*_):
        signal_all(descendants(), signal.SIGTERM)
        time.sleep(3)
        signal_all(descendants(), signal.SIGKILL)

    try:
        if job["sub"]:
            wait_for_copy()
        for sig in STOPS:
            signal.signal(sig, lambda *_: threading.Thread(target=stop, daemon=True).start())
    except CallerGone:
        end(lambda: copiers(job["id"]))
        if os.path.isdir(root):
            remove(root)
        return FAILED
    # A process whose parent ends becomes our child, so descendants() finds it whatever its session.
    ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    cwd = os.path.join(root, job["sub"])
    os.makedirs(cwd, exist_ok=True)
    proc = subprocess.Popen(["nice", "-n", "10", *job["cmd"]], cwd=cwd, stdin=subprocess.DEVNULL,
                            start_new_session=True)

    def watch():
        while os.read(0, 4096):
            pass
        stop()
    threading.Thread(target=watch, daemon=True).start()
    rc = reap_until(proc.pid)
    end(descendants)

    remove(root)
    return rc if rc >= 0 else 128 - rc


def reap_until(pid):
    """The exit code of our child ``pid``. Every orphan that ends before it is reaped, as init would do:
    a job that waits for a process of its own to disappear must not find a zombie."""
    while True:
        ended, status = os.waitpid(-1, 0)
        if ended == pid:
            return os.waitstatus_to_exitcode(status)


def wait_for_copy():
    def gone(*_):
        raise CallerGone
    for sig in STOPS:
        signal.signal(sig, gone)
    print(READY, flush=True)
    if os.read(0, len(GO)) != GO:
        raise CallerGone


def processes():
    """pid -> (parent pid, argv) of every process that still runs."""
    found = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/stat", "rb") as stat, open(f"/proc/{pid}/cmdline", "rb") as cmdline:
                state, parent = stat.read().rpartition(b")")[2].split()[:2]
                if state != b"Z":
                    found[int(pid)] = (int(parent), os.fsdecode(cmdline.read()).split("\0"))
        except OSError:
            pass  # it ended meanwhile
    return found


def descendants():
    table = processes()
    found, new = set(), {os.getpid()}
    while new:
        new = {pid for pid, (parent, _) in table.items() if parent in new} - found
        found |= new
    return found


def copiers(job_id):
    """The rsync processes that write this job's scratch dir."""
    return {pid for pid, (_, argv) in processes().items()
            if os.path.basename(argv[0]) == "rsync" and any(job_id in word for word in argv)}


def signal_all(pids, sig):
    for pid in pids:
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def end(find):
    """Kill what ``find`` returns until there is nothing left. What cannot die yet keeps the lock."""
    while left := find():
        signal_all(left, signal.SIGKILL)
        time.sleep(0.05)


def remove(root):
    """Delete the scratch dir. What stays is reported; it never changes the job's exit code."""
    try:
        os.chmod(root, 0o700)
        for folder, dirs, _ in os.walk(root):  # top down: a dir is opened up before it is listed
            for path in (os.path.join(folder, name) for name in dirs):
                if not os.path.islink(path):
                    os.chmod(path, 0o700)
        shutil.rmtree(root)
    except OSError as exc:
        print(f"fleet-pick runner: could not remove {root}: {exc}", file=sys.stderr, flush=True)
    try:
        os.rmdir(os.path.dirname(root))
    except OSError:
        pass  # another job's dir is there


def hold_box(dirs=None):
    """Share the box lock of the perf floor's timing for as long as this process lives.

    Referees and the canary take it exclusively (benchmark floor box_lock_path names the same file),
    so none starts beside a job; jobs may overlap. False: a timing session has it. None: no floor here.
    """
    active_dirs = FLOOR_DIRS if dirs is None or 'FLEET_PICK_FLOOR_DIRS' in os.environ else tuple(dirs)
    for folder in map(os.path.expanduser, active_dirs):
        if os.path.isdir(folder):
            handle = open(os.path.join(folder, ".floor-referee.lock"), "a")
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                return False
            return handle
    return None


if __name__ == "__main__":
    os._exit(main(json.loads(sys.argv[1])))
