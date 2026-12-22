"""Attribute GPU memory without inspecting worker environments."""

from pathlib import Path


def owner(pid, roots, proc=Path("/proc")):
    """Use launcher ancestry; unknown memory stays charged to the device."""
    seen = set()
    while pid > 1 and pid not in seen:
        if pid in roots:
            return roots[pid]
        seen.add(pid)
        try:
            # The comm field can contain spaces, newlines and closing parentheses.
            state, parent, *_ = (proc / str(pid) / "stat").read_bytes().rsplit(b") ", 1)[1].split()
            if state in (b"Z", b"X"):
                return None
            pid = int(parent)
        except (OSError, ValueError, IndexError):
            return None
    return None


def account(card, pid, mib, roots, proc=Path("/proc")):
    """Only call after verifying membership of the isolated benchmark cgroup."""
    job = owner(int(pid), roots, proc)
    try:
        used = int(mib)
    except ValueError:
        used = None
    if job is None or used is None or used < 0:
        card.setdefault("unattributed_pids", []).append(int(pid))
        return
    observed = card["observed"]
    observed[job] = observed.get(job, 0) + used
