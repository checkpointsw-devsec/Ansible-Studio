"""GitHub pull request conversations with provider-owned state and original locations."""

import re
from copy import copy

from studio.integrations.git_project import display_diff
from studio.integrations.remote_api import ResponseTooLarge, identifier, required_text
from studio.integrations.review_workspace import MAX_SOURCE_BYTES, ProviderTree, file_allowed, object_id, readable
from studio.project.source_workspace import mask_no_log

PAGE = "pageInfo { hasNextPage endCursor }"
MESSAGES = "nodes { id body author { login } } " + PAGE
FIELDS = """
    id path diffSide startDiffSide line startLine originalLine originalStartLine subjectType
    isResolved isOutdated resolvedBy { login } viewerCanResolve viewerCanUnresolve viewerCanReply
    origin: comments(first: 1) {
      nodes { path url diffHunk originalCommit { oid url } }
    }
    comments(first: 5) { %s }
""" % MESSAGES
LIST = """
query StudioReviewThreads($owner: String!, $repo: String!, $number: Int!, $after: String, $first: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      id headRefOid reviewThreads(first: $first, after: $after) { totalCount nodes { %s } %s }
    }
  }
}""" % (FIELDS, PAGE)
ORIGINAL_SOURCE = """
    diffSide startDiffSide originalStartLine originalLine
    origin: comments(first: 1) { nodes { path originalCommit {
      oid repository { nameWithOwner }
      file(path: $path) { oid mode path object { ... on Blob { byteSize isBinary } } }
    } } }
"""
CONTEXT = """
query StudioThreadContext($owner: String!, $repo: String!, $number: Int!, $thread: ID!%s) {
  repository(owner: $owner, name: $repo) { pullRequest(number: $number) { id headRefOid } }
  node(id: $thread) { ... on PullRequestReviewThread {
    id pullRequest { id } isResolved resolvedBy { login } viewerCanResolve viewerCanUnresolve viewerCanReply %s
  } }
}"""


def opaque(value, name):
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,2048}", value):
        raise ValueError(f"Invalid GitHub {name}.")
    return value


def graphql(client, query, variables):
    endpoint = copy(client)
    path = "graphql"
    if endpoint.base.endswith("/api/v3"):
        endpoint.base = endpoint.base.removesuffix("/api/v3")
        path = "api/graphql"
    result = endpoint.request(path, "POST", {"query": query, "variables": variables})
    data = result.get("data") if isinstance(result, dict) else None
    if isinstance(data, dict):
        errors = result.get("errors") or []
        if not errors:
            return data
        if query == LIST and all(optional_detail_error(error) for error in errors):
            return dict(data, incompleteThreadDetails=True)
    raise ValueError("GitHub could not complete the thread request. Refresh the conversations and check your permissions.")


def optional_detail_error(error):
    path = error.get("path") if isinstance(error, dict) else None
    return (isinstance(path, list) and len(path) >= 6 and
            path[:4] == ["repository", "pullRequest", "reviewThreads", "nodes"] and type(path[4]) is int and
            path[5] in ("origin", "comments", "resolvedBy"))


def next_cursor(connection):
    page = connection.get("pageInfo") or {}
    return opaque(page.get("endCursor"), "page cursor") if page.get("hasNextPage") else None


def note_record(comment):
    return dict(id=comment["id"], body=comment.get("body") or "", author=(comment.get("author") or {}).get("login") or "Reviewer")


def notes(connection):
    return [note_record(comment) for comment in connection.get("nodes") or [] if comment]


def original_hunk(path, text):
    if not text:
        return ""
    private = re.search(r"""(?im)\bno_log[ \t]*:(?![ \t]*['"]?(?:false|no|off|0)['"]?[ \t]*(?:[,}#\r\n]|$))""", text)
    if not file_allowed(path) or private:
        return "Protected diff. Contents withheld."
    return display_diff(path, text)


def thread_info(item):
    origin = next((v for v in (item.get("origin") or {}).get("nodes") or [] if v), {})
    commit = origin.get("originalCommit") or {}
    comments = item.get("comments") or {}
    return dict(
        id=item["id"], path=item.get("path"), side=item.get("diffSide"), startSide=item.get("startDiffSide"),
        line=item.get("line"), startLine=item.get("startLine"), fileLevel=item.get("subjectType") == "FILE",
        originalPath=origin.get("path") or item.get("path"), originalLine=item.get("originalLine"),
        originalStart=item.get("originalStartLine"), originalRevision=commit.get("oid"), commitUrl=commit.get("url"),
        commentUrl=origin.get("url"), hunk=original_hunk(origin.get("path") or item.get("path") or "", origin.get("diffHunk") or ""),
        resolved=item.get("isResolved"), outdated=item.get("isOutdated"), resolver=(item.get("resolvedBy") or {}).get("login"),
        canResolve=item.get("viewerCanResolve") is True, canReopen=item.get("viewerCanUnresolve") is True,
        canReply=item.get("viewerCanReply") is True,
        notes=notes(comments), nextNotes=next_cursor(comments),
    )


def pull_request(result):
    pr = (result.get("repository") or {}).get("pullRequest")
    if not pr or not pr.get("id") or not pr.get("headRefOid"):
        raise ValueError("GitHub could not find this pull request or its head.")
    return pr


def original_source(node, data):
    origin = next((v for v in (node.get("origin") or {}).get("nodes") or [] if v), {})
    commit = origin.get("originalCommit") or {}
    path = data["path"]
    if node.get("diffSide") != "RIGHT":
        raise ValueError("This line belongs to the old side. Open the original diff for its context.")
    if origin.get("path") != path or commit.get("oid") != data.get("originalRevision"):
        raise ValueError("The original comment location changed or is unavailable. Refresh the conversations.")
    revision = object_id(commit.get("oid"))
    entry = commit.get("file") or {}
    blob = entry.get("object") or {}
    if entry.get("path") != path or entry.get("mode") not in (0o100644, 0o100755):
        raise ValueError("The original commit has no regular file at that path. Open the original diff.")
    if blob.get("isBinary") or type(blob.get("byteSize")) is not int or blob["byteSize"] > MAX_SOURCE_BYTES:
        raise ValueError("This original source is binary, too large, or unavailable.")
    repo = (commit.get("repository") or {}).get("nameWithOwner")
    provider = ProviderTree("github", data["connection"], repo)
    text = provider.blob(provider.root, object_id(entry.get("oid")))
    text, _ = mask_no_log(path, readable(path, text))
    line = node.get("originalLine")
    start = node.get("originalStartLine") if node.get("startDiffSide") != "LEFT" else None
    line_count = text.replace("\r\n", "\n").replace("\r", "\n").count("\n") + 1
    if line is not None and (type(line) is not int or not 1 <= line <= line_count):
        raise ValueError("The original line is outside the verified file. Open the original diff.")
    if start is not None and (type(start) is not int or line is None or not 1 <= start <= line):
        raise ValueError("The original range is outside the verified file. Open the original diff.")
    return dict(path=path, revision=revision, text=text, line=line, startLine=start)


def list_threads(client, variables, after, revision):
    for size in (20, 5, 1):
        try:
            result = graphql(client, LIST, dict(variables, after=after, first=size))
            break
        except ResponseTooLarge:
            if size == 1:
                raise
    pr = pull_request(result)
    if after and revision != pr["headRefOid"]:
        raise ValueError("The pull request changed. Refresh the conversations before loading another page.")
    connection = pr.get("reviewThreads")
    if not isinstance(connection, dict):
        raise ValueError("GitHub did not return review thread state.")
    return dict(revision=pr["headRefOid"], total=connection.get("totalCount"), partial=bool(result.get("incompleteThreadDetails")),
                threads=[thread_info(t) for t in (connection.get("nodes") or []) if t],
                next=next_cursor(connection))


def thread_context(client, variables, thread, op, data, after):
    variables["thread"] = thread
    binding, fields = "", ""
    if op == "threadNotes":
        binding, fields = ", $after: String", "comments(first: 30, after: $after) { %s }" % MESSAGES
        variables["after"] = after
    elif op == "threadSource":
        path = data.get("path")
        if not isinstance(path, str) or not file_allowed(path):
            raise ValueError("This original source path is protected or invalid.")
        binding, fields = ", $path: String!", ORIGINAL_SOURCE
        variables["path"] = path
    result = graphql(client, CONTEXT % (binding, fields), variables)
    pr = pull_request(result)
    node = result.get("node") or {}
    if node.get("id") != thread or (node.get("pullRequest") or {}).get("id") != pr["id"]:
        raise ValueError("This conversation does not belong to the selected pull request.")
    return pr, node


def post_reply(client, thread, pr, node, data):
    if node.get("viewerCanReply") is not True:
        raise ValueError("Your GitHub account cannot reply to this conversation.")
    body = required_text(data.get("body"), "reply")
    query = """mutation StudioThreadReply($thread: ID!, $body: String!) {
      addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
        comment { id body author { login } pullRequest { id headRefOid } }
      }
    }"""
    response = graphql(client, query, dict(thread=thread, body=body))
    comment = (response.get("addPullRequestReviewThreadReply") or {}).get("comment") or {}
    parent = comment.get("pullRequest") or {}
    if not comment.get("id") or parent.get("id") != pr["id"]:
        raise ValueError("GitHub did not confirm the reply. Refresh the conversation before posting again.")
    return dict(note=note_record(comment), revision=parent.get("headRefOid"))


def change_state(client, thread, pr, node, desired):
    if type(desired) is not bool:
        raise ValueError("Choose whether to resolve or reopen the conversation.")
    if node.get("isResolved") is desired:
        return state_result(node, pr["headRefOid"])
    if node.get("viewerCanResolve" if desired else "viewerCanUnresolve") is not True:
        raise ValueError("Your GitHub account cannot change this conversation's state.")
    operation = "resolveReviewThread" if desired else "unresolveReviewThread"
    query = """mutation StudioThreadState($thread: ID!) {
      %s(input: {threadId: $thread}) { thread { id isResolved resolvedBy { login } viewerCanResolve viewerCanUnresolve viewerCanReply pullRequest { id headRefOid } } }
    }""" % operation
    updated = (graphql(client, query, {"thread": thread}).get(operation) or {}).get("thread") or {}
    parent = updated.get("pullRequest") or {}
    if updated.get("id") != thread or parent.get("id") != pr["id"] or updated.get("isResolved") is not desired:
        raise ValueError("GitHub did not confirm the requested state. Refresh the conversations.")
    return state_result(updated, parent.get("headRefOid"))


def github_threads(client, project, data):
    owner, repo = project.split("/")
    variables = dict(owner=owner, repo=repo, number=int(identifier(data["number"])))
    op = data["operation"]
    after = data.get("cursor")
    if after is not None:
        after = opaque(after, "page cursor")
    if op == "threads":
        return list_threads(client, variables, after, data.get("revision"))
    thread = opaque(data.get("thread"), "thread ID")
    pr, node = thread_context(client, variables, thread, op, data, after)
    if op == "threadSource":
        return original_source(node, data)
    if pr["headRefOid"] != data.get("revision"):
        raise ValueError("The pull request changed. Refresh its diff before updating the conversation.")
    if op == "threadNotes":
        connection = node.get("comments") or {}
        return dict(notes=notes(connection), next=next_cursor(connection))
    if op == "threadReply":
        return post_reply(client, thread, pr, node, data)
    if op == "threadState":
        return change_state(client, thread, pr, node, data.get("resolved"))
    raise ValueError("Unknown GitHub thread operation.")


def state_result(node, revision):
    return dict(resolved=node["isResolved"], resolver=(node.get("resolvedBy") or {}).get("login"),
                canResolve=node.get("viewerCanResolve") is True, canReopen=node.get("viewerCanUnresolve") is True,
                canReply=node.get("viewerCanReply") is True, revision=revision)
