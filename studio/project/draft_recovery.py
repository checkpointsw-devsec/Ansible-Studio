"""Local checkpoints for unsaved editor sources, kept outside the checkout."""

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
import sqlite3
from time import monotonic

from studio.execution.failure_details import Redactor
from studio.project.project_data import _check_path
from studio.project.ini_source import candidate, check_inventory_file, permitted_inventory
from studio.project.source_workspace import editable_source_name, mask_no_log, permitted_text, read_source, source_name, source_revision


def _safe_text(name, text, *, unfinished=False):
    if unfinished and candidate(name):
        permitted_inventory(name, text, unfinished=True)
    else:
        permitted_text(name, text)
    if mask_no_log(name, text)[1] or Redactor().source(text) != text:
        raise ValueError("Protected content is excluded from recovery.")


class DraftRecovery:
    def __init__(self, project, database):
        self.project = project
        self.database = database
        self.uploads = {}

    def _connect(self):
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.database, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS checkpoints (
            id TEXT PRIMARY KEY, changed TEXT NOT NULL, revision TEXT NOT NULL,
            paths TEXT NOT NULL, payload TEXT NOT NULL, sequence INTEGER NOT NULL)""")
        return db

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9-]{32,36}", value):
            raise ValueError("Invalid draft checkpoint.")
        return value

    def list(self):
        if not self.database.exists():
            return {"sessions": []}
        with closing(self._connect()) as db:
            rows = db.execute("SELECT id, changed, revision, paths FROM checkpoints WHERE paths != '[]' ORDER BY changed DESC")
            return {"sessions": [{**dict(row), "paths": json.loads(row["paths"])} for row in rows]}

    def piece(self, data):
        """Assemble a large checkpoint in memory before replacing the previous one."""
        tab, sequence = self._id(data["id"]), data["sequence"]
        index, text = data["part"], data["text"]
        if (type(index) is not int or index < 0 or type(sequence) is not int or sequence < 0
                or not isinstance(text, str) or len(text) > 1024 * 1024):
            raise ValueError("Invalid checkpoint fragment.")
        now = monotonic()
        self.uploads = {key: value for key, value in self.uploads.items() if now - value["time"] < 120}
        upload = self.uploads.get(tab)
        if index == 0:
            if upload and sequence < upload["sequence"]:
                raise FileExistsError("A newer checkpoint is being backed up.")
            if tab not in self.uploads and len(self.uploads) >= 4:
                raise ValueError("Other large checkpoints are being saved. Try Back up now again shortly.")
            upload = self.uploads[tab] = {"sequence": sequence, "parts": [], "size": 0, "time": now}
        if not upload or upload["sequence"] != sequence or len(upload["parts"]) != index:
            raise FileExistsError("The checkpoint upload was interrupted. Try Back up now again.")
        upload["size"] += len(text.encode("utf-8"))
        if upload["size"] > 96 * 1024 * 1024:
            del self.uploads[tab]
            raise ValueError("This checkpoint exceeds 96 MB. Save some of the pending files.")
        upload["parts"].append(text)
        upload["time"] = now
        if data.get("last") is True:
            del self.uploads[tab]
            return self.capture({"id": tab, "sequence": sequence, "models": json.loads("".join(upload["parts"]))})
        return {"received": index + 1}

    def capture(self, data):
        """Render the canvas, forms, and raw editors from one browser event."""
        from pathlib import PurePosixPath
        from studio.project.documents import Documents
        from studio.project.project_data import ProjectData

        models = data["models"]
        entries, variants, links, waiting = {}, {}, [], set()

        def add(name, original, text, owner, mode="source", raw=False):
            name = editable_source_name(name)
            item = entries.get(name)
            if item is None or raw or (text != original and item["text"] == item["original"]):
                entries[name] = {"original": original, "text": text, "mode": mode}
            versions = variants.setdefault(name, [])
            if not raw and text != original:
                versions.append({"owner": owner, "text": text})

        for book in models.get("canvases", []):
            name = source_name(book["path"])
            companions = book.get("companions", {})
            family = {name}
            try:
                rendered = Documents(self.project).render(book["source"], book["plays"], name, companions)
                add(name, book["original"], rendered["text"], name, "tasks" if rendered.get("kind") == "tasks" else "playbook")
                for child, value in rendered.get("companions", {}).items():
                    if value != companions.get(child):
                        path = (PurePosixPath(name).parent / child).as_posix()
                        add(path, companions.get(child), value, name)
                        family.add(path)
            except (ValueError, OSError):
                waiting.add(name)
                family.update((PurePosixPath(name).parent / child).as_posix() for child in companions)
            links.append(family)
        for form in models.get("forms", []):
            name = source_name(form["path"])
            try:
                rendered = ProjectData(self.project).render_draft(name, form["data"], form["original"], form.get("revision"))
                add(name, form["original"], rendered["text"], name, rendered["kind"])
            except (ValueError, OSError):
                waiting.add(name)
        for source in models.get("sources", []):
            name = editable_source_name(source["path"])
            add(name, source["original"], source["text"], name, raw=True)
        for group in models.get("groups", []):
            links.append(set(editable_source_name(name) for name in group))
        families = []
        for members in links:
            for current in families[:]:
                if current.intersection(members):
                    members.update(current)
                    families.remove(current)
            families.append(members)
        for family in families:
            if family.intersection(waiting):
                waiting.update(family)
        for name in waiting:
            entries.pop(name, None)
        for name, entry in entries.items():
            seen = {entry["text"]}
            entry["variants"] = []
            for alternate in variants.get(name, []):
                if alternate["text"] not in seen:
                    seen.add(alternate["text"])
                    entry["variants"].append(alternate)
        groups = [sorted(family & entries.keys()) for family in families if len(family & entries.keys()) > 1]
        result = self.store({**data, "entries": entries, "groups": groups, "active": models.get("active"),
                             "retain": sorted(waiting)})
        result["waiting"] = sorted(waiting)
        return result

    def store(self, data):
        tab = self._id(data["id"])
        sequence = data.get("sequence", 0)
        if type(sequence) is not int or sequence < 0:
            raise ValueError("Invalid draft checkpoint sequence.")
        entries, groups = data["entries"], data.get("groups", [])
        if not isinstance(entries, dict) or not isinstance(groups, list):
            raise ValueError("Invalid recovery files.")
        available = {}
        excluded = set()
        for path, entry in entries.items():
            name = editable_source_name(path)
            variants = entry.get("variants", [])
            original, text = entry["original"], entry["text"]
            cleaned = []
            try:
                if candidate(name):
                    target = check_inventory_file(self.project, name)
                    if target.exists() and original is None:
                        read_source(self.project, name)
                else:
                    _check_path(self.project, name)
                _safe_text(name, text, unfinished=True)
                if original is not None:
                    _safe_text(name, original)
                for variant in variants:
                    owner = source_name(variant["owner"])
                    _safe_text(name, variant["text"])
                    cleaned.append({"owner": owner, "text": variant["text"]})
            except (ValueError, OSError):
                excluded.add(name)
                continue
            mode = entry.get("mode", "source")
            available[name] = {"original": original, "text": text, "variants": cleaned,
                               "mode": mode if mode in ("playbook", "tasks", "inventory", "variables") else "source"}
        grouped = set()
        for group in groups:
            if (not isinstance(group, list) or not group or len(group) != len(set(group)) or
                    set(group) - entries.keys() or grouped.intersection(group)):
                raise ValueError("Invalid linked recovery files.")
            grouped.update(group)
            if excluded.intersection(group):
                excluded.update(group)
        for name in excluded:
            available.pop(name, None)
        groups = [group for group in groups if not excluded.intersection(group)]
        changed = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            retain = set(data.get("retain", ()))
            if retain:
                previous = db.execute("SELECT payload FROM checkpoints WHERE id=? AND paths!='[]'", (tab,)).fetchone()
                if previous:
                    prior = json.loads(previous["payload"])
                    prior_groups = {n: set(group) for group in prior["groups"] for n in group}
                    for name in sorted(retain & prior["entries"].keys()):
                        family = prior_groups.get(name, {name})
                        if family.intersection(excluded) or family.intersection(available):
                            continue
                        for member in family:
                            available[member] = {**prior["entries"][member], "lastValid": True}
                        if len(family) > 1:
                            groups.append(sorted(family))
            active = data.get("active") if data.get("active") in available else None
            payload = json.dumps({"entries": available, "groups": groups, "active": active}, sort_keys=True, ensure_ascii=False)
            revision = sha256(payload.encode()).hexdigest()
            db.execute("""INSERT INTO checkpoints VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET changed=CASE WHEN revision=excluded.revision THEN changed ELSE excluded.changed END,
                revision=excluded.revision, paths=excluded.paths, payload=excluded.payload, sequence=excluded.sequence
                WHERE excluded.sequence > sequence""",
                       (tab, changed, revision, json.dumps(sorted(available)), payload, sequence))
            db.execute("DELETE FROM checkpoints WHERE paths='[]' AND changed < datetime('now', '-7 days')")
        return {"paths": sorted(available), "excluded": sorted(excluded), "revision": revision}

    def _row(self, db, tab, revision):
        row = db.execute("SELECT * FROM checkpoints WHERE id=?", (self._id(tab),)).fetchone()
        if not row or row["paths"] == '[]' or row["revision"] != revision:
            raise FileExistsError("This checkpoint changed or was removed. Refresh the recovery list.")
        return row

    def inspect(self, data):
        if not self.database.exists():
            raise FileNotFoundError("This checkpoint is no longer available.")
        with closing(self._connect()) as db:
            row = self._row(db, data["id"], data["revision"])
        snapshot = json.loads(row["payload"])
        linked = {name for group in snapshot["groups"] for name in group}
        for name, entry in snapshot["entries"].items():
            try:
                latest = read_source(self.project, name)["text"]
                _safe_text(name, latest)
            except FileNotFoundError:
                latest = None
            except (OSError, ValueError):
                entry.update(blocked=True)
                continue
            entry.update(latest=latest, diskRevision=source_revision(latest), stale=latest != entry["original"])
            if data.get("editors") and not entry["stale"] and not entry["variants"] and name not in linked:
                try:
                    mode = entry.get("mode")
                    if mode in ("playbook", "tasks"):
                        from studio.project.documents import Documents
                        entry["editor"] = Documents(self.project).recovered(name, latest, entry["text"], mode == "tasks")
                    elif mode in ("inventory", "variables"):
                        from studio.project.project_data import ProjectData
                        entry["editor"] = ProjectData(self.project).recovered(name, latest, entry["text"])
                except (ValueError, OSError):
                    # An unsupported structured edit still opens with its exact text in the source editor.
                    pass
        return {**snapshot, "revision": row["revision"]}

    def forget(self, data):
        if not self.database.exists():
            raise FileNotFoundError("This checkpoint is no longer available.")
        with closing(self._connect()) as db, db:
            deleted = db.execute("""UPDATE checkpoints SET paths='[]', payload='{}', revision='', changed=?
                WHERE id=? AND revision=? AND paths!='[]'""",
                                 (datetime.now(timezone.utc).isoformat(), self._id(data["id"]), data["revision"]))
            if not deleted.rowcount:
                raise FileExistsError("This checkpoint changed or was removed. Refresh the recovery list.")
        return {}
