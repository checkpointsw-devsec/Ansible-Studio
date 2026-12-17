"""GitLab merge requests, diff discussions and pipelines."""

from urllib.parse import quote

from studio.integrations.git_project import display_diff
from studio.integrations.gitlab_approvals import GitLabApprovalReview, diff_identity, displayed_revision, person_list
from studio.integrations.remote_api import Remote, identifier, repository, required_text


def gitlab_request(data):
    client = Remote(data.get("connection", {}), "gitlab")
    project = repository(data["project"])
    root = "api/v4/projects/" + quote(project, safe="")
    op = data["operation"]
    page = int(identifier(data.get("page", 1)))

    def get(path, params=None):
        return client.request(root + path, query=params)

    if op == "list":
        results = get(
            "/merge_requests",
            {
                "state": "opened",
                "scope": "all",
                "per_page": 30,
                "page": page,
                "search": data.get("search", ""),
            },
        )
        return {
            "items": [
                dict(
                    number=r["iid"],
                    title=r["title"],
                    head=r.get("source_branch"),
                    base=r.get("target_branch"),
                )
                for r in results
            ],
            "next": len(results) == 30,
        }
    if op == "create":
        values = {k: required_text(data[k], k) for k in ("title", "head", "base")}
        mr = client.request(
            root + "/merge_requests",
            "POST",
            dict(
                title=values["title"],
                source_branch=values["head"],
                target_branch=values["base"],
                description=data.get("description", ""),
            ),
        )
        return {"number": mr["iid"], "url": mr.get("web_url")}
    if op in ("jobs", "trace"):
        number = identifier(data["id"])
        if op == "trace":
            info = client.request(root + "/jobs/" + number + "/trace", raw=True)
            from studio.execution.regression_cases import assertion_locations

            return {
                "text": display_diff("job.log", info["text"]),
                "truncated": info["truncated"],
                "assertions": assertion_locations(info["text"]),
            }
        jobs = get("/pipelines/" + number + "/jobs", {"per_page": 50, "page": page})
        return {
            "items": [{k: j.get(k) for k in ("id", "name", "status", "web_url")} for j in jobs],
            "next": len(jobs) == 50,
        }
    number = identifier(data["number"])
    request = "/merge_requests/" + number
    if op in ("approval-head", "approval-status", "reviewer-search", "request-reviewer", "approve"):
        return GitLabApprovalReview(client, project, root, number).handle(data)
    if op == "detail":
        mr = get(request)
        diffs = get(request + "/diffs", {"per_page": 30, "page": page})
        threads = get(
            request + "/discussions", {"per_page": 50, "page": identifier(data.get("threadPage", 1))}
        )
        pipelines = get(
            request + "/pipelines", {"per_page": 30, "page": identifier(data.get("pipelinePage", 1))}
        )
        return dict(
            number=mr["iid"], project=project,
            title=mr["title"],
            head=mr.get("source_branch"),
            base=mr.get("target_branch"),
            revision=displayed_revision(mr), diffIdentity=diff_identity(mr),
            assignedReviewers=person_list(mr.get("reviewers")), reviewersKnown=isinstance(mr.get("reviewers"),list),
            url=mr.get("web_url"),
            files=[
                dict(
                    path=f["new_path"],
                    oldPath=f["old_path"],
                    patch=display_diff(f["new_path"], f.get("diff") or ""),
                    limited=bool(f.get("collapsed") or f.get("too_large")),
                )
                for f in diffs
            ],
            next=len(diffs) == 30,
            threads=[
                dict(
                    id=t["id"],
                    notes=[
                        dict(
                            id=n["id"],
                            body=n.get("body"),
                            author=(n.get("author") or {}).get("username"),
                            resolved=n.get("resolved"),
                            resolvable=n.get("resolvable"),
                            position=n.get("position"),
                        )
                        for n in t["notes"]
                        if not n.get("system")
                    ],
                )
                for t in threads
            ],
            nextThreads=len(threads) == 50,
            pipelines=[{k: p.get(k) for k in ("id", "sha", "status", "web_url")} for p in pipelines],
            nextPipelines=len(pipelines) == 30,
        )
    if op == "comment":
        refs = get(request).get("diff_refs") or {}
        if not refs.get("head_sha") or data.get("revision") != refs["head_sha"]:
            raise ValueError("The merge request changed. Refresh its diff before posting.")
        pos = {k: refs[k] for k in ("base_sha", "start_sha", "head_sha")}
        pos.update(
            position_type="text",
            old_path=required_text(data["oldPath"], "old path"),
            new_path=required_text(data["path"], "path"),
        )
        side = data["side"]
        if side not in ("old", "new"):
            raise ValueError("Choose a changed line.")
        pos[side + "_line"] = int(identifier(data["line"]))
        client.request(
            root + request + "/discussions",
            "POST",
            dict(body=required_text(data["body"], "comment"), position=pos),
        )
    elif op in ("reply", "resolve"):
        thread = quote(required_text(data["thread"], "discussion"), safe="")
        here = root + request + "/discussions/" + thread
        if op == "reply":
            client.request(here + "/notes", "POST", {"body": required_text(data["body"], "reply")})
        else:
            client.request(here, "PUT", {"resolved": bool(data.get("resolved", True))})
    else:
        raise ValueError("Unknown merge request operation.")
    return {"number": int(number)}
