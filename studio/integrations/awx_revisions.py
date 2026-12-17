"""Compare a review with AWX launch settings and retain the controller's actual revision."""

from collections import OrderedDict
from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3
from threading import RLock

from studio.integrations.remote_api import identifier, repository, repository_web, service_base


def commit(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})", value) else ""


def observe_revision(record, response, *, launch=False):
    reported, status = response.get("scm_revision"), response.get("status")
    value = commit(reported)
    if value:
        queued = status in ("new", "pending", "waiting") or (launch and not status)
        key = "queuedRevision" if queued else "actual"
    elif isinstance(reported, str) and re.fullmatch(r"[a-fA-F0-9]{7,39}", reported):
        key, value = "abbreviated", reported.lower()
    else:
        return False
    finished = key == "actual" and status in ("successful", "failed", "error", "canceled")
    if record.get("finalRevision") or (record.get(key) == value and not finished):
        return False
    record[key] = value
    if finished:
        record["finalRevision"] = True
    return True


def review_context(raw):
    if not isinstance(raw, dict) or raw.get("provider") not in ("github", "gitlab") or not commit(raw.get("revision")):
        raise ValueError("Choose a reviewed GitHub or GitLab commit.")
    origin = raw.get("repository") or ""
    aliases = raw.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > 4:
        raise ValueError("The reviewed repository aliases are invalid.")
    if any(not isinstance(key, str) or len(key) > 1024 or (key and not re.fullmatch(
            r"[\w.\[\]:-]+/(?:[\w.-]+/)*[\w.-]+", key)) for key in [origin, *aliases]):
        raise ValueError("The reviewed repository identity is invalid.")
    return dict(provider=raw["provider"], project=repository(raw.get("project")), number=identifier(raw.get("number")),
                repository=origin, aliases=sorted(set(aliases) - {"", origin}), revision=commit(raw["revision"]),
                web=repository_web(raw.get("web"), origin),
                providerBase=service_base(raw["providerBase"]) if raw.get("providerBase") else "")


def comparison(info, raw, controller_base=""):
    review = review_context(raw)
    project = info["project"]
    expected, synced = review["revision"], commit(project.get("scm_revision"))
    source, controller = review["repository"], project.get("repository") or ""
    identities = [source, *review["aliases"]]
    same = bool(source and controller and any((name.casefold() == controller.casefold() if review["provider"] == "github"
                                              else name == controller) for name in identities))
    relation = "same" if same else "different" if source and controller else "unknown"
    state = "unknown"
    if relation == "different":
        reason = "The AWX repository URL differs from the known URLs for the review source."
    elif not same:
        reason = "The source repository could not be confirmed on both services."
    elif project.get("scm_type") != "git":
        reason = "AWX did not identify this project as a Git checkout."
    elif not synced:
        reason = "AWX has not supplied a full synced commit."
    elif info.get("templateBranch") and info["templateBranch"] != project.get("scm_branch"):
        reason = "The template overrides the project branch. Its next job revision is unconfirmed."
    elif project.get("scm_update_on_launch") is None:
        reason = "AWX did not expose its project update settings. The next revision is unconfirmed."
    elif project.get("scm_update_on_launch"):
        reason = "AWX checks for a project update on launch. The next job can use a newer revision."
    elif project.get("status") in ("pending", "running", "waiting", "failed", "error", "canceled"):
        reason = "The AWX project update is incomplete or failed."
    else:
        state = "matches" if synced == expected else "differs"
        reason = ("The current AWX project revision matches the review." if state == "matches" else
                  "The current AWX project revision differs from the review.")
    pin = bool(same and project.get("scm_type") == "git" and project.get("allow_override") and "scm_branch" in info["prompts"])
    plan = dict(review=review, controller=controller_base, template=info["id"], project=project.get("id"),
                playbook=info.get("playbook"), inventory=info.get("inventory"), environment=info.get("environment"),
                controllerRepository=controller,
                repositoryState=relation, synced=synced, state=state, reason=reason, canPin=pin,
                canSync=bool(project.get("id") and project.get("scm_type") and project.get("canSync")),
                syncPermission=project.get("syncPermission", "unknown"),
                branch=info.get("branch") or "", projectStatus=project.get("status") or "",
                updatesOnLaunch=bool(project.get("scm_update_on_launch")))
    plan["fingerprint"] = sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return plan


def reviewed_inputs(info, data, inputs, controller_base):
    plan = comparison(info, data["review"], controller_base)
    if data.get("fingerprint") != plan["fingerprint"]:
        raise ValueError("AWX project or template settings changed. Refresh the revision comparison before launching.")
    policy = data.get("revisionPolicy")
    if "scm_branch" in inputs:
        raise ValueError("Choose the source revision in the review launch controls.")
    if policy == "pin" and plan["canPin"]:
        inputs["scm_branch"] = plan["review"]["revision"]
    elif policy == "configured":
        if plan["state"] != "matches" and data.get("acknowledged") is not True:
            raise ValueError("Acknowledge the unconfirmed or differing controller revision before launch.")
    else:
        raise ValueError("Choose an available AWX revision option.")
    return dict(review=plan["review"], template=info["id"], project=plan["project"], playbook=plan["playbook"], synced=plan["synced"],
                repositoryState=plan["repositoryState"], stateAtLaunch=plan["state"], policy=policy,
                controllerRepository=plan["controllerRepository"], actual="", ignoredPin=False)


class AWXRunRecords:
    """Small per-project launch ledger. It contains revision metadata only."""
    def __init__(self, path):
        self.path, self.memory, self.lock = path, OrderedDict(), RLock()

    def save(self, controller, identifier, record):
        key = (controller, str(identifier))
        with self.lock:
            try:
                self.path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
                with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
                    db.execute("CREATE TABLE IF NOT EXISTS launches (controller TEXT, job TEXT, record TEXT, UNIQUE(controller, job))")
                    db.execute("BEGIN IMMEDIATE")
                    row = db.execute("SELECT record FROM launches WHERE controller=? AND job=?", key).fetchone()
                    if row:
                        try:
                            stored = json.loads(row[0])
                        except ValueError:
                            stored = None
                        if (isinstance(stored, dict) and stored.get("finalRevision") and stored.get("review") == record.get("review")
                                and stored.get("template") == record.get("template") and stored.get("project") == record.get("project")):
                            record.update(actual=stored.get("actual", ""), finalRevision=True)
                    db.execute("INSERT OR REPLACE INTO launches VALUES (?, ?, ?)", (*key, json.dumps(record)))
                    db.execute("DELETE FROM launches WHERE rowid NOT IN (SELECT rowid FROM launches ORDER BY rowid DESC LIMIT 250)")
            except (OSError, sqlite3.Error):
                self.memory[key] = dict(record)
                self.memory.move_to_end(key)
                while len(self.memory) > 250:
                    self.memory.popitem(last=False)
                return "Revision history is available in this Studio session. Local storage could not be updated."
            self.memory.pop(key, None)
        return ""

    def get(self, controller, identifier):
        key = (controller, str(identifier))
        with self.lock:
            if key in self.memory:
                return dict(self.memory[key])
            try:
                if not self.path.is_file():
                    return None
                with closing(sqlite3.connect(self.path, timeout=3)) as db:
                    row = db.execute("SELECT record FROM launches WHERE controller=? AND job=?", key).fetchone()
                return json.loads(row[0]) if row else None
            except (OSError, sqlite3.Error, ValueError):
                return None

    def observe(self, controller, job):
        with self.lock:
            record = self.get(controller, job["id"])
            if (not isinstance(record, dict) or not isinstance(record.get("review"), dict)
                    or any(job.get(field) and str(job[field]) != str(record.get(key))
                           for field, key in (("job_template", "template"), ("project", "project")) if record.get(key))):
                return None
            if observe_revision(record, job) or (controller, str(job["id"])) in self.memory:
                self.save(controller, job["id"], record)
            return record
