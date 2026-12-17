"""Git operations scoped to the open project and explicitly selected paths."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
from urllib.parse import urlsplit

from studio.project.source_workspace import permitted_text, source_name


def relative(name):
    if (
        not isinstance(name, str)
        or not name
        or "\\" in name
        or ":" in name
        or name.startswith("/")
        or any(p.lower() in ("", ".", "..", ".git") for p in name.split("/"))
        or any(ord(c) < 32 for c in name)
    ):
        raise ValueError("Choose a file inside the selected project.")
    return name


def safe_message(text):
    return re.sub(r"(https?://)[^\s/@]+@", r"\1[protected]@", text)[:1500]


def protected_content(name, text):
    return any(
        "vault" in p.lower() or p.lower() in (".env", ".netrc", "credentials", "id_rsa")
        for p in PurePosixPath(name).parts
    ) or re.search(
        r"\$ANSIBLE_VAULT|!vault|-----BEGIN [^\n]*PRIVATE KEY|://[^\s/@]+:[^\s/@]+@|"
        r"(?im:^[ +-]*[\w.-]*(?:password|passwd|secret|token|private_key|api_key)\s*[:=]\s*[^#{\s])",
        text,
    )


def display_diff(name, text):
    if protected_content(name, text):
        return "Protected file. Contents withheld."
    if "\x00" in text:
        return "Binary file."
    return text[:160000] + ("\n… Diff truncated." if len(text) > 160000 else "")


def remote_url(url):
    if not isinstance(url, str) or not url or re.search(r"[\s\x00-\x1f]", url):
        raise ValueError("Enter an HTTPS or SSH repository URL.")
    if re.fullmatch(r"git@[A-Za-z0-9._-]+:[A-Za-z0-9._/-]+", url):
        return url
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ("https", "ssh")
        or not parsed.hostname
        or parsed.password
        or (parsed.scheme == "https" and parsed.username)
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Use HTTPS or SSH and your Git credential helper.")
    return url


class GitProject:
    def __init__(self, project):
        self.project = Path(project).resolve()

    def git(self, *args, check=True, data=None, editing=False):
        exe = shutil.which("git")
        if not exe:
            raise ValueError("Install Git and restart Studio.")
        guard = [] if editing else ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull]
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")
        }
        env.update(
            GIT_TERMINAL_PROMPT="0",
            GCM_INTERACTIVE="Never",
            GIT_ALLOW_PROTOCOL="file:https:ssh",
            GIT_OPTIONAL_LOCKS="0",
            LC_ALL="C",
        )
        try:
            result = subprocess.run(
                [exe, "--literal-pathspecs", "-c", "color.ui=false", *guard, *args],
                cwd=self.project,
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=90,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            raise ValueError("Git timed out. Check remote access and the credential helper.") from None
        if check and result.returncode:
            raise ValueError(
                safe_message(result.stderr.decode("utf-8", "replace").strip()) or "Git operation failed."
            )
        return result

    def text(self, *args, **kwargs):
        return self.git(*args, **kwargs).stdout.decode("utf-8", "replace").rstrip("\r\n")

    def commit_id(self, ref):
        if not isinstance(ref, str) or ref.startswith("-") or not re.fullmatch(r"[A-Za-z0-9_./@+-]+", ref):
            raise ValueError("Choose a branch, tag or commit.")
        return self.text("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")

    def state(self):
        if not shutil.which("git"):
            return {"repository": False, "available": False}
        check = self.git("rev-parse", "--show-prefix", check=False)
        if check.returncode:
            return {"repository": False}
        prefix = check.stdout.decode().rstrip("\r\n")
        header, entries = {}, []
        raw = self.text(
            "status", "--porcelain=v2", "--branch", "-z", "--no-renames", "--untracked-files=all", "--", "."
        )
        for item in raw.split("\0"):
            if item.startswith("# "):
                key, _, value = item[2:].partition(" ")
                header[key] = value
                continue
            if item.startswith("? "):
                name, xy = item[2:], "??"
            elif item.startswith(("1 ", "u ")):
                fields = item.split(" ", 8 if item.startswith("1 ") else 10)
                name, xy = fields[-1], fields[1].replace(".", " ")
            else:
                continue
            if name.startswith(prefix):
                entries.append({"path": name[len(prefix) :], "index": xy[0], "work": xy[1]})
        ahead, behind = [abs(int(v)) for v in header.get("branch.ab", "+0 -0").split()]
        head = header.get("branch.oid", "")
        branch = header.get("branch.head", "")
        return dict(
            repository=True,
            head="" if head == "(initial)" else head,
            branch="" if branch == "(detached)" else branch,
            upstream=header.get("branch.upstream", ""),
            ahead=ahead,
            behind=behind,
            remotes=self.text("remote").splitlines(),
            files=entries,
        )

    def identity(self):
        from studio.integrations.remote_api import repository_key

        state = self.state()
        if state["repository"]:
            remote = (
                state["upstream"].split("/", 1)[0]
                if state["upstream"]
                else "origin" if "origin" in state["remotes"] else next(iter(state["remotes"]), "")
            )
            state["remoteKey"] = (
                repository_key(self.text("remote", "get-url", remote, check=False)) if remote else ""
            )
            state["upstreamHead"] = (
                self.text("rev-parse", "--verify", "@{upstream}", check=False) if state["upstream"] else ""
            )
        return state

    def changes(self, data):
        state = self.state()
        if not state["repository"]:
            raise ValueError("Open a Git checkout.")
        mode = data.get("mode", "working")
        args = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--relative"]
        if mode == "branch":
            args.append(self.commit_id(data["base"]) + "..." + self.commit_id("HEAD"))
        elif mode == "staged":
            args.append("--cached")
        elif mode == "working" and state["head"]:
            args.append(state["head"])
        elif mode != "working":
            raise ValueError("Select a diff mode.")
        names = [n for n in self.text(*args, "--name-only", "-z", "--", ".").split("\0") if n]
        untracked = {f["path"] for f in state["files"] if f["index"] == "?"}
        if mode == "working":
            if state["head"]:
                names = sorted(set(names) | untracked)
            else:
                names = sorted(f["path"] for f in state["files"] if f["work"] != "D")
        path = data.get("path")
        diff = ""
        if path and relative(path) in names:
            if mode == "working" and (not state["head"] or path in untracked):
                target = self.project / path
                if target.resolve() != target or not stat.S_ISREG(target.lstat().st_mode):
                    diff = "Linked or non-regular file."
                else:
                    with target.open("rb") as file:
                        sample = file.read(160001)
                    diff = "".join(
                        "+" + line for line in sample.decode("utf-8", "replace").splitlines(keepends=True)
                    )
                    if len(sample) > 160000:
                        diff += "\n… Diff truncated."
            else:
                diff = self.text(*args, "--", path)
        return dict(files=names, diff=display_diff(path or "", diff))

    def revision_source(self, ref, name, *, repository_path=False):
        name = source_name(name)
        sha = self.commit_id(ref)
        prefix = self.text("rev-parse", "--show-prefix")
        if repository_path:
            if not name.startswith(prefix):
                raise ValueError("Open the repository root to inspect this source.")
            name = name[len(prefix) :]
        obj = sha + ":" + prefix + name
        if int(self.text("cat-file", "-s", obj)) > 2 * 1024 * 1024:
            raise ValueError("Source exceeds 2 MB.")
        text = self.git("cat-file", "blob", obj).stdout.decode("utf-8")
        permitted_text(name, text)
        return dict(path=name, revision=sha, text=text)

    def staged(self):
        # Without a pathspec Git reports names across the whole repository.
        raw = self.text("diff", "--cached", "--no-renames", "--name-only", "-z")
        names = [n for n in raw.split("\0") if n]
        prefix = self.text("rev-parse", "--show-prefix")
        if any(not n.startswith(prefix) for n in names):
            raise ValueError(
                "The index includes staged files outside this project. Open the repository root to review them."
            )
        tree = self.text("write-tree")
        head = self.text("rev-parse", "--verify", "HEAD", check=False)
        return {
            "paths": [n[len(prefix) :] for n in names],
            "revision": hashlib.sha256((head + tree).encode()).hexdigest(),
        }

    def action(self, data):
        op = data["operation"]
        if op == "clone":
            url = remote_url(data["url"])
            raw = data.get("destination", "").strip()
            if not raw:
                raise ValueError("Enter a new destination folder.")
            target = (self.project / Path(raw).expanduser()).resolve()
            if target.exists() or not target.parent.is_dir():
                raise ValueError("Choose a new folder inside an existing parent directory.")
            self.git("clone", "--", url, str(target))
            return {"destination": str(target)}
        state = self.state()
        if not state["repository"]:
            raise ValueError("Open a Git checkout.")
        if op != "fetch" and data.get("head") != state["head"]:
            raise FileExistsError("The checkout changed. Refresh Git.")
        if op == "stage":
            names = [relative(s) for s in data.get("paths", [])]
            if not names or set(names) - {f["path"] for f in state["files"]}:
                raise ValueError("Select current changed files.")
            self.git("add", "--", *names, editing=True)
        elif op == "commit":
            stamp = self.staged()
            if not stamp["paths"] or data.get("revision") != stamp["revision"]:
                raise FileExistsError("Review the current staged files before committing.")
            msg = data.get("message", "").strip()
            if not msg:
                raise ValueError("Enter a commit message.")
            self.git("commit", "-m", msg, editing=True)
        elif op in ("switch", "branch"):
            name = data.get("branch", "")
            if (
                not name
                or name.startswith("-")
                or self.git("check-ref-format", "--branch", name, check=False).returncode
            ):
                raise ValueError("Enter a valid branch name.")
            self.git("switch", *(["-c"] if op == "branch" else []), name, editing=True)
        elif op in ("push", "fetch"):
            remote = data.get("remote")
            if remote not in state["remotes"] or remote.startswith("-"):
                raise ValueError("Select a configured remote.")
            if op == "fetch":
                self.git("fetch", "--", remote)
            else:
                if not state["branch"]:
                    raise ValueError("Choose a local branch to push.")
                self.git(
                    "push", "--set-upstream", "--", remote, "HEAD:refs/heads/" + state["branch"], editing=True
                )
        else:
            raise ValueError("Unknown Git action.")
        return {"operation": op}
