"""Plans: checking a plan the lead agent wrote, and working out what must wait for what.

Pure functions: no git, no files. A plan that passes `normalize` is in one fixed form, so
its hash is the same on every computer.
"""
from __future__ import annotations

import re
import unicodedata

ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")
MAX_TEXT = 8000
MAX_ITEMS = 200
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WILDCARDS = set("*?[]")
MAX_FILES = 1000  # across all tasks: the overlap check compares every pair of entries
# Windows device names: a file called CON.txt or a task id "nul" misbehaves on Windows.
RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def is_reserved(name: str) -> bool:
    """True for Windows device names (case ignored), before any dot: 'nul', 'CON.txt', 'lpt1.x'."""
    return name.split(".")[0].casefold() in RESERVED


class PlanError(ValueError):
    pass


def _is_id(v) -> bool:
    return isinstance(v, str) and ID_RE.fullmatch(v) is not None and not is_reserved(v)


def _id_problem(v) -> str:
    if _is_id(v):
        return ""
    if isinstance(v, str) and ID_RE.fullmatch(v) and is_reserved(v):
        return f"id {v} is a reserved Windows name: choose another"
    return f"id {v!r} must start with a letter and use only letters, digits, '_' or '-' (max 32)"


def _text_ok(v) -> bool:
    return isinstance(v, str) and len(v) <= MAX_TEXT


def path_problem(p) -> str | None:
    """Why a file or folder entry is not allowed, or None. Folders end with '/'."""
    if not isinstance(p, str) or not p:
        return "is empty"
    if len(p) > MAX_TEXT:
        return "is too long"
    if any(ord(c) < 32 or ord(c) == 127 for c in p):
        return "contains a control character"
    if "\\" in p:
        return "uses a backslash: write folders with / (like src/auth/)"
    if ":" in p:
        return "contains ':', which Windows reads as a drive or stream: rename it"
    if any(c in _WILDCARDS for c in p):
        return "contains a wildcard (* ? [ ]): name the exact file or folder"
    if p.startswith("/") or _DRIVE_RE.match(p):
        return "must be relative to the project folder (no leading / and no drive letter)"
    body = p[:-1] if p.endswith("/") else p
    parts = body.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            return "has an empty, '.' or '..' part: name the file or folder directly"
        if part.casefold() in (".git", "git~1"):  # git~1 is the Windows short name of .git
            return "must not touch the .git folder"
        if part.endswith(" ") or part.endswith("."):
            return "has a part ending in a space or dot, which Windows silently changes"
        if is_reserved(part):
            return f"uses the reserved Windows name {part.split('.')[0]}"
    return None


def normalize(raw, team_names) -> dict:
    """Return the plan in its one clean form, or raise PlanError listing every problem.
    team_names None skips the check that owners are team members (used when reading
    plans that were already accepted)."""
    errs: list[str] = []
    if not isinstance(raw, dict):
        raise PlanError("The plan must be an object with goal, requirements and tasks.")
    team = None if team_names is None else set(team_names)

    goal = raw.get("goal")
    if not isinstance(goal, str) or not goal.strip() or not _text_ok(goal):
        errs.append("goal: write one or two sentences saying what the project should achieve")

    reqs_raw = raw.get("requirements")
    reqs, req_ids = [], set()
    if not isinstance(reqs_raw, list) or not 1 <= len(reqs_raw) <= MAX_ITEMS:
        errs.append(f"requirements: give a list of 1 to {MAX_ITEMS} requirements")
        reqs_raw = []
    for i, r in enumerate(reqs_raw, 1):
        where = f"requirement {i}"
        if not isinstance(r, dict):
            errs.append(f"{where}: must be an object with id and text")
            continue
        rid, text = r.get("id"), r.get("text")
        if not _is_id(rid):
            errs.append(f"{where}: {_id_problem(rid)}")
        elif rid.casefold() in {x.casefold() for x in req_ids}:
            errs.append(f"{where}: id {rid} is used by another requirement")
        else:
            req_ids.add(rid)
        if not isinstance(text, str) or not text.strip() or not _text_ok(text):
            errs.append(f"{where}: text is missing or too long (max {MAX_TEXT} characters)")
        reqs.append({"id": rid, "text": text})

    tasks_raw = raw.get("tasks")
    if not isinstance(tasks_raw, list) or not 1 <= len(tasks_raw) <= MAX_ITEMS:
        errs.append(f"tasks: give a list of 1 to {MAX_ITEMS} tasks")
        tasks_raw = []
    total_files = sum(len(t["files"]) for t in tasks_raw
                      if isinstance(t, dict) and isinstance(t.get("files"), list))
    if total_files > MAX_FILES:
        errs.append(f"the plan lists {total_files} files in all; at most {MAX_FILES} are allowed. "
                    "Use folders instead of single files where you can")
    tasks, task_ids = [], set()
    for i, t in enumerate(tasks_raw, 1):
        t_out = _task(i, t, req_ids, team, errs, task_ids)
        if t_out is not None:
            tasks.append(t_out)

    for t in tasks:
        for dep in t["after"]:
            if dep not in task_ids:
                errs.append(f"task {t['id']}: 'after' names {dep}, which is not a task in this plan")
        for r in t["covers"]:
            if r not in req_ids:
                errs.append(f"task {t['id']}: 'covers' names {r}, which is not a requirement")
    covered = {r for t in tasks for r in t["covers"]}
    for rid in sorted(req_ids):
        if rid not in covered:
            errs.append(f"requirement {rid} is not covered by any task: add a task for it")

    known = {t["id"] for t in tasks}
    edges = {t["id"]: [d for d in t["after"] if d in known] for t in tasks}
    for comp in _cycles([t["id"] for t in tasks], edges):
        errs.append("tasks wait for each other in a loop: " + ", ".join(comp)
                    + ". Remove one of the 'after' entries")

    unclear = _string_list(raw.get("unclear"), "unclear", errs)
    risks = _string_list(raw.get("risks"), "risks", errs)
    not_achievable = _string_list(raw.get("not_achievable"), "not_achievable", errs)

    if errs:
        raise PlanError("The plan has " + str(len(errs)) + " problem(s):\n" + "\n".join("- " + e for e in errs))
    return {"goal": goal, "requirements": reqs, "tasks": tasks,
            "unclear": unclear, "risks": risks, "not_achievable": not_achievable}


def _string_list(value, name: str, errs: list) -> list:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        errs.append(f"{name}: must be a list of at most {MAX_ITEMS} sentences")
        return []
    for v in value:
        if not _text_ok(v):
            errs.append(f"{name}: each item must be text of at most {MAX_TEXT} characters")
            return []
    return list(value)


def _task(i: int, t, req_ids: set, team, errs: list, task_ids: set):
    where = f"task {i}"
    if not isinstance(t, dict):
        errs.append(f"{where}: must be an object")
        return None
    tid = t.get("id")
    label = tid if _is_id(tid) else where
    if not _is_id(tid):
        errs.append(f"{where}: {_id_problem(tid)}")
    elif tid.casefold() in {x.casefold() for x in task_ids}:
        errs.append(f"{where}: id {tid} is used by another task")
    else:
        task_ids.add(tid)

    def text(key, required):
        v = t.get(key, "" if not required else None)
        if required and (not isinstance(v, str) or not v.strip()):
            errs.append(f"task {label}: '{key}' is missing (say it in a sentence)")
            return ""
        if not isinstance(v, str) or not _text_ok(v):
            errs.append(f"task {label}: '{key}' must be text of at most {MAX_TEXT} characters")
            return ""
        return v

    title = text("title", True)
    details = text("details", False)
    done = text("done", True)
    test = text("test", False)

    owner = t.get("owner")
    if owner is not None:
        if not isinstance(owner, str) or (team is not None and owner not in team):
            errs.append(f"task {label}: owner {owner!r} is not a team member")
            owner = None

    files = t.get("files")
    if not isinstance(files, list) or not files or len(files) > MAX_ITEMS:
        errs.append(f"task {label}: 'files' must list the files or folders it may change (folders end with /)")
        files = []
    for f in files:
        problem = path_problem(f)
        if problem:
            errs.append(f"task {label}: file {f!r} {problem}")

    after = _id_list(t.get("after", []), f"task {label}: 'after'", errs)
    covers = t.get("covers")
    if not isinstance(covers, list) or not covers:
        errs.append(f"task {label}: 'covers' must name at least one requirement id")
        covers = []
    else:
        covers = _id_list(covers, f"task {label}: 'covers'", errs)
    # Kept even when a field is wrong, so the reference and loop checks still report their problems.
    return {"id": tid, "title": title, "details": details, "owner": owner, "files": list(files),
            "after": after, "covers": covers, "done": done, "test": test}


def _id_list(value, where: str, errs: list) -> list:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        errs.append(f"{where} must be a list of ids")
        return []
    out = []
    for v in value:
        if not _is_id(v):
            errs.append(f"{where}: {v!r} is not a valid id")
            return []
        out.append(v)
    return out


def _cycles(nodes: list, edges: dict) -> list[list]:
    """Groups of nodes that depend on each other in a loop (Tarjan's algorithm)."""
    index, low, stack, on = {}, {}, [], set()
    out: list[list] = []
    counter = [0]

    def strong(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        for w in edges.get(v, ()):
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1 or v in edges.get(v, ()):
                out.append([n for n in nodes if n in comp])

    for v in nodes:
        if v not in index:
            strong(v)
    return out


def overlaps(a: str, b: str) -> bool:
    """Do two file or folder entries touch the same files? Case is ignored (Windows and macOS
    disks ignore it too)."""
    # NFC first: macOS stores some names decomposed, so the same name can look different.
    a = unicodedata.normalize("NFC", a).casefold()
    b = unicodedata.normalize("NFC", b).casefold()
    pa = a[:-1] if a.endswith("/") else a
    pb = b[:-1] if b.endswith("/") else b
    if pa == pb:
        return True
    return (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def _order(tasks: list) -> list[str]:
    """A topological order of the tasks: explicit 'after' first, listing order breaks ties."""
    remaining = [t["id"] for t in tasks]
    after = {t["id"]: t["after"] for t in tasks}
    placed: list[str] = []
    done: set[str] = set()
    while remaining:
        for tid in remaining:
            if all(a in done for a in after[tid]):
                placed.append(tid)
                done.add(tid)
                remaining.remove(tid)
                break
        else:  # a loop: normalize() rejects these, so this only guards misuse
            raise PlanError("the plan has a loop of 'after' entries")
    return placed


def waits(plan: dict) -> dict:
    """task id -> ids it waits for: explicit 'after' plus automatic waits. A task that touches
    the same files as an earlier one waits for it, so the result never has a loop."""
    tasks = plan["tasks"]
    by_id = {t["id"]: t for t in tasks}
    out = {t["id"]: list(t["after"]) for t in tasks}
    order = _order(tasks)
    for j, later in enumerate(order):
        for earlier in order[:j]:
            if earlier in out[later]:
                continue
            if any(overlaps(x, y) for x in by_id[earlier]["files"] for y in by_id[later]["files"]):
                out[later].append(earlier)
    return {t["id"]: out[t["id"]] for t in tasks}


def links(plan: dict) -> dict:
    """Requirement -> tasks, and task -> files, test and waits, for the stored graph."""
    req = {r["id"]: [] for r in plan["requirements"]}
    for t in plan["tasks"]:
        for r in t["covers"]:
            req.setdefault(r, []).append(t["id"])
    w = waits(plan)
    return {"requirements": req,
            "tasks": {t["id"]: {"files": t["files"], "test": t["test"], "after": w[t["id"]]}
                      for t in plan["tasks"]}}


_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def clean(text) -> str:
    """Text that is safe to show in a terminal: ANSI escapes, control and bidi characters are
    removed, so untrusted text can't fake what an owner sees. Newlines are kept."""
    s = _ANSI_RE.sub("", str(text))
    return "".join(c for c in s if c == "\n" or c.isprintable())
