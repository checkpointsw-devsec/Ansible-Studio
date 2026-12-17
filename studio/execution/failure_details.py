"""Bounded, safe module diagnostics used by both Ansible and the AWX adapter."""
import json
import re


FAILURES = {"failed", "unreachable", "ignored", "async_failed", "item_on_failed"}
MESSAGE_LIMIT = 2000
STDERR_LIMIT = 4000
STDERR_LINES = 24
ITEM_LIMIT = 4
_WINDOW = 64000
_MARK = "[protected]"
_SENSITIVE = re.compile(
    r"password|passwd|passphrase|secret|token|api[_-]?key|private[_-]?key|access[_-]?key|"
    r"authorization|credential|(?:set[-_])?cookie|^headers?$|^environment$|^stdin$", re.I,
)
_FIELD = (r"[\w.-]*(?:password|passwd|passphrase|secret|token|api[_-]?key|private[_-]?key|access[_-]?key|"
          r"authorization|credential|cookie)[\w.-]*")
_ASSIGN = re.compile(r"(?i)(?<![\w.-])(?:--)?[\"']?(" + _FIELD + r")[\"']?\s*[:=]\s*")
_OPTION = re.compile(r"(?i)(?<!\w)--(" + _FIELD + r")\s+")
_MULTILINE = re.compile(r"(?im)(?<![\w.-])[\"']?" + _FIELD + r"[\"']?\s*[:=][ \t]*(?:[|>][+-]?[ \t]*$|[{\[][ \t]*$|$)")
_QUOTED_BLOCK = re.compile(
    r"(?im)(?<![\w.-])[\"']?" + _FIELD +
    r"""["']?[ \t]*[:=][ \t]*(?:"(?:\\[^\n]|[^"\\\n])*$|'(?:\\[^\n]|[^'\\\n])*$)"""
)
_ENCRYPTED = re.compile(r"-----(?:BEGIN|END) (?:[^\n]*PRIVATE KEY|PGP MESSAGE)|\$ANSIBLE_VAULT|!vault\b|ENC\[AES256_GCM,")
_AUTH = re.compile(r"(?i)\b(Bearer|Basic)\s+[^\s,;]+")
_CREDENTIAL_URL = re.compile(r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://)[^/\s@]+@")
_ACCESS_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|glpat-[\w-]{8,})\b")
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def enabled(value):
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "no", "off", "0", "none")
    return bool(value)


def protected_result(result, *envelopes):
    """Aggregated loop messages can repeat data from a censored child result."""
    stack = [result, *envelopes]
    seen = 0
    while stack:
        item = stack.pop()
        if not isinstance(item, dict):
            continue
        seen += 1
        if (seen > 10000 or "censored" in item or enabled(item.get("protected")) or
                enabled(item.get("_ansible_no_log")) or enabled(item.get("no_log"))):
            return True
        message = item.get("msg")
        if isinstance(message, str):
            notice = message[:500].lower()
            if "output has been hidden" in notice and "no_log" in notice:
                return True
        children = item.get("results")
        if isinstance(children, (list, tuple)):
            if len(children) + len(stack) + seen > 10000:
                return True
            stack.extend(children)
    return False


_WATCH_RESTRICTED = {"hostvars","vars","ansible_facts","environment","ansible_env","invocation",
            "module_args","stdout","stderr","stdout_lines","stderr_lines","exception","diff"}

_WATCH_CREDENTIAL = re.compile(r"(?:^|[_-])(?:pass|pwd|auth|oauth|keytab|vault|cookie)(?:[_-]|$)", re.I)
_PUBLIC_MAGIC = {"ansible_check_mode", "ansible_diff_mode", "ansible_run_tags", "ansible_skip_tags",
                 "ansible_version", "ansible_play_hosts", "ansible_play_hosts_all", "ansible_play_batch"}


def sensitive_watch_key(key):
    return bool(_SENSITIVE.search(key) or _WATCH_CREDENTIAL.search(key))


def hidden_watch(key):
    return (key in _WATCH_RESTRICTED or key.startswith("_") or sensitive_watch_key(key)
            or key.startswith("ansible_") and key not in _PUBLIC_MAGIC)

def watch_preview(value, cleaner, depth=0):
    if depth >= 3:
        return "…"
    if isinstance(value, dict):
        if protected_result(value):
            return "[protected]"
        out = {}
        for i, (key, child) in enumerate(value.items()):
            if i == 16:
                out["…"] = "More fields"
                break
            if isinstance(key, str):
                out[cleaner.excerpt(key,100,1)[0]] = "[protected]" if hidden_watch(key) else watch_preview(child,cleaner,depth+1)
        return out
    if isinstance(value, (tuple,list)):
        return [watch_preview(item,cleaner,depth+1) for item in value[:16]] + (["…"] if len(value)>16 else [])
    if isinstance(value, str):
        if "{{" in value or "{%" in value:
            return "[expression evaluated at execution]"
        return cleaner.excerpt(value, 500, 4)[0]
    if value is None or isinstance(value,(bool,int,float)):
        text = cleaner.excerpt(str(value), 500, 1)[0]
        return value if text == str(value) and (not isinstance(value,float) or abs(value) <= 1.7976931348623157e308) else text
    return "[runtime object]"


class Redactor:
    def __init__(self, *sources):
        self.literals = set()
        self.withhold = False
        self.visited = 0
        for source in sources:
            self._collect(source, False, 0)
        self.literals = sorted(self.literals, key=len, reverse=True)

    def _collect(self, value, sensitive, depth):
        if self.withhold or value is None:
            return
        self.visited += 1
        if self.visited > 10000 or depth > 12:
            self.withhold = True
        elif isinstance(value, dict):
            for key, child in value.items():
                if self.withhold:
                    break
                if not sensitive and key in ('stdout', 'stderr', 'stdout_lines', 'stderr_lines', 'module_stderr', 'exception', 'diff'):
                    continue
                self._collect(child, sensitive or bool(_SENSITIVE.search(str(key))), depth + 1)
        elif isinstance(value, (tuple, list)):
            for child in value:
                if self.withhold:
                    break
                self._collect(child, sensitive, depth + 1)
        elif sensitive and isinstance(value, (str, int, float)) and not isinstance(value, bool) and value != "":
            value = str(value)
            if len(value) > 16000 or len(self.literals) >= 100:
                self.withhold = True
                return
            self.literals.add(value)
            if value.lower().startswith(("bearer ", "basic ")):
                self.literals.add(value.split(" ", 1)[1])

    def line(self, text):
        text = _CONTROLS.sub("", _ANSI.sub("", text))
        for value in self.literals:
            if value:
                text = text.replace(value, _MARK)
        text = _CREDENTIAL_URL.sub(r"\1[protected]@", text)
        text = _AUTH.sub(r"\1 [protected]", text)
        text = _ACCESS_TOKEN.sub(_MARK, text)
        hit = _ASSIGN.search(text) or _OPTION.search(text)
        if hit:
            text = text[:hit.start()] + hit[1] + "=" + _MARK
        return text

    def source(self, text):
        """Keep source line breaks intact while masking known input and credential values."""
        if (self.withhold or _ENCRYPTED.search(text) or _MULTILINE.search(text) or _QUOTED_BLOCK.search(text)
                or any(("\n" in value or "\r" in value) and value in text for value in self.literals)):
            raise ValueError("This source contains protected values.")
        lines = []
        for line in text.splitlines(keepends=True):
            body = line.rstrip("\r\n")
            lines.append(self.line(body) + line[len(body):])
        return "".join(lines)

    def _message(self, value, depth=0, budget=None):
        if budget is None:
            budget = [160]
        if depth > 4 or budget[0] <= 0:
            return "…"
        budget[0] -= 1
        if isinstance(value, dict):
            result = {}
            for i, (key, item) in enumerate(value.items()):
                if i == 30 or budget[0] <= 0:
                    result["…"] = "…"
                    break
                label = self.line(str(key)[:180])
                result[label] = _MARK if _SENSITIVE.search(str(key)) else self._message(item, depth + 1, budget)
            return result
        if isinstance(value, (list, tuple)):
            return [self._message(item, depth + 1, budget) for item in value[:30] if budget[0] > 0]
        if isinstance(value, str):
            return self.excerpt(value, 1200, 8)[0]
        return value if isinstance(value, (bool, float, int)) or value is None else ""

    def excerpt(self, value, limit=MESSAGE_LIMIT, lines=12, tail=False):
        if value is None:
            return "", False
        if not isinstance(value, str):
            if self.withhold:
                return _MARK, False
            safe = json.dumps(self._message(value), ensure_ascii=False)
            return safe[:limit], len(safe) > limit
        if not value:
            return "", False
        if "\x1b" in value:
            value = _ANSI.sub("", value)
        if "\r" in value:
            value = value.replace("\r\n", "\n").replace("\r", "\n")
        if self.withhold or _ENCRYPTED.search(value) or _MULTILINE.search(value) or _QUOTED_BLOCK.search(value):
            return _MARK, False
        for secret in self.literals:
            if secret and ("\n" in secret or "\r" in secret):
                value = value.replace(secret, _MARK)
        clipped = len(value) > _WINDOW
        if clipped:
            if tail:
                cut = value.find("\n", len(value) - _WINDOW)
                if cut < 0:
                    return "[Oversized output line omitted]", True
                value = value[cut + 1:]
            else:
                value = value[:_WINDOW]
        original = value.splitlines()
        clipped |= len(original) > lines
        kept = original[-lines:] if tail else original[:lines]
        result = "\n".join(self.line(s) for s in kept)
        if len(result) > limit:
            clipped = True
            result = result[-limit:] if tail else result[:limit]
        return result, bool(clipped)


def return_code(value):
    if isinstance(value, int) and not isinstance(value, bool) and -(2**31) <= value < 2**32:
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,10}", value):
        return return_code(int(value))
    return None


def fields(result, cleaner, message_limit=MESSAGE_LIMIT, stderr_limit=STDERR_LIMIT):
    details = {}
    message, cut = cleaner.excerpt(result.get("msg"), message_limit)
    if message:
        details["message"] = message
        if cut:
            details["messageTruncated"] = True
    rc = return_code(result.get("rc"))
    if rc is not None:
        details["rc"] = rc
    stderr = result.get("stderr") or result.get("module_stderr")
    if not isinstance(stderr, str):
        parts = result.get("stderr_lines")
        if isinstance(parts, (list, tuple)):
            # Inspect the complete input for multiline secrets before extracting its tail.
            if len(parts) > 20000 or sum(len(s) + 1 for s in parts if isinstance(s, str)) > 2 * 1024 * 1024:
                details.update(stderr="[Oversized output omitted]", stderrTruncated=True)
            else:
                stderr = "\n".join(s for s in parts if isinstance(s, str))
    if isinstance(stderr, str):
        excerpt, cut = cleaner.excerpt(stderr, stderr_limit, STDERR_LINES, tail=True)
        if excerpt:
            details["stderr"] = excerpt
            if cut:
                details["stderrTruncated"] = True
    return details


def stored_failure(value, cleaner):
    """Whitelist the fields crossing from an isolated runtime into job history."""
    def skim(row, msg_limit, stderr_limit):
        data = {"msg": row.get("message"), "stderr": row.get("stderr"), "rc": row.get("rc")}
        safe = fields(data, cleaner, msg_limit, stderr_limit)
        for key in ("message", "stderr"):
            mark = key + "Truncated"
            if key in safe and row.get(mark) is True:
                safe[mark] = True
        return safe

    if not isinstance(value, dict):
        return {}
    result = skim(value, MESSAGE_LIMIT, STDERR_LIMIT)
    items = value.get("items")
    if isinstance(items, list):
        examples = [dict(index=item["index"], **skim(item, 600, 800)) for item in items[:ITEM_LIMIT]
                    if isinstance(item, dict) and type(item.get("index")) is int and item["index"] >= 1]
        if examples:
            count = return_code(value.get("failedItems")) or len(examples)
            result.update(items=examples, failedItems=max(count, len(examples)))
    return result


def failure_details(result, cleaner):
    if not isinstance(result, dict) or protected_result(result):
        return {}
    details = fields(result, cleaner)
    children = result.get("results")
    if isinstance(children, (list, tuple)):
        count, examples = 0, []
        for i, child in enumerate(children, 1):
            if not isinstance(child, dict) or not any(enabled(child.get(key)) for key in ("failed", "unreachable")):
                continue
            count += 1
            if len(examples) < ITEM_LIMIT:
                examples.append(dict(index=i, **fields(child, cleaner, 600, 800)))
        if count:
            details.update(items=examples, failedItems=count)
    return details
