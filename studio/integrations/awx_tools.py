"""AWX projects, launch prompts, surveys and revision-aware job results."""

import re
from studio.integrations.awx_revisions import comparison, observe_revision, reviewed_inputs
from studio.execution.failure_details import FAILURES, Redactor, enabled, failure_details, protected_result
from studio.integrations.remote_api import Remote, ServiceError, identifier, items, repository_key

_FIELDS = {
    "inventory": "ask_inventory_on_launch",
    "credentials": "ask_credential_on_launch",
    "limit": "ask_limit_on_launch",
    "job_tags": "ask_tags_on_launch",
    "skip_tags": "ask_skip_tags_on_launch",
    "scm_branch": "ask_scm_branch_on_launch",
    "job_type": "ask_job_type_on_launch",
    "execution_environment": "ask_execution_environment_on_launch",
    "diff_mode": "ask_diff_mode_on_launch",
    "verbosity": "ask_verbosity_on_launch",
    "forks": "ask_forks_on_launch",
    "timeout": "ask_timeout_on_launch",
    "job_slice_count": "ask_job_slice_count_on_launch",
    "instance_groups": "ask_instance_groups_on_launch",
    "labels": "ask_labels_on_launch",
}


def task_location(value):
    if not isinstance(value, str):
        return "", 1
    match = re.match(r"^(.*?):(\d+)(?::\d+)?$", value)
    name = (match[1] if match else value).replace("\\", "/")
    if "/project/" in name:
        name = name.split("/project/", 1)[1]
    if name.startswith("/") or ":" in name or ".." in name.split("/"):
        return "", 1
    return name, int(match[2]) if match else 1


def brief_template(client, key):
    template = client.request(f"api/v2/job_templates/{key}/")
    if template.get("id") and identifier(template["id"]) != key:
        raise ValueError("AWX returned a different job template.")
    capabilities = (template.get("summary_fields") or {}).get("user_capabilities") or {}
    can_launch = capabilities.get("start", True)
    launch = {}
    if can_launch:
        try:
            launch = client.request(f"api/v2/job_templates/{key}/launch/")
        except ServiceError as exc:
            if exc.status != 403:
                raise
            can_launch = False
    summary = template.get("summary_fields") or {}
    project = dict(summary.get("project") or {})
    if template.get("project"):
        try:
            project = client.request("api/v2/projects/" + identifier(template["project"]) + "/")
            if project.get("id") and identifier(project["id"]) != identifier(template["project"]):
                raise ValueError("AWX returned a different source project.")
        except ServiceError as exc:
            if exc.status not in (403, 404):
                raise
            project.update(id=template["project"], summary_fields={"user_capabilities": {"start": False}})
    survey = []
    if can_launch and template.get("survey_enabled"):
        spec = client.request(f"api/v2/job_templates/{key}/survey_spec/")
        for item in spec.get("spec", []):
            entry = {
                k: item.get(k)
                for k in ("variable", "question_name", "type", "required", "choices", "min", "max")
            }
            if item.get("type") != "password":
                entry["default"] = item.get("default")
            survey.append(entry)
    sync_capability = (project.get("summary_fields") or {}).get("user_capabilities", {}).get("start")
    return dict(
        id=int(key),
        name=template.get("name"),
        playbook=template.get("playbook"),
        survey=survey,
        canLaunch=can_launch,
        prompts=[field for field, flag in _FIELDS.items() if template.get(flag)],
        extra=bool(template.get("ask_variables_on_launch")),
        passwords=launch.get("passwords_needed_to_start", []),
        needed=launch.get("variables_needed_to_start", []),
        inventory=summary.get("inventory", {}).get("name") or template.get("inventory"),
        environment=summary.get("execution_environment", {}).get("name")
        or template.get("execution_environment"),
        templateBranch=template.get("scm_branch") or "",
        branch=template.get("scm_branch") or project.get("scm_branch", ""),
        project=dict(
            repository=repository_key(project.get("scm_url")),
            canSync=sync_capability is not False,
            syncPermission="unknown" if sync_capability is None else "allowed" if sync_capability else "denied",
            **{k: project.get(k) for k in ("id", "name", "scm_revision", "status", "scm_branch", "scm_type", "allow_override", "scm_update_on_launch")},
        ),
    )


_CHILD_ROUTES = {
    "job": "jobs",
    "workflow_job": "workflow_jobs",
    "project_update": "project_updates",
    "inventory_update": "inventory_updates",
    "workflow_approval": "workflow_approvals",
    "ad_hoc_command": "ad_hoc_commands",
    "system_job": "system_jobs",
}
_FINISHED = {"successful", "failed", "canceled", "error"}


def workflow_run(client, key, page):
    workflow = client.request(f"api/v2/workflow_jobs/{key}/")
    nodes = client.request(
        f"api/v2/workflow_jobs/{key}/workflow_nodes/", query={"page": page, "page_size": 50, "order_by": "id"}
    )
    result = []
    for node in nodes.get("results", []):
        summary = node.get("summary_fields") or {}
        template, job = summary.get("unified_job_template") or {}, summary.get("job") or {}
        child = node.get("job") or job.get("id")
        related = ((node.get("related") or {}).get("job") or "").rstrip("/").split("/")
        resource = related[-2] if len(related) > 1 else ""
        kind = job.get("type") or job.get("unified_job_type")
        if kind not in _CHILD_ROUTES:
            kind = next((k for k, r in _CHILD_ROUTES.items() if r == resource), "")
        status = job.get("status")
        if not status:
            status = (
                "skipped"
                if node.get("do_not_run")
                else (
                    "not launched"
                    if not child and workflow.get("status") in _FINISHED
                    else "waiting" if not child else "unknown"
                )
            )
        result.append(
            dict(
                id=node["id"],
                identifier=node.get("identifier"),
                template=template.get("name")
                or job.get("name")
                or str(node.get("unified_job_template") or "Removed template"),
                type=kind,
                job=child,
                status=status,
                edges={
                    label: node.get(field) or []
                    for label, field in (
                        ("On success", "success_nodes"),
                        ("On failure", "failure_nodes"),
                        ("Always", "always_nodes"),
                    )
                },
            )
        )
    return dict(
        id=workflow["id"],
        name=workflow.get("name"),
        status=workflow.get("status"),
        inventory=workflow.get("inventory"),
        revision=workflow.get("scm_revision"),
        nodes=result,
        next=bool(nodes.get("next")),
    )


def job_event(client, entry, detail=False):
    d = entry.get("event_data")
    d = d if isinstance(d, dict) else {}
    res = d.get("res") or {}
    if not isinstance(res, dict):
        res = {}
    hidden = protected_result(res, d, entry)
    path, line = task_location(d.get("task_path"))
    event_name = entry.get("event", "")
    outcome = event_name.removeprefix("runner_") if event_name.startswith("runner_item_on_") else event_name.removeprefix("runner_on_")
    if outcome == "failed" and enabled(d.get("ignore_errors")):
        outcome = "ignored"
    cleaner = Redactor(res, d.get("task_args"), getattr(client, "headers", {})) if not hidden else None
    name = d.get("task") or entry.get("task") or ""
    event = dict(outcome=outcome, path=path, line=line, host=entry.get("host_name") or d.get("host"),
                 task="Protected task" if hidden else cleaner.excerpt(name, 500, 2)[0], protected=hidden,
                 eventId=entry.get("id") or entry.get("counter"))
    if not hidden and outcome in FAILURES:
        event["failure"] = failure_details(res, cleaner)
    if not detail and not hidden and outcome in FAILURES and not event["failure"] and entry.get("id"):
        event["detailId"] = entry["id"]
        if not res:
            event["task"] = "Task failure"
    return event


def awx(client, data, records=None):
    op = data["operation"]
    if op == "workflows":
        page = client.request(
            "api/v2/workflow_jobs/",
            query={
                "page_size": 50,
                "page": identifier(data.get("page", 1)),
                "search": data.get("search", ""),
                "order_by": "-id",
            },
        )
        return {"items": items(page, ("id", "name", "status", "started")), "next": bool(page.get("next"))}
    if op == "templates":
        page = client.request(
            "api/v2/job_templates/",
            query={
                "page_size": 50,
                "page": identifier(data.get("page", 1)),
                "search": data.get("search", ""),
            },
        )
        return {"items": items(page, ("id", "name", "playbook")), "next": bool(page.get("next"))}
    key = identifier(data.get("id"))
    if op == "workflow":
        return workflow_run(client, key, identifier(data.get("page", 1)))
    if op == "workflow-child":
        kind = data.get("type")
        if kind not in _CHILD_ROUTES or kind in ("job", "workflow_job"):
            raise ValueError("Choose a supported child resource.")
        child = client.request(f"api/v2/{_CHILD_ROUTES[kind]}/{key}/")
        return dict(
            id=child["id"],
            name=child.get("name"),
            status=child.get("status"),
            finished=child.get("finished"),
            inventory=child.get("inventory"),
            revision=child.get("scm_revision"),
        )
    if op == "inventory":
        info = client.request(f"api/v2/inventories/{key}/")
        return {k: info.get(k) for k in ("id", "name", "total_hosts", "total_groups", "organization")}
    if op == "template":
        info = brief_template(client, key)
        if data.get("review") is not None:
            info["comparison"] = comparison(info, data["review"], client.base)
        return info
    if op == "sync":
        if data.get("review") is not None:
            info = brief_template(client, identifier(data.get("template")))
            plan = comparison(info, data["review"], client.base)
            if str(plan["project"]) != key or not plan["canSync"] or data.get("fingerprint") != plan["fingerprint"]:
                raise ValueError("The reviewed project or sync permission changed. Refresh the revision comparison.")
        result = client.request(f"api/v2/projects/{key}/update/", "POST", {})
        return {"id": result.get("project_update") or result.get("id"), "status": result.get("status")}
    if op == "sync-status":
        result = client.request(f"api/v2/project_updates/{key}/")
        return {k: result.get(k) for k in ("id", "status", "scm_revision")}
    if op == "launch":
        info = brief_template(client, key)
        if not info["canLaunch"]:
            raise ValueError("This account has read-only access to the template.")
        inputs = data.get("inputs") or {}
        if not isinstance(inputs, dict) or set(inputs) - set(info["prompts"]) - {
            "extra_vars",
            "credential_passwords",
        }:
            raise ValueError("The template does not prompt for one of these fields.")
        extra = inputs.get("extra_vars") or {}
        spec = {q["variable"]: q for q in info["survey"]}
        if not isinstance(extra, dict) or (
            not info["extra"] and set(extra) - spec.keys() - set(info["needed"])
        ):
            raise ValueError("Supply only prompted extra variables or survey answers.")
        if set((inputs.get("credential_passwords") or {})) - set(info["passwords"]):
            raise ValueError("Supply only requested credential passwords.")
        inputs = dict(inputs)
        record = reviewed_inputs(info, data, inputs, client.base) if data.get("review") is not None else None
        response = client.request(f"api/v2/job_templates/{key}/launch/", "POST", inputs)
        result = dict(id=response.get("job") or response.get("id"),
                      ignored=list((response.get("ignored_fields") or {}).keys()))
        if record:
            record["ignoredPin"] = "scm_branch" in result["ignored"]
            observe_revision(record, response, launch=True)
            result["reviewRun"] = record
            if records and result["id"]:
                result["storageWarning"] = records.save(client.base, result["id"], record)
        return result
    if op == "cancel":
        client.request(f"api/v2/jobs/{key}/cancel/", "POST", {})
        return {"id": int(key)}
    if op == "job-event":
        event_id = identifier(data.get("event"))
        raw = client.request(f"api/v2/job_events/{event_id}/")
        owner = raw.get("job") or ((raw.get("summary_fields") or {}).get("job") or {}).get("id")
        if not owner:
            related = ((raw.get("related") or {}).get("job") or "").rstrip("/")
            owner = related.rsplit("/", 1)[-1]
        if str(owner) != key or str(raw.get("id")) != event_id:
            raise ValueError("This event does not belong to the selected AWX job.")
        return job_event(client, raw, detail=True)
    if op == "job":
        job = client.request(f"api/v2/jobs/{key}/")
        if identifier(job.get("id")) != key:
            raise ValueError("AWX returned a different job.")
        review_run = records.observe(client.base, job) if records else None
        unavailable = False
        try:
            page = client.request(f"api/v2/jobs/{key}/job_events/", query={
                "page_size": 80, "page": identifier(data.get("page", 1)), "order_by": "-counter",
                "or__event__startswith": "runner_on_", "or__event": "runner_item_on_failed",
            })
        except ServiceError as exc:
            if exc.status not in (403, 404):
                raise
            unavailable, page = True, {}
        events = [job_event(client, entry) for entry in page.get("results", [])]
        return dict(
            id=job["id"],
            name=job.get("name"),
            status=job.get("status"),
            revision=job.get("scm_revision"),
            reviewRun=review_run, eventsUnavailable=unavailable, playbook=job.get("playbook"),
            project=job.get("project"),
            inventory=job.get("inventory"),
            events=events,
            next=bool(page.get("next")),
        )
    raise ValueError("Unknown AWX operation.")


def awx_request(data, records=None):
    return awx(Remote(data.get("connection", {}), "awx"), data, records)
