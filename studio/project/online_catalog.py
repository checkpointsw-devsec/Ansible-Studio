"""Build an offline module catalog from the release documented by Ansible."""
import hashlib
from html.parser import HTMLParser
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from studio.project.catalog import MAX_ARCHIVE, archive_bundle

_DOCS = "docs.ansible.com"
_GALAXY = "galaxy.ansible.com"
_COLLECTION = r"[a-z][a-z0-9_]*"
_VERSION = r"[0-9]+(?:\.[0-9]+){1,3}(?:[-+][0-9A-Za-z.+-]+)?"
_INDEX = re.compile(rf"/(?:projects/)?ansible/(latest|devel|[0-9]+(?:\.[0-9]+)*)/collections/({_COLLECTION})/({_COLLECTION})/(?:index\.html)?")
_STORAGE = re.compile(r"ansible-galaxy-ng\.s3(?:\.dualstack)?(?:[.-][a-z0-9-]+)?\.amazonaws\.com")


def _allowed(url, host, artifact=False):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.port in (None, 443) and parsed.username is None
            and parsed.password is None and (parsed.hostname == host or artifact and _STORAGE.fullmatch(parsed.hostname or "")))


def _fetch(url, host, limit, *, artifact=False):
    if not _allowed(url, host, artifact):
        raise ValueError("Unexpected download location for the Ansible collection.")

    class Redirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not _allowed(newurl, host, artifact):
                raise ValueError("Ansible redirected this download to an unsupported host.")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    try:
        request = Request(url, headers={"User-Agent":"Playbook-Studio/1.0", "Accept-Encoding":"identity"})
        with build_opener(Redirect()).open(request, timeout=20) as response:
            if response.headers.get("Content-Length", "").isdigit() and int(response.headers["Content-Length"]) > limit:
                raise ValueError("The collection download exceeds the supported size.")
            data = response.read(limit + 1)
    except HTTPError as exc:
        raise ValueError(f"{host} returned HTTP {exc.code} for this collection release.") from None
    except (OSError, URLError):
        raise ValueError(f"Could not reach {host}. Try again or import a catalog JSON file.") from None
    if len(data) > limit:
        raise ValueError("The collection download exceeds the supported size.")
    return data


class _DocumentVersion(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paragraph = None
        self.version = None

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.paragraph = []

    def handle_data(self, data):
        if self.paragraph is not None:
            self.paragraph.append(data)

    def handle_endtag(self, tag):
        if tag == "p" and self.paragraph is not None:
            value = " ".join("".join(self.paragraph).split())
            match = re.fullmatch(rf"Collection version\s+({_VERSION})", value, re.I)
            if match:
                self.version = match[1]
            self.paragraph = None


def from_documentation(url):
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError("Enter an Ansible collection documentation URL.")
    url = url.strip()
    parsed = urlsplit(url)
    match = _INDEX.fullmatch(parsed.path)
    if not _allowed(url, _DOCS) or not match or parsed.query:
        raise ValueError("Enter an HTTPS collection index URL on docs.ansible.com, ending in namespace/collection/index.html.")
    series, namespace, collection = match.groups()
    name = f"{namespace}.{collection}"
    if name == "ansible.builtin":
        raise ValueError("ansible.builtin ships with ansible-core. Restore its bundled catalog or import its catalog JSON.")
    index_url = f"https://{_DOCS}/projects/ansible/{series}/collections/{namespace}/{collection}/index.html"
    parser = _DocumentVersion()
    parser.feed(_fetch(index_url, _DOCS, 4*1024*1024).decode("utf-8"))
    parser.close()
    if not parser.version:
        raise ValueError("The Ansible index did not identify a collection version. Import a catalog JSON file instead.")
    release = f"https://{_GALAXY}/api/v3/plugin/ansible/content/published/collections/index/{namespace}/{collection}/versions/{parser.version}/"
    record = json.loads(_fetch(release, _GALAXY, 8*1024*1024))
    if not isinstance(record, dict) or not isinstance(record.get("artifact"), dict):
        raise ValueError("Galaxy returned an invalid release record for this collection.")
    artifact = record["artifact"]
    checksum, size = artifact.get("sha256"), artifact.get("size")
    if (record.get("version") != parser.version or not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum)
            or type(size) is not int or not 0 < size <= MAX_ARCHIVE):
        raise ValueError("Galaxy did not provide a matching release and supported archive checksum and size.")
    payload = _fetch(record.get("download_url") or "", _GALAXY, size, artifact=True)
    if len(payload) != size or hashlib.sha256(payload).hexdigest() != checksum:
        raise ValueError("The Galaxy archive did not match its published size and SHA-256.")
    bundle = archive_bundle(payload)
    if bundle["id"] != name or bundle["version"] != parser.version:
        raise ValueError("The collection manifest does not match the documented release.")
    bundle["documentation"] = index_url
    return bundle
