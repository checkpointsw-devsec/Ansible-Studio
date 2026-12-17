"""Preview and integrate a fetched Git revision without disturbing open edits."""
from bisect import bisect_left
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
import os
import secrets
from tempfile import TemporaryDirectory

from studio.integrations.git_project import GitProject, display_diff, protected_content, relative, safe_message


def names(repo, *args):
    return [s for s in repo.git(*args).stdout.decode("utf-8").split("\0") if s]


def changed(repo, start, end):
    rows = names(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-status", "-z", start, end)
    return dict(zip(rows[1::2], rows[::2]))


def commits(repo, start, end):
    raw = repo.git("log", "-z", "--max-count=101", "--format=%H%x00%s%x00%an%x00%aI", start + ".." + end).stdout
    fields = raw.decode("utf-8", "replace").split("\0")
    items = []
    for i in range(0, len(fields) - 3, 4):
        sha, title, author, date = fields[i:i + 4]
        items.append(dict(sha=sha, subject=safe_message(title) or "(No subject)", author=safe_message(author), date=date))
    return items[:100], len(items) > 100


def stages(records):
    result = {}
    for entry in records:
        meta, name = entry.split("\t", 1)
        mode, oid, stage = meta.split()
        result.setdefault(name, {})[stage] = (mode, oid)
    return result


@contextmanager
def isolated_merge(repo, ours, theirs):
    with TemporaryDirectory(prefix="studio-incoming-") as directory:
        path = Path(directory) / "checkout"
        repo.git("-c", "submodule.recurse=false", "worktree", "add", "--detach", str(path), ours)
        try:
            copy = GitProject(path)
            run = copy.git("-c", "user.name=Studio preview", "-c", "user.email=preview@localhost",
                           "-c", "rerere.enabled=false", "-c", "submodule.recurse=false",
                           "merge", "--no-edit", "--no-ff", "--no-commit", "--no-autostash", theirs, check=False)
            if run.returncode not in (0, 1) or copy.git("rev-parse", "--verify", "MERGE_HEAD", check=False).returncode:
                raise ValueError(safe_message(run.stderr.decode("utf-8", "replace")) or "Git could not prepare the merge.")
            yield copy, run
        finally:
            # This path belongs to this temporary directory and was created by worktree add.
            repo.git("worktree", "remove", "--force", str(path))


def merge_preview(repo, ours, theirs):
    run = repo.git("merge-tree", "--write-tree", "--messages", "-z", ours, theirs, check=False)
    if run.returncode not in (0, 1):
        if run.returncode != 129 and b"unknown option" not in run.stderr:
            raise ValueError(safe_message(run.stderr.decode("utf-8", "replace")) or "Git could not preview this merge.")
        # Older Git versions support ordinary detached worktrees.
        with isolated_merge(repo, ours, theirs) as (copy, native):
            conflicts = stages(names(copy, "ls-files", "-u", "-z"))
            messages = [safe_message(s) for s in native.stdout.decode("utf-8", "replace").splitlines() if s.startswith("CONFLICT")]
            # Retain Git's own merged text (including markers) from this disposable index.
            tree = ""
            if not copy.git("add", "-u", "--", ".", check=False).returncode:
                tree = copy.text("write-tree", check=False)
            return tree, conflicts, messages, bool(native.returncode and not conflicts)
    records = run.stdout.decode("utf-8").split("\0")
    tree = records.pop(0)
    boundary = records.index("") if "" in records else len(records)
    conflicts = stages(records[:boundary])
    info, messages, structural = records[boundary + 1:], [], False
    while info and info[0]:
        count = int(info[0])
        paths, kind, message = info[1:count+1], info[count+1], info[count+2]
        info = info[count+3:]
        if kind.startswith("CONFLICT"):
            messages.append(safe_message(message.strip()))
            if not any(path in conflicts for path in paths):
                structural = True
    return tree, conflicts, messages, structural or bool(run.returncode and not conflicts)


def affected_path_checker(paths, insensitive):
    normalize = str.casefold if insensitive else str
    affected = {normalize(path) for path in paths}
    ordered = sorted(affected)

    def touches(path):
        path = normalize(path)
        component = path
        while component:
            if component in affected:
                return True
            component = component.rpartition("/")[0]
        start = bisect_left(ordered, path + "/")
        return start < len(ordered) and ordered[start].startswith(path + "/")

    return touches


def blob_view(repo, path, item):
    if not item:
        return dict(state="absent", text="")
    mode, oid = item
    if mode not in ("100644", "100755"):
        return dict(state="linked file or submodule", text="")
    if int(repo.text("cat-file", "-s", oid)) > 2 * 1024 * 1024:
        return dict(state="source exceeds 2 MB", text="")
    raw = repo.git("cat-file", "blob", oid).stdout
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return dict(state="binary", text="")
    if "\0" in text or protected_content(path, text):
        return dict(state="binary or protected", text="")
    return dict(state="text", text=text)


class Checkout(GitProject):
    def __init__(self, project):
        output = project.git("rev-parse", "--show-toplevel", "--show-prefix", "--absolute-git-dir").stdout
        root, self.prefix, git_dir = output.decode("utf-8").splitlines()
        super().__init__(root)
        self.git_dir = Path(git_dir)


class IncomingGit:
    def __init__(self, project):
        self.project = GitProject(project)
        self.plans = OrderedDict()

    def pins(self, repo, requested):
        branch = repo.text("symbolic-ref", "--short", "-q", "HEAD", check=False)
        if not branch:
            raise ValueError("Select a local branch to integrate incoming commits.")
        ref = requested or repo.text("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", check=False)
        if not ref:
            raise ValueError("Choose a fetched branch or configure a tracking branch.")
        return dict(branch=branch, head=repo.commit_id("HEAD"), reference=ref, source=repo.commit_id(ref))

    def preview(self, repo, data):
        requested = data.get("reference", "").strip()
        pins = self.pins(repo, requested)
        ours, theirs = pins["head"], pins["source"]
        base = repo.text("merge-base", ours, theirs, check=False)
        if not base:
            raise ValueError("These histories have no common ancestor.")
        inward, more_in = commits(repo, ours, theirs) if base != theirs else ([], False)
        outward, more_out = commits(repo, theirs, ours) if base != ours else ([], False)
        relation = ("current" if ours == theirs else "ahead" if base == theirs else
                    "fast-forward" if base == ours else "diverged")
        incoming = changed(repo, base, theirs) if base != theirs else {}
        local = changed(repo, base, ours) if base != ours else {}
        tree, conflicts, messages, structural = ("", {}, [], False)
        if relation == "diverged":
            tree, conflicts, messages, structural = merge_preview(repo, ours, theirs)
        paths = sorted(incoming.keys() | local.keys() | conflicts.keys())
        files = [dict(path=p, local=local.get(p, ""), incoming=incoming.get(p, ""), conflict=p in conflicts) for p in paths]
        affected = set(changed(repo, ours, tree)) | conflicts.keys() if tree else set(incoming) | conflicts.keys()
        plan = dict(**pins, base=base, tree=tree, requested=requested, conflicts=conflicts, files=files,
                    relation=relation, structural=structural, affected=affected)
        identity = secrets.token_urlsafe(20)
        self.plans[identity] = plan
        if len(self.plans) > 8:
            self.plans.popitem(last=False)
        return dict(**pins, id=identity, base=base, prefix=repo.prefix, relation=relation, files=files, conflicts=sorted(conflicts),
                    messages=messages, incoming=inward, local=outward, moreIncoming=more_in, moreLocal=more_out,
                    blockers=self.blockers(repo, plan, data.get("drafts", [])))

    def blockers(self, repo, plan, drafts):
        issues = []
        if plan["structural"]:
            issues.append("Git reported a structural conflict requiring a separate merge. You can defer this update.")
        pending = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer", "BISECT_START")
        if any((repo.git_dir / name).exists() for name in pending):
            issues.append("Finish or abort the current Git operation first.")
        insensitive = os.name == "nt" or repo.text("config", "--bool", "core.ignorecase", check=False) == "true"
        touches = affected_path_checker(plan["affected"], insensitive)
        if not isinstance(drafts, list):
            raise ValueError("Provide the list of open drafts.")
        for path in drafts:
            name = repo.prefix + relative(path)
            if touches(name):
                issues.append("Save or reconcile the affected draft · " + path)
        for record in names(repo, "status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all",
                            "--ignored=matching", "--ignore-submodules=none"):
            name = record[3:].rstrip("/")
            if record[:2] in ("??", "!!"):
                if not touches(name):
                    continue
                ignored = record.startswith("!!")
                candidates = [name]
                if record.endswith("/"):
                    options = ["--ignored"] if ignored else []
                    candidates = names(repo, "ls-files", "--others", "--exclude-standard", *options, "-z", "--", name)
                kind = "ignored" if ignored else "untracked"
                issues.extend("Move or save the overlapping " + kind + " file · " + p for p in candidates if touches(p))
            else:
                issues.append("Commit or set aside the tracked change · " + name)
        return issues

    def compare(self, repo, plan, path):
        entry = next((f for f in plan["files"] if f["path"] == path), None)
        if entry is None:
            raise ValueError("Select a file from the incoming preview.")

        def diff(end):
            raw = repo.text("diff", "--no-ext-diff", "--no-textconv", "--no-renames", plan["base"], end, "--", path)
            return display_diff(path, raw)

        result = dict(path=path, local=diff(plan["head"]) if entry["local"] else "",
                      incoming=diff(plan["source"]) if entry["incoming"] else "")
        if path in plan["conflicts"]:
            parts = plan["conflicts"][path]
            result["versions"] = {key: blob_view(repo, path, parts.get(stage))
                                  for key, stage in (("base","1"), ("ours","2"), ("theirs","3"))}
            result["editable"] = (len({item[0] for item in parts.values()}) == 1 and
                                  all(v["state"] in ("absent", "text") for v in result["versions"].values()))
            if plan["tree"]:
                obj = repo.text("ls-tree", "-z", plan["tree"], "--", path).partition("\t")[0].split()
                if len(obj) == 3:
                    result["versions"]["merged"] = blob_view(repo, path, (obj[0], obj[2]))
        return result

    def check(self, repo, plan, drafts):
        try:
            current = self.pins(repo, plan["requested"])
        except ValueError:
            current = {}
        if current != {k: plan[k] for k in ("branch", "head", "reference", "source")}:
            raise FileExistsError("The branch or incoming revision changed. Preview incoming commits again.")
        issues = self.blockers(repo, plan, drafts)
        if issues:
            raise FileExistsError("\n".join(issues))

    def resolved_commit(self, repo, plan, resolutions, message):
        if not isinstance(resolutions, dict) or resolutions.keys() != plan["conflicts"].keys():
            raise ValueError("Choose a resolution for every conflicting file.")
        with isolated_merge(repo, plan["head"], plan["source"]) as (copy, _):
            current = stages(names(copy, "ls-files", "-u", "-z"))
            if current != plan["conflicts"]:
                raise FileExistsError("Git produced different conflicts. Preview again.")
            for path, parts in current.items():
                choice = resolutions[path]
                side = choice.get("choice")
                if side in ("ours", "theirs"):
                    stage = "2" if side == "ours" else "3"
                    if stage in parts:
                        mode, oid = parts[stage]
                        copy.git("update-index", "--add", "--cacheinfo", mode, oid, path)
                        if mode != "160000":
                            copy.git("checkout-index", "-f", "--", path)
                    else:
                        copy.git("rm", "-f", "--", path)
                elif side == "custom":
                    modes = {v[0] for v in parts.values()}
                    if len(modes) != 1 or not modes <= {"100644", "100755"}:
                        raise ValueError("Choose a side for linked files or changes in file mode.")
                    versions = {stage: blob_view(repo, path, value) for stage, value in parts.items()}
                    if any(v["state"] != "text" for v in versions.values()):
                        raise ValueError("Choose a side for protected, binary or oversized files.")
                    text = choice.get("text")
                    if not isinstance(text, str) or "\0" in text or len(text.encode()) > 2 * 1024 * 1024:
                        raise ValueError("Enter a text resolution of up to 2 MB.")
                    if protected_content(path, text):
                        raise ValueError("A custom resolution contains protected content.")
                    original = (versions.get("2") or versions.get("3") or versions["1"])["text"]
                    if "\r\n" in original and "\n" not in original.replace("\r\n", ""):
                        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
                    oid = copy.git("hash-object", "-w", "--stdin", data=text.encode()).stdout.decode().strip()
                    copy.git("update-index", "--add", "--cacheinfo", next(iter(modes)), oid, path)
                    copy.git("checkout-index", "-f", "--", path)
                else:
                    raise ValueError("Choose the local, incoming, or edited version.")
            expected = copy.text("write-tree")
            copy.git("commit", "-m", message, editing=True)
            result = copy.commit_id("HEAD")
            if copy.text("rev-parse", "HEAD^{tree}") != expected:
                raise FileExistsError("A commit hook changed the resolved tree. Review the hook before integrating.")
            return result

    def handle(self, data):
        root = Checkout(self.project)
        op = data.get("operation", "preview")
        if op == "preview":
            return self.preview(root, data)
        identity = data.get("id")
        plan = self.plans.get(identity)
        if plan is None:
            raise ValueError("This incoming preview expired. Preview the branch again.")
        if op == "defer":
            del self.plans[identity]
            return {}
        if op == "compare":
            return self.compare(root, plan, relative(data.get("path")))
        if op != "apply" or plan["relation"] not in ("fast-forward", "diverged"):
            raise ValueError("There are no incoming commits to apply.")
        drafts = data.get("drafts", [])
        target = plan["source"]
        if plan["relation"] == "diverged":
            self.check(root, plan, drafts)
            message = data.get("message", "").strip() or ("Merge " + plan["reference"] + " into " + plan["branch"])
            target = self.resolved_commit(root, plan, data.get("resolutions", {}), message)
        changes = changed(root, plan["head"], target)
        self.check(root, dict(plan, affected=set(changes)), drafts)
        root.git("-c", "submodule.recurse=false", "merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore",
                 "--no-edit", target, editing=True)
        del self.plans[identity]
        if root.commit_id("HEAD") != target:
            raise FileExistsError("The checkout changed during integration. Refresh the Git view to inspect its current tip.")
        inside = {p[len(root.prefix):]: status for p, status in changes.items() if p.startswith(root.prefix)}
        return dict(head=target, changed=list(inside), removed=[p for p, status in inside.items() if status == "D"])
