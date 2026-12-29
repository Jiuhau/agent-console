"""The「开始使用」page: whether it shows, and which of its steps are done.

Its steps come from the install source list: every entry with a `setup` is a step, and one whose setup has a
`signIn` is followed by a second step that the installed plugin answers for. The page appears on a computer that
has none of them, stays until the steps are done or it is closed, and never comes back.
"""
from pathlib import Path

from panel_config import _json, expand
from panel_startup import leads_somewhere, run_entries

PAGE = "guide"


def traced(entry):
    """Its program is on this computer although its plugin is not: one of the files the entry names is there.
    With a `key` the file is a note, and the folder it names under that key has to exist. A `run` is a program that
    starts with Windows under that name, wherever it is."""
    for trace in entry["traces"]:
        if "run" in trace:
            if leads_somewhere(run_entries().get(trace["run"], "")):
                return True
            continue
        file = Path(expand(trace["file"]))
        if "key" not in trace:
            if file.is_file():
                return True
            continue
        noted = _json(file).get(trace["key"])
        if isinstance(noted, str) and Path(noted).is_absolute() and Path(noted).is_dir():
            return True
    return False


def installed(registry, ident):
    return any(p.id == ident and p.state != "invalid" for p in list(registry.listed))


def evaluate(settings, registry, entries, signed_in, traced=traced):
    """{visible, steps}. `entries` are the listed managers; `signed_in(id)` is asked once that one is installed and
    says True, False or None for not known yet. What is decided here is kept in `settings`."""
    hidden = {"visible": False, "steps": []}
    entries = sorted((e for e in entries if e["setup"]), key=lambda e: (e["setup"]["order"], e["id"]))
    record = settings.guide()
    if record.get("state") not in ("open", "closed"):
        present = not entries or any(installed(registry, e["id"]) or traced(e) for e in entries)
        record = settings.set_guide(state="closed" if present else "open")
    if record["state"] == "closed":
        return hidden
    skipped = record.get("skipped")  # true: every optional step, as it was written when there was only one
    steps = []
    for entry in entries:
        setup, ident = entry["setup"], entry["id"]
        optional = setup.get("optional", False)
        here = installed(registry, ident)
        skip = optional and (skipped is True or isinstance(skipped, list) and ident in skipped)
        steps.append({"kind": "install", "id": ident, "text": setup["text"], "optional": optional,
                      "state": "done" if here else "skipped" if skip else "partial" if traced(entry) else "todo"})
        if setup.get("signIn"):
            answer = signed_in(ident) if here else None
            steps.append({"kind": "signIn", "id": ident, **setup["signIn"], "after": len(steps),
                          "state": "waiting" if not here else {True: "done", False: "todo"}.get(answer, "unknown")})
    if all(step["state"] in ("done", "skipped") for step in steps):
        settings.set_guide(state="closed")
        return hidden
    return {"visible": True, "steps": steps}


def skip(settings, entries, ident):
    """The user leaves out an optional step."""
    if not any(e["id"] == ident and e["setup"] and e["setup"].get("optional") for e in entries):
        raise ValueError("此步骤不可跳过")
    before = settings.guide().get("skipped")
    return settings.set_guide(skipped=before if before is True else sorted({*(before if isinstance(before, list) else []), ident}))
