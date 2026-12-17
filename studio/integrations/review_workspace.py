"""Read-only source snapshots pinned to the head shown in a GitHub or GitLab review."""
from base64 import b64decode
from binascii import Error as Base64Error
from collections import OrderedDict, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha1, sha256
import re
import secrets
from threading import Lock
from time import monotonic
from urllib.parse import quote, urlsplit

from studio.integrations.git_project import protected_content, relative
from studio.integrations.remote_api import Remote, ServiceError, identifier, repository, review_repository, service_base
from studio.project.source_workspace import index_sources, permitted_text, protect_source, source_name


_MAX_FILES = 24000
_MAX_SCAN_FILES = 650
_MAX_SCAN_SECONDS = 45
MAX_SOURCE_BYTES = 2 * 1024 * 1024
_MAX_BYTES = 24 * 1024 * 1024
_MAX_SNAPSHOTS = 4
_SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
_HIDDEN = {".github", ".gitlab", ".gitlab-ci.yml", ".gitignore", ".gitattributes", ".ansible-lint", ".yamllint", ".editorconfig"}


def object_id(value):
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError("The provider must identify this revision with a full Git object ID.")
    return value


def file_allowed(path):
    try:
        relative(path)
    except ValueError:
        return False
    parts = [p.lower() for p in path.split("/")]
    return (len(path) <= 4096 and not any(
        p.startswith(".") and p not in _HIDDEN or "vault" in p or
        p in {"credentials", "credentials.yml", "credentials.yaml", "kubeconfig", "id_rsa", "id_ed25519",
              "node_modules", "__pycache__", "site-packages", "venv"} for p in parts)
        and not parts[-1].endswith((".key", ".p12", ".pfx", ".pem", ".kdbx", ".tfstate")))


def indexed(path):
    try:
        return bool(source_name(path))
    except ValueError:
        return False


class ProviderTree:
    def __init__(self, service, connection, project):
        if service not in ("github", "gitlab"):
            raise ValueError("Choose GitHub or GitLab.")
        self.service = service
        self.client = Remote(connection, service)
        self.project = repository(project)
        self.repo_hint = {}
        self.base_ref = ""
        if service == "github" and len(self.project.split("/")) != 2:
            raise ValueError("Enter a GitHub owner/repository.")
        self.root = ("repos/" + self.project if service == "github" else
                     "api/v4/projects/" + quote(self.project, safe=""))

    def review(self, number):
        number = identifier(number)
        if self.service == "github":
            pr = self.client.request(self.root + "/pulls/" + number)
            self.base_ref = (pr.get("base") or {}).get("sha") or ""
            head = pr["head"]
            source = head.get("repo") or {}
            project = repository(source.get("full_name") or self.project)
            web = ("https://github.com" if urlsplit(self.client.base).hostname == "api.github.com"
                   else self.client.base.removesuffix("/api/v3"))
            browser_url = source.get("html_url") or source.get("clone_url") or (web + "/" + project if source.get("full_name") else "")
            self.repo_hint = review_repository(source.get("clone_url"), browser_url, source.get("ssh_url"))
            if len(project.split("/")) != 2:
                raise ValueError("The request has no accessible GitHub source repository.")
            return object_id(head["sha"]), "repos/" + project
        mr = self.client.request(self.root + "/merge_requests/" + number)
        refs = mr.get("diff_refs") or {}
        self.base_ref = refs.get("base_sha") if refs.get("head_sha") == (mr.get("sha") or refs.get("head_sha")) else ""
        sha = mr.get("sha") or refs.get("head_sha")
        source = mr.get("source_project_id")
        self.repo_hint = None if source else {}
        return object_id(sha), ("api/v4/projects/" + identifier(source) if source else self.root)

    def comparison_base(self, base_ref, revision, head_root):
        if not base_ref:
            raise ValueError("The provider did not identify a comparison base for this reviewed revision.")
        ref = object_id(base_ref)
        if self.service == "gitlab":
            return ref, []
        addresses = list(dict.fromkeys((self.root, head_root)))
        for i, root in enumerate(addresses):
            endpoint = root + "/compare/" + ref + "..." + object_id(revision)
            try:
                comparison = self.client.request(endpoint, query={"per_page": 1})
                break
            except ServiceError as exc:
                if i + 1 == len(addresses) or exc.status not in (404, 422):
                    raise
            except ValueError as exc:
                if "exceeds 5 MB" not in str(exc):
                    raise
                comparison = self.client.request(endpoint, query={"per_page": 1, "page": 2})
                break
        if not isinstance(comparison, dict):
            raise ValueError("The provider returned an invalid commit comparison.")
        if object_id((comparison.get("base_commit") or {}).get("sha")) != ref:
            raise ValueError("The provider returned a different comparison base.")
        ancestor = object_id((comparison.get("merge_base_commit") or {}).get("sha"))
        renames = [(f.get("previous_filename"), f.get("filename")) for f in (comparison.get("files") or [])
                   if isinstance(f, dict) and f.get("status") == "renamed" and
                   isinstance(f.get("previous_filename"), str) and isinstance(f.get("filename"), str)]
        return ancestor, renames

    def gitlab_renames(self, number, base, head):
        """Use only a version identified by both immutable endpoints. Tree comparison still works without it."""
        endpoint = self.root + "/merge_requests/" + identifier(number) + "/versions"
        try:
            versions = self.client.request(endpoint, query={"per_page": 100})
            def matches(version):
                return isinstance(version, dict) and (version.get("base_commit_sha"), version.get("head_commit_sha")) == (base, head)
            chosen = next((version for version in versions if matches(version)), None)
            if chosen:
                version = self.client.request(endpoint + "/" + identifier(chosen["id"]))
                if matches(version):
                    return [(d["old_path"], d["new_path"]) for d in version.get("diffs", [])
                            if isinstance(d, dict) and d.get("renamed_file") and isinstance(d.get("old_path"), str)
                            and isinstance(d.get("new_path"), str)]
        except (ValueError, KeyError, TypeError):
            pass
        return []

    def launch_review(self, number, revision, root, hint):
        if hint is None:
            try:
                source = self.client.request(root)
                browser_url = source.get("web_url") or source.get("http_url_to_repo")
                hint = review_repository(source.get("http_url_to_repo"), browser_url, source.get("ssh_url_to_repo"))
            except ServiceError as exc:
                if exc.status not in (403, 404):
                    raise
                hint = {}
        return dict(provider=self.service, project=self.project, number=identifier(number), revision=revision,
                    repository=hint.get("repository", ""), web=hint.get("web", ""),
                    aliases=hint.get("aliases", []), providerBase=self.client.base)

    def tree(self, root, revision):
        if self.service == "gitlab":
            seen, rows, page = set(), [], 1
            while len(rows) < _MAX_FILES:
                batch = self.client.request(root + "/repository/tree", query=dict(
                    ref=revision, recursive="true", per_page=100, page=page))
                if not isinstance(batch, list):
                    raise ValueError("GitLab returned an invalid repository tree.")
                unique = [r for r in batch if r.get("path") not in seen]
                seen.update(r.get("path") for r in unique)
                rows.extend(unique)
                if len(batch) < 100:
                    return rows, False
                if not unique:
                    return rows, True
                page += 1
            return rows[:_MAX_FILES], True

        commit = self.client.request(root + "/git/commits/" + revision)
        if object_id(commit.get("sha")) != revision:
            raise ValueError("GitHub returned a different commit from the reviewed head.")
        tree = object_id(commit["tree"]["sha"])
        endpoint = root + "/git/trees/"
        try:
            recursive = self.client.request(endpoint + tree, query={"recursive": "1"})
        except ValueError as exc:
            if "exceeds 5 MB" not in str(exc):
                raise
            recursive = {"truncated": True}
        if recursive.get("sha") and object_id(recursive["sha"]) != tree:
            raise ValueError("GitHub returned a different reviewed tree.")
        if not recursive.get("truncated"):
            rows = recursive["tree"]
            return rows[:_MAX_FILES], len(rows) > _MAX_FILES
        # The recursive endpoint truncates large trees. Walk immutable subtrees by ID.
        rows, queue, incomplete = [], deque([("", tree)]), False
        while queue and len(rows) < _MAX_FILES:
            folder, oid = queue.popleft()
            batch = self.client.request(endpoint + oid)
            if batch.get("sha") and object_id(batch["sha"]) != oid:
                raise ValueError("GitHub returned a different subtree.")
            incomplete |= bool(batch.get("truncated"))
            for entry in batch["tree"]:
                piece = entry["path"]
                if "/" in piece or piece in ("", ".", ".."):
                    continue
                path = folder + piece
                rows.append(dict(entry, path=path))
                if entry["type"] == "tree" and file_allowed(path):
                    queue.append((path + "/", object_id(entry["sha"])))
                if len(rows) >= _MAX_FILES:
                    return rows, True
        return rows, incomplete or bool(queue)

    def blob(self, root, oid):
        endpoint = "/git/blobs/" if self.service == "github" else "/repository/blobs/"
        data = self.client.request(root + endpoint + oid)
        if data.get("sha") and data["sha"] != oid:
            raise ValueError("The source blob differs from the reviewed tree.")
        if data.get("encoding") != "base64" or not isinstance(data.get("content"), str):
            raise ValueError("The provider did not return a readable Git blob.")
        encoded = data["content"]
        if len(encoded) > (MAX_SOURCE_BYTES * 4 // 3) + 60000:
            raise ValueError("Source exceeds 2 MB.")
        try:
            raw = b64decode("".join(encoded.split()), validate=True)
        except (ValueError, Base64Error):
            raise ValueError("Invalid source encoding from the provider.") from None
        if len(raw) > MAX_SOURCE_BYTES:
            raise ValueError("Source exceeds 2 MB.")
        digest = sha1 if len(oid) == 40 else sha256
        if digest(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() != oid:
            raise ValueError("The source content does not match the reviewed Git blob.")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Binary or non-UTF-8 source.") from None


def readable(path, text):
    protect_source(text)
    if protected_content(path, text):
        raise ValueError("Protected file. Contents withheld.")
    if indexed(path):
        permitted_text(path, text)
    return text


class ReviewSnapshot:
    def __init__(self, provider, connection, number, revision, root, focus_path=None):
        self.id = secrets.token_urlsafe(24)
        self.service, self.project, self.base = provider.service, provider.project, provider.client.base
        self.number, self.revision, self.root = identifier(number), revision, root
        self.repo_hint = provider.repo_hint
        self.base_ref = provider.base_ref
        self.baseline = self.comparison = self.impact_head = None
        self.impact_graph = None
        self.impact_lock = Lock()
        self.modes = {}
        self.filtered = 0
        # Keep only a connection fingerprint. Each later provider read uses the browser's current credentials.
        self.fingerprint = sha256(connection.get("token", "").encode()).digest()
        self.entries, self.texts, self.unavailable = {}, {}, {}
        self.retryable = set()
        self.lock = Lock()
        self.bytes = 0
        rows, self.partial_tree = provider.tree(root, revision)
        excluded = []
        for row in rows:
            path = row.get("path")
            if row.get("type") == "tree" or not isinstance(path, str):
                continue
            if not file_allowed(path):
                self.filtered += 1
                continue
            if row.get("type") != "blob" or str(row.get("mode")) not in ("100644", "100755"):
                excluded.append(dict(path=path, reason="Linked file or submodule."))
                continue
            oid = object_id(row.get("sha") or row.get("id"))
            if path in self.entries and self.entries[path][0] != oid:
                raise ValueError("The provider returned conflicting paths for one revision.")
            size = row.get("size")
            self.entries[path] = (oid, size if isinstance(size, int) and size >= 0 else None)
            self.modes[path] = str(row.get("mode"))
        groups = defaultdict(list)
        # Prioritize the selected patch and shallow entry points when a provider limits the scan.
        paths = sorted(self.entries, key=lambda p: (p != focus_path, p.count("/"), p))
        for path in paths:
            oid, size = self.entries[path]
            if indexed(path):
                if size is not None and size > MAX_SOURCE_BYTES:
                    self.unavailable[path] = "Source exceeds 2 MB."
                else:
                    groups[oid].append(path)

        def fetch(oid):
            try:
                return provider.blob(root, oid), "", False
            except ValueError as exc:
                paused = isinstance(exc, ServiceError) and exc.status in (401, 403, 429)
                return None, str(exc), paused

        # Batch reads so large workspaces cannot accumulate unbounded completed downloads.
        ids = list(groups)
        scanned, limited = 0, False
        deadline = monotonic() + _MAX_SCAN_SECONDS
        pause_reason = ""
        with ThreadPoolExecutor(max_workers=4) as pool:
            for start in range(0, len(ids), 4):
                if (pause_reason or start >= _MAX_SCAN_FILES or self.bytes >= _MAX_BYTES or
                        scanned >= _MAX_SCAN_FILES or monotonic() >= deadline):
                    limited = True
                    break
                batch = ids[start:min(start + 4, _MAX_SCAN_FILES)]
                for oid, (text, error, paused) in zip(batch, pool.map(fetch, batch)):
                    if paused:
                        pause_reason = "Provider paused static reads. " + error
                    size = len(text.encode()) if text is not None else 0
                    for path in groups[oid]:
                        if error:
                            self.unavailable[path] = error
                            self.retryable.add(path)
                        elif scanned >= _MAX_SCAN_FILES or self.bytes + size > _MAX_BYTES:
                            limited = True
                        else:
                            try:
                                self.texts[path] = readable(path, text)
                                scanned += 1
                                # Each path is parsed separately, including identical copies of one blob.
                                self.bytes += size
                            except ValueError:
                                self.unavailable[path] = "Protected or unsupported source."
        restricted = {item["path"] for item in excluded} | (self.unavailable.keys() - self.retryable)
        omitted = [p for p in self.entries if indexed(p) and p not in self.texts]
        excluded.extend(dict(path=p, reason=self.unavailable.get(p, pause_reason or "Outside the static scan limit.")) for p in omitted)
        # Reads opened later may extend the source cache. The analyzed file set stays pinned to this scan.
        self.analyzed = dict(self.texts)
        self.index = index_sources(self.analyzed, excluded, known_names=self.entries.keys() | restricted,
                                   unreadable=restricted, tree_complete=not self.partial_tree)
        self.unscanned = {row["path"] for row in self.index["excluded"]}
        self.incomplete = self.partial_tree or limited or bool(omitted)

    def change_impact(self, connection, refresh=False):
        from studio.integrations.review_impact import compare
        provider = self.provider(connection)
        with self.impact_lock:
            if self.comparison is None or refresh:
                revision, renames = provider.comparison_base(self.base_ref, self.revision, self.root)
                if self.baseline is not None and revision != self.baseline.revision:
                    raise ValueError("The provider returned a different merge base for these pinned commits.")
                head = self
                if refresh and self.incomplete:
                    head = ReviewSnapshot(provider, connection, self.number, self.revision, self.root)
                baseline = head if revision == self.revision else ReviewSnapshot(provider, connection, self.number, revision, provider.root)
                if self.service == "gitlab":
                    deleted = {baseline.entries[p][0] for p in baseline.entries.keys() - head.entries.keys()}
                    added = {head.entries[p][0] for p in head.entries.keys() - baseline.entries.keys()}
                    if deleted - added and added - deleted:
                        renames = provider.gitlab_renames(self.number, revision, self.revision)
                result = compare(baseline, head, renames)
                self.baseline, self.impact_head, self.comparison = baseline, head, result
            return self.comparison

    def describe(self):
        return dict(id=self.id, service=self.service, project=self.project, number=self.number, revision=self.revision,
                    files=sorted(self.entries), index=self.index, partialTree=self.partial_tree, partialScan=self.incomplete)

    def check_connection(self, connection):
        token = connection.get("token")
        if (not isinstance(token, str) or service_base(connection.get("base", "")) != self.base or
                not secrets.compare_digest(sha256(token.encode()).digest(), self.fingerprint)):
            raise ValueError("Reconnect to the service account that opened this review.")

    def provider(self, connection):
        self.check_connection(connection)
        return ProviderTree(self.service, connection, self.project)

    def source(self, path, connection):
        self.check_connection(connection)
        path = relative(path)
        if path not in self.entries:
            raise ValueError("This file is absent from the reviewed tree.")
        with self.lock:
            if path in self.unavailable and path not in self.retryable:
                raise ValueError(self.unavailable[path])
            text = self.texts.get(path)
        if text is None:
            oid, size = self.entries[path]
            if size is not None and size > MAX_SOURCE_BYTES:
                raise ValueError("Source exceeds 2 MB.")
            provider = ProviderTree(self.service, connection, self.project)
            text = readable(path, provider.blob(self.root, oid))
            with self.lock:
                if path not in self.texts and self.bytes + len(text.encode()) <= _MAX_BYTES:
                    self.texts[path] = text
                    self.retryable.discard(path)
                    self.unavailable.pop(path, None)
                    self.bytes += len(text.encode())
        return dict(path=path, text=text, revision=self.revision)


class ReviewWorkspaces:
    def __init__(self):
        self.snapshots = OrderedDict()
        self.lock = Lock()

    def handle(self, data):
        op, connection = data.get("operation"), data.get("connection") or {}
        if op in ("open", "awx-intent") and not (op == "awx-intent" and data.get("id")):
            provider = ProviderTree(data.get("service"), connection, data.get("project"))
            expected = object_id(data.get("revision"))
            head, root = provider.review(data.get("number"))
            if head != expected:
                raise FileExistsError("The request head moved to " + head + ". Refresh the review before opening it.")
            if op == "awx-intent":
                return provider.launch_review(data["number"], head, root, provider.repo_hint)
            snapshot = ReviewSnapshot(provider, connection, data["number"], head, root, data.get("focusPath"))
            with self.lock:
                self.snapshots[snapshot.id] = snapshot
                if len(self.snapshots) > _MAX_SNAPSHOTS:
                    self.snapshots.popitem(last=False)
            return snapshot.describe()
        with self.lock:
            snapshot = self.snapshots.get(data.get("id"))
            if not snapshot:
                raise ValueError("This review workspace expired. Reopen the reviewed revision.")
            self.snapshots.move_to_end(snapshot.id)
        if op == "awx-intent":
            provider = snapshot.provider(connection)
            return provider.launch_review(snapshot.number, snapshot.revision, snapshot.root, snapshot.repo_hint)
        if op in ("impact", "impact-refresh"):
            return snapshot.change_impact(connection, refresh=op == "impact-refresh")
        if op == "impact-focus":
            from studio.integrations.review_impact import trace
            snapshot.change_impact(connection)
            path = relative(data.get("path"))
            with snapshot.impact_lock:
                comparison, baseline, head = snapshot.comparison, snapshot.baseline, snapshot.impact_head
            changes = [r for r in comparison["changes"] if path in (r["before"], r["after"])]
            if not changes:
                raise ValueError("Choose a changed file in this review.")
            return {"impact": trace(baseline, head, changes)}
        if op == "impact-source":
            snapshot.check_connection(connection)
            with snapshot.impact_lock:
                if data.get("side") not in ("base", "head") or snapshot.baseline is None:
                    raise ValueError("Open the change impact comparison first.")
                target = snapshot.impact_head if data["side"] == "head" else snapshot.baseline
            result = target.source(data.get("path"), connection)
            from studio.execution.failure_details import Redactor
            from studio.project.source_workspace import mask_no_log
            result["text"] = Redactor().source(mask_no_log(result["path"], result["text"])[0])
            return result
        if op == "source":
            return snapshot.source(data.get("path"), connection)
        if op == "status":
            current, _ = snapshot.provider(connection).review(snapshot.number)
            return dict(revision=snapshot.revision, current=current, changed=current != snapshot.revision)
        raise ValueError("Unknown review workspace operation.")
