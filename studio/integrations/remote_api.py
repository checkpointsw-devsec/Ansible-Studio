"""Authenticated requests to a service the user selected in Project tools."""

import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def service_base(value):
    if not isinstance(value, str) or re.search(r"[\\\x00-\x1f]", value):
        raise ValueError("Enter a service URL.")
    parts = urlsplit(value.strip())
    if (
        not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or not (
            parts.scheme == "https"
            or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"))
        )
    ):
        raise ValueError("Enter an HTTPS service URL, or HTTP on localhost.")
    return value.strip().rstrip("/")


def repository_key(value):
    if not isinstance(value, str):
        return ""
    scp = re.fullmatch(r"(?:[^/@]+@)?([A-Za-z0-9._-]+):([^/].+)", value)
    if scp and "://" not in value:
        host, path = scp.groups()
    else:
        try:
            u = urlsplit(value)
            host, path, port = u.hostname, u.path, u.port
        except ValueError:
            return ""
        if host and ":" in host:
            host = "[" + host + "]"
        if host and port and port != {"https":443, "http":80, "ssh":22, "git":9418}.get(u.scheme):
            host += ":" + str(port)
    return (host.lower() + "/" + path.strip("/").removesuffix(".git")) if host and path else ""


def repository_web(value, identity):
    if not value or not identity:
        return ""
    try:
        url = service_base(value).removesuffix(".git")
        return url if repository_key(url) == identity else ""
    except ValueError:
        return ""


def review_repository(clone_url, browser_url, ssh_url):
    identity = repository_key(clone_url) or repository_key(browser_url) or repository_key(ssh_url)
    aliases = sorted({repository_key(url) for url in (clone_url, browser_url, ssh_url)} - {"", identity})
    return dict(repository=identity, web=repository_web(browser_url or clone_url, identity), aliases=aliases)


def required_text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 50000:
        raise ValueError("Enter a valid " + label + ".")
    return value.strip()


def repository(value):
    name = required_text(value, "repository")
    parts = name.split("/")
    if len(parts) < 2 or any(p in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", p) for p in parts):
        raise ValueError("Enter the repository namespace and project name.")
    return name


class ResponseTooLarge(ValueError):
    """The provider response exceeded the transport's JSON size limit."""


class ServiceError(ValueError):
    def __init__(self, status, detail):
        super().__init__(f"Service returned HTTP {status}. Please {detail}.")
        self.status = status


def identifier(value):
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdigit() or int(value) < 1:
        raise ValueError("Choose a valid numeric identifier.")
    return str(int(value))


class Remote:
    def __init__(self, connection, service):
        self.base = service_base(connection.get("base", ""))
        token = connection.get("token", "")
        if not isinstance(token, str) or "\n" in token or "\r" in token:
            raise ValueError("Enter a valid access token.")
        self.headers = {"Accept": "application/json", "User-Agent": "Playbook-Studio"}
        if token:
            if service == "gitlab":
                self.headers["PRIVATE-TOKEN"] = token
            else:
                self.headers["Authorization"] = "Bearer " + token
        self.opener = build_opener(NoRedirect())

    def request(self, path, method="GET", body=None, query=None, raw=False):
        target = self.base + "/" + path.lstrip("/")
        if query:
            target += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        headers = self.headers.copy()
        if path.strip("/") == "api/graphql" and "PRIVATE-TOKEN" in headers:
            headers["Authorization"] = "Bearer " + headers.pop("PRIVATE-TOKEN")
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if raw:
            headers["Range"] = "bytes=-120000"
        request = Request(target, data=payload, method=method, headers=headers)
        try:
            with self.opener.open(request, timeout=20) as response:
                if raw:
                    content = response.read(120001)
                    return {
                        "text": content[:120000].decode("utf-8", "replace"),
                        "truncated": len(content) > 120000 or response.status == 206,
                    }
                raw = response.read(5 * 1024 * 1024 + 1)
                if len(raw) > 5 * 1024 * 1024:
                    raise ResponseTooLarge("Service response exceeds 5 MB. Narrow the request.")
                return json.loads(raw) if raw else {}
        except HTTPError as exc:
            exc.close()
            detail = {
                401: "check the access token",
                403: "check your permissions",
                404: "resource not found",
                409: "the remote revision changed",
                422: "check the requested fields",
            }.get(exc.code, "check the service and inputs")
            raise ServiceError(exc.code, detail) from None
        except (URLError, TimeoutError):
            raise ValueError(
                "Could not reach the service. Check the URL, certificate, and network access."
            ) from None


def items(page, fields):
    return [{k: v.get(k) for k in fields} for v in page.get("results", [])]
