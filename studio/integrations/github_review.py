"""GitHub pull requests, line reviews and checks for the reviewed head commit."""

from urllib.parse import quote

from studio.integrations.git_project import display_diff
from studio.integrations.remote_api import Remote, ServiceError, identifier, repository, required_text


def requirements(client, root, branch):
    ref = quote(branch, safe="")
    required = set()
    known = False
    for url, kind in (
        (root + "/branches/" + ref + "/protection/required_status_checks", "protection"),
        (root + "/rules/branches/" + ref, "rules"),
    ):
        try:
            response = client.request(url)
        except ServiceError as exc:
            if exc.status in (403, 404):
                continue
            raise
        known = True
        if kind == "protection":
            checks = response.get("checks") or [{"context": name} for name in response.get("contexts", [])]
        else:
            checks = [
                s
                for r in response
                if r.get("type") == "required_status_checks"
                for s in (r.get("parameters") or {}).get("required_status_checks", [])
            ]
        for check in checks:
            if check.get("context"):
                required.add((check["context"], check.get("app_id") or check.get("integration_id")))
    return required, known


def legacy_discussions(comments):
    threads = {}
    for c in comments:
        key = c.get("in_reply_to_id") or c["id"]
        group = threads.setdefault(key, {"id": key, "notes": []})
        group["notes"].append(
            dict(
                id=c["id"],
                body=c.get("body"),
                author=(c.get("user") or {}).get("login"),
                position={"new_path": c.get("path"), "new_line": c.get("line") or c.get("original_line")},
            )
        )
    return list(threads.values())


def github_request(data):
    client = Remote(data.get("connection", {}), "github")
    project = repository(data["project"])
    if len(project.split("/")) != 2:
        raise ValueError("Enter a GitHub owner/repository.")
    root = "repos/" + project
    op = data["operation"]
    page = int(identifier(data.get("page", 1)))

    def get(path, query=None):
        return client.request(root + path, query=query)

    if op in ("threads", "threadNotes", "threadState", "threadReply", "threadSource"):
        from studio.integrations.github_threads import github_threads

        return github_threads(client, project, data)
    if op == "list":
        query = data.get("search", "").strip()
        if query:
            phrase = query.replace('"', " ").replace("\\", " ")
            response = client.request(
                "search/issues",
                query={
                    "q": f'is:open is:pr repo:{project} in:title "{phrase}"',
                    "per_page": 30,
                    "page": page,
                },
            )
            rows = response.get("items", [])
        else:
            rows = get("/pulls", {"state": "open", "per_page": 30, "page": page})
        return {
            "items": [
                dict(
                    number=r["number"],
                    title=r["title"],
                    head=(r.get("head") or {}).get("label", ""),
                    base=(r.get("base") or {}).get("ref", ""),
                )
                for r in rows
            ],
            "next": len(rows) == 30,
        }
    if op == "create":
        values = {k: required_text(data[k], k) for k in ("title", "head", "base")}
        response = client.request(root + "/pulls", "POST", dict(**values, body=data.get("description", "")))
        return {"number": response["number"], "url": response.get("html_url")}
    if op == "annotations":
        rows = get("/check-runs/" + identifier(data["id"]) + "/annotations", {"per_page": 50, "page": page})
        return {
            "items": [
                {k: r.get(k) for k in ("path", "start_line", "annotation_level", "title", "message")}
                for r in rows
            ],
            "next": len(rows) == 50,
        }
    number = identifier(data["number"])
    path = "/pulls/" + number
    if op == "legacyThreads":
        comments = get(path + "/comments", {"per_page": 50, "page": page})
        return dict(threads=legacy_discussions(comments), nextThreads=len(comments) == 50)
    if op == "detail":
        pr = get(path)
        sha = pr["head"]["sha"]
        base = pr["base"]["ref"]
        file_rows = get(path + "/files", {"page": page, "per_page": 30})
        comments = [] if data.get("providerThreads") else get(
            path + "/comments", {"per_page": 50, "page": identifier(data.get("threadPage", 1))}
        )
        reviews = get(path + "/reviews", {"per_page": 100})
        cp = identifier(data.get("pipelinePage", 1))
        checks = get("/commits/" + sha + "/check-runs", {"per_page": 50, "page": cp}).get("check_runs", [])
        statuses = get("/commits/" + sha + "/status", {"per_page": 50, "page": cp}).get("statuses", [])
        required, known = requirements(client, root, base)

        def needed(name, app):
            return any(n == name and (a in (None, -1) or a == app) for n, a in required)

        results = [
            dict(
                id=c.get("id"),
                name=c["name"],
                status=c.get("conclusion") or c.get("status"),
                revision=c.get("head_sha") or sha,
                url=c.get("details_url") or c.get("html_url"),
                required=needed(c["name"], (c.get("app") or {}).get("id")),
            )
            for c in checks
        ]
        results.extend(
            dict(
                name=c["context"],
                status=c["state"],
                revision=sha,
                url=c.get("target_url"),
                required=needed(c["context"], None),
            )
            for c in statuses
        )
        return dict(
            number=int(number),
            title=pr["title"],
            head=pr["head"].get("label") or pr["head"].get("ref"),
            base=base,
            revision=sha,
            url=pr.get("html_url"),
            files=[
                dict(
                    path=f["filename"],
                    oldPath=f.get("previous_filename") or f["filename"],
                    patch=display_diff(f["filename"], f.get("patch") or ""),
                    limited="patch" not in f,
                )
                for f in file_rows
            ],
            threads=legacy_discussions(comments),
            reviews=[
                dict(
                    author=(r.get("user") or {}).get("login"),
                    state=r.get("state"),
                    revision=r.get("commit_id"),
                )
                for r in reviews
            ],
            reviewers=[r.get("login") for r in pr.get("requested_reviewers", [])],
            checks=results,
            required=sorted({n for n, _ in required}),
            requiredKnown=known,
            next=len(file_rows) == 30,
            nextThreads=len(comments) == 50,
            nextPipelines=len(checks) == 50 or len(statuses) == 50,
        )
    if op in ("comment", "review"):
        if get(path)["head"]["sha"] != data.get("revision"):
            raise ValueError("The pull request changed. Refresh its diff before submitting.")
    if op == "comment":
        if data.get("side") not in ("old", "new"):
            raise ValueError("Select an added or removed line.")
        client.request(
            root + path + "/comments",
            "POST",
            {
                "commit_id": data["revision"],
                "body": required_text(data["body"], "comment"),
                "path": required_text(data["path"], "path"),
                "side": "LEFT" if data["side"] == "old" else "RIGHT",
                "line": int(identifier(data["line"])),
            },
        )
    elif op == "reply":
        client.request(
            root + path + "/comments/" + identifier(data["thread"]) + "/replies",
            "POST",
            {"body": required_text(data["body"], "reply")},
        )
    elif op == "reviewers":
        users = [required_text(s, "reviewer") for s in data.get("reviewers", [])]
        if not users:
            raise ValueError("Choose at least one reviewer.")
        client.request(root + path + "/requested_reviewers", "POST", {"reviewers": users})
    elif op == "review":
        event = data.get("event")
        if event not in ("APPROVE", "COMMENT", "REQUEST_CHANGES"):
            raise ValueError("Select a review decision.")
        body = data.get("body", "") if event == "APPROVE" else required_text(data["body"], "review comment")
        client.request(
            root + path + "/reviews", "POST", {"event": event, "body": body, "commit_id": data["revision"]}
        )
    else:
        raise ValueError("Unknown pull request operation.")
    return {"number": int(number)}
