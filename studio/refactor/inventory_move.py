"""Rewrite literal inventory entries in the project's Ansible configuration."""
import posixpath
import re


def config_move(text, old, new):
    lines, refs, blocked = [], [], []
    section = ""
    for number, line in enumerate(text.splitlines(keepends=True), 1):
        content = line.rstrip("\r\n")
        header = re.fullmatch(r"\s*\[([^]]+)\]\s*(?:[#;].*)?", content.lstrip("\ufeff"))
        if header:
            section = header[1].strip().lower()
        match = re.fullmatch(r"(\s*(?:inventory|hostfile)\s*=\s*)([^#;]*)(.*)", content, re.I)
        if section == "defaults" and match:
            def replace(part):
                raw = part[0]
                value = raw.strip()
                quote = value[:1] if len(value)>1 and value[0] in "\"'" and value[-1]==value[0] else ""
                target = value[1:-1] if quote else value
                if not target or posixpath.normpath(target) != old:
                    return raw
                if any(c in new for c in ",;#\"'$%"):
                    blocked.append({"path":"ansible.cfg","line":number,
                                    "reason":"Choose a path Ansible can represent literally in its inventory setting, or update the configuration first."})
                    return raw
                next_path = ("./" if target.startswith("./") else "") + new
                refs.append({"path":"ansible.cfg","line":number,"kind":"inventory","target":new,"before":old,"after":new})
                return raw[:len(raw)-len(raw.lstrip())] + quote + next_path + quote + raw[len(raw.rstrip()):]
            values = re.sub(r"[^,]+", replace, match[2])
            line = match[1] + values + match[3] + line[len(content):]
        lines.append(line)
    return "".join(lines), refs, blocked
