"""GitLab reviewer assignments and approval state for the displayed merge request."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import re

from studio.integrations.remote_api import ServiceError, identifier


_PERMISSIONS = """query StudioReviewerAccess($project: ID!, $number: String!) {
  project(fullPath: $project) { mergeRequest(iid: $number) { iid userPermissions { updateMergeRequest canApprove } } }
}"""
_APPEND = """mutation StudioRequestReviewer($input: MergeRequestSetReviewersInput!) {
  mergeRequestSetReviewers(input: $input) { errors mergeRequest { iid } }
}"""


def displayed_revision(mr):
    return (mr.get("diff_refs") or {}).get("head_sha") or mr.get("sha") or ""


def diff_identity(mr):
    refs = mr.get("diff_refs") or {}
    fields = [displayed_revision(mr), refs.get("base_sha"), refs.get("start_sha"),
              mr.get("target_branch"), mr.get("source_project_id"), mr.get("target_project_id")]
    return sha256(json.dumps(fields).encode()).hexdigest()


def person_record(entry):
    if not isinstance(entry, dict):
        return {}
    user = entry.get("user", entry)
    return user if isinstance(user, dict) and type(user.get("id")) is int and user["id"] > 0 else {}


def person_list(items):
    result, known = [], set()
    for entry in items if isinstance(items, list) else ():
        user = person_record(entry)
        login = user.get("username")
        if isinstance(login, str) and login and user["id"] not in known:
            result.append(dict(id=user["id"], username=login, name=user.get("name") or ""))
            known.add(user["id"])
    return result


def optional(client, path, query=None):
    try:
        return client.request(path, query=query)
    except ServiceError as exc:
        if exc.status not in (401, 403, 404, 405):
            raise
        return None


def viewer_permissions(client, project, number):
    if not client.headers.get("PRIVATE-TOKEN"):
        return {"assign": False, "approve": False}
    try:
        response = optional(client, "api/graphql", {"query": _PERMISSIONS, "variables": json.dumps({"project": project, "number": number})})
    except ServiceError as exc:
        if exc.status not in (400, 422):
            raise
        return {}
    if not isinstance(response, dict):
        return {}
    project_data = (response.get("data") or {}).get("project") or {}
    mr = project_data.get("mergeRequest") or {}
    if str(mr.get("iid")) != number:
        return {}
    permissions = mr.get("userPermissions") or {}
    return {name: permissions[field] for name, field in (("assign", "updateMergeRequest"), ("approve", "canApprove"))
            if isinstance(permissions.get(field), bool)}


def count(value):
    return value if type(value) is int and value >= 0 else None


def rule_summary(rule):
    approved = rule.get("approved")
    needed = count(rule.get("approvals_required"))
    votes = rule.get("approved_by")
    approvers = person_list(votes)
    voter_ids = [person_record(v).get("id") for v in votes] if isinstance(votes, list) else None
    remaining = count(rule.get("approvals_left"))
    if approved is True or needed == 0:
        remaining = 0
    elif remaining is None and needed is not None and voter_ids is not None and None not in voter_ids:
        received = len(set(voter_ids))
        if needed > received:
            remaining = needed - received
    eligible = person_list(rule.get("eligible_approvers"))
    return dict(name=rule.get("name") or "Unnamed rule", kind=rule.get("rule_type"), approved=approved,
                required=needed, remaining=remaining, approvers=approvers, eligible=eligible[:12],
                moreEligible=max(0, len(eligible) - 12), hidden=bool(rule.get("contains_hidden_groups")))


def preparing(mr):
    revision = displayed_revision(mr)
    return (not re.fullmatch(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})", revision) or
            bool(mr.get("sha") and mr["sha"] != revision) or
            mr.get("detailed_merge_status") in ("checking", "approvals_syncing", "preparing"))


def changed(mr, data):
    return displayed_revision(mr) != data.get("revision") or diff_identity(mr) != data.get("diffIdentity")


def changed_response(mr):
    return dict(changed=True, revision=displayed_revision(mr), diffIdentity=diff_identity(mr))


def project_members(client, root, query, page):
    if not isinstance(query, str) or not query.strip() or len(query) > 200:
        raise ValueError("Enter part of a project member’s name or username.")
    members = client.request(root + "/users", query=dict(search=query.strip(), per_page=25, page=identifier(page)))
    if not isinstance(members, list):
        raise ValueError("GitLab could not list project members.")
    active = [m for m in members if isinstance(m, dict) and m.get("state", "active") == "active" and not m.get("locked")]
    return dict(items=person_list(active), next=len(members) == 25)


class GitLabApprovalReview:
    def __init__(self, client, project, root, number):
        self.client, self.project, self.root, self.number = client, project, root, number
        self.path = root + "/merge_requests/" + number

    def read(self):
        mr = self.client.request(self.path)
        if not isinstance(mr, dict) or str(mr.get("iid")) != self.number:
            raise ValueError("GitLab returned a different merge request.")
        return mr

    def status(self, mr, data):
        issues = []

        def available(label, future):
            try:
                return future.result()
            except ValueError:
                issues.append("GitLab could not load " + label + ". Refresh to try again.")
                return None

        with ThreadPoolExecutor(max_workers=3) as pool:
            summary_read = pool.submit(optional, self.client, self.path + "/approvals")
            rules_read = pool.submit(optional, self.client, self.path + "/approval_state")
            access_read = (pool.submit(viewer_permissions, self.client, self.project, self.number)
                           if mr.get("state") == "opened" else None)
            summary = available("the approval summary", summary_read)
            state = available("the approval rules", rules_read)
            access = (available("reviewer permissions", access_read) or {}) if access_read else {"assign": False, "approve": False}
        latest = self.read()
        if changed(latest, data):
            return changed_response(latest)
        full_rules = isinstance(state, dict) and isinstance(state.get("rules"), list)
        summary = summary if isinstance(summary, dict) else {}
        rules = state["rules"] if full_rules else summary.get("approval_rules_left") or []
        can_approve = summary.get("user_can_approve")
        if not isinstance(can_approve, bool):
            can_approve = access.get("approve")
        return dict(
            revision=displayed_revision(latest), opened=latest.get("state") == "opened", preparing=preparing(latest),
            reviewers=person_list(latest.get("reviewers")), reviewersKnown=isinstance(latest.get("reviewers"), list),
            canAssign=access.get("assign"), summaryKnown=bool(summary), rulesKnown=full_rules, approved=summary.get("approved"),
            required=count(summary.get("approvals_required")), remaining=count(summary.get("approvals_left")),
            hasApproved=summary.get("user_has_approved") is True,
            canApprove=can_approve if self.client.headers.get("PRIVATE-TOKEN") else False,
            needsPassword=summary.get("require_password_to_approve") is True, approvers=person_list(summary.get("approved_by")),
            rules=[rule_summary(r) for r in rules if isinstance(r, dict)], warnings=issues,
        )

    def approve(self, mr, data):
        if preparing(mr):
            raise ValueError("GitLab is preparing the diff or recalculating approvals. Refresh before approving.")
        summary = optional(self.client, self.path + "/approvals") or {}
        latest = self.read()
        if changed(latest, data):
            return changed_response(latest)
        if latest.get("state") != "opened" or preparing(latest):
            raise ValueError("GitLab changed the merge request state. Refresh before approving.")
        if summary.get("user_has_approved"):
            return dict(already=True)
        allowed = summary.get("user_can_approve")
        if allowed is None:
            allowed = viewer_permissions(self.client, self.project, self.number).get("approve")
        if allowed is not True:
            raise ValueError("GitLab has not granted approval permission to this account.")
        body = {"sha": displayed_revision(latest)}
        if summary.get("require_password_to_approve"):
            password = data.get("password")
            if not isinstance(password, str) or not password or len(password) > 1024:
                raise ValueError("GitLab requires re-authentication to approve this merge request.")
            body["approval_password"] = password
        try:
            self.client.request(self.path + "/approve", "POST", body)
        except ServiceError as exc:
            if exc.status == 409:
                return dict(changed_response(self.read()), diffConflict=True)
            if exc.status == 401 and "approval_password" in body:
                raise ValueError("GitLab rejected re-authentication. Open the merge request in GitLab if your group requires SAML sign-in.") from None
            raise
        return dict(approved=True)

    def assign(self, data):
        user = data.get("username")
        if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,255}", user):
            raise ValueError("Choose a GitLab reviewer.")
        wanted = identifier(data["userId"]) if data.get("userId") is not None else None
        if wanted:
            matches = project_members(self.client, self.root, data.get("search") or user, data.get("page", 1))
            if not any(str(m["id"]) == wanted and m["username"] == user for m in matches["items"]):
                raise ValueError("This project member changed or is unavailable. Search again.")
        latest = self.read()
        if changed(latest, data):
            return changed_response(latest)
        if latest.get("state") != "opened":
            raise ValueError("This merge request is closed.")
        if any(u["username"].casefold() == user.casefold() for u in person_list(latest.get("reviewers"))):
            return dict(already=True)
        values = dict(projectPath=self.project, iid=self.number, reviewerUsernames=[user], operationMode="APPEND")
        response = self.client.request("api/graphql", "POST", dict(query=_APPEND, variables={"input": values}))
        result = (response.get("data") or {}).get("mergeRequestSetReviewers") or {}
        if response.get("errors") or result.get("errors") or str((result.get("mergeRequest") or {}).get("iid")) != self.number:
            raise ValueError("GitLab could not assign this reviewer. Check review permissions and the project’s reviewer limit.")
        try:
            confirmed = self.read()
        except ValueError:
            return dict(requested=True, notice="GitLab accepted the request. Refresh assigned reviewers to confirm it.")
        if not any(u["username"].casefold() == user.casefold() and (wanted is None or str(u["id"]) == wanted)
                   for u in person_list(confirmed.get("reviewers"))):
            return dict(requested=False, notice="GitLab did not confirm the requested reviewer. Check the username and project reviewer limit.")
        return dict(requested=True)

    def handle(self, data):
        op = data["operation"]
        mr = self.read()
        if changed(mr, data):
            return changed_response(mr)
        opened = mr.get("state") == "opened"
        if op == "approval-head":
            return dict(changed=False, preparing=preparing(mr), opened=opened)
        if op == "approval-status":
            return self.status(mr, data)
        if not opened or not self.client.headers.get("PRIVATE-TOKEN"):
            raise ValueError("This merge request is read-only for this connection.")
        if op == "approve":
            return self.approve(mr, data)
        try:
            access = viewer_permissions(self.client, self.project, self.number)
        except ValueError:
            # GitLab still authorizes the member search and the additive mutation independently.
            access = {}
        if access.get("assign") is False:
            raise ValueError("This account cannot change reviewers on this merge request.")
        if op == "reviewer-search":
            return project_members(self.client, self.root, data.get("search"), data.get("page", 1))
        if op == "request-reviewer":
            return self.assign(data)
        raise ValueError("Unknown merge request review action.")
