"""Version-controlled regression inputs with one Ansible entry point for Studio and CI."""

from difflib import unified_diff
from hashlib import sha256
import json
import posixpath
import re
import shlex

import yaml

from studio.project.documents import _dump, _load
from studio.project.project_data import _check_path, _validated
from studio.refactor.rename_files import _current, _read, commit_files, coverage_script
from studio.project.source_workspace import parsed_source, read_source, source_name

_ROOT = "tests/studio"
_MARKER = "STUDIO_ASSERT "
_SLUG = re.compile(r"[a-z][a-z0-9_-]{0,62}")


def case_paths(name):
    if not isinstance(name, str) or not _SLUG.fullmatch(name):
        raise ValueError("Use lowercase letters, digits, underscores or hyphens for the case name.")
    base = _ROOT + "/" + name
    return dict(
        playbook=base + "/verify.yml", inventory=base + "/inventory.yml", vars_file=base + "/vars.yml"
    )


def saved_cases(root):
    folder = _check_path(root, _ROOT)
    if not folder.is_dir():
        return []
    return sorted(
        p.name
        for p in folder.iterdir()
        if _SLUG.fullmatch(p.name)
        and p.is_dir()
        and not p.is_symlink()
        and p.resolve() == p
        and all(_check_path(root, n).is_file() for n in case_paths(p.name).values())
    )


def runner_name(paths):
    return posixpath.join(posixpath.dirname(paths["playbook"]), "callback_plugins/studio_coverage.py")


def cli_command(paths):
    return shlex.join(["python3", runner_name(paths)])


def case_info(root, name):
    paths = case_paths(name)
    portable = _check_path(root, runner_name(paths)).is_file()
    return dict(name=name, portable=portable, command=cli_command(paths) if portable else "", **paths)


def _legacy_command(paths):
    return shlex.join(
        [
            "ansible-playbook",
            "-i",
            paths["inventory"],
            "--extra-vars",
            "@" + paths["vars_file"],
            "--",
            paths["playbook"],
        ]
    )


def dump(value):
    return yaml.safe_dump(value, sort_keys=False, allow_unicode=True, width=120)


def _hosts(group):
    if not isinstance(group, dict):
        return set()
    result = set(group.get("hosts") or {})
    for child in (group.get("children") or {}).values():
        result.update(_hosts(child))
    return result


def _gitlab(root, name, setup, command):
    target = ".gitlab-ci.yml"
    try:
        original = _read(_check_path(root, target))
    except FileNotFoundError:
        original = None
    existing = _load(original or "") or {}
    if not isinstance(existing, dict):
        raise ValueError("The GitLab CI configuration must be a YAML mapping.")
    job = "studio-" + name
    if job in existing:
        raise FileExistsError("That GitLab job already exists.")
    stages = existing.get("stages", ["test"])
    if not isinstance(stages, list) or not stages or not all(isinstance(s, str) for s in stages):
        raise ValueError("Choose a literal stage for this project's GitLab pipeline in its configuration.")
    stage = "test" if "test" in stages else next((s for s in stages if not s.startswith(".")), "test")
    content = dump(
        {
            job: {
                "stage": stage,
                "image": "python:3.12",
                "before_script": setup,
                "script": [command],
                "rules": [
                    {"if": '$CI_PIPELINE_SOURCE == "merge_request_event"'},
                    {"if": "$CI_COMMIT_BRANCH"},
                ],
            }
        }
    )
    if original:
        # Keep existing jobs, comments and pipeline settings byte-for-byte, including YAML end markers.
        end = re.search(r"(?m)^\.\.\.[ \t]*(?:#[^\n]*)?(?:\r?\n|\Z)", original)
        at = end.start() if end else len(original)
        nl = "\r\n" if "\r\n" in original else "\n"
        content = original[:at] + nl + content.replace("\n", nl) + original[at:]
    return target, original, content


def _github(name, paths, setup, command):
    entry = paths["playbook"]
    log = '"$RUNNER_TEMP/studio-case.log"'
    annotation = (
        f"if grep -Fq '{_MARKER}{entry}' {log}; then\n"
        f"  line=$(grep -n -m1 'name: Studio assertion$' {entry} | cut -d: -f1)\n"
        f'  echo "::error file={entry},line=$line::Studio assertion failed"\nfi'
    )
    workflow = {
        "name": "Studio · " + name,
        "on": {"pull_request": {}, "push": {}, "workflow_dispatch": {}},
        "permissions": {"contents": "read"},
        "jobs": {
            "regression": {
                "runs-on": "ubuntu-latest",
                "steps": [
                    {
                        "uses": "actions/checkout@v4",
                        "with": {
                            "ref": "$" + "{{ github.event.pull_request.head.sha || github.sha }}",
                            "persist-credentials": False,
                        },
                    },
                    {"uses": "actions/setup-python@v5", "with": {"python-version": "3.12"}},
                    {"name": "Install Ansible dependencies", "run": "\n".join(setup)},
                    {
                        "name": "Run regression case",
                        "shell": "bash",
                        "run": f"set -o pipefail\n{command} 2>&1 | tee {log}",
                    },
                    {
                        "name": "Locate failed assertion",
                        "if": "failure()",
                        "shell": "bash",
                        "run": annotation,
                    },
                ],
            }
        },
    }
    return ".github/workflows/studio-" + name + ".yml", dump(workflow)


def propose(root, data, *, save=False):
    name = data["name"]
    paths = case_paths(name)
    entry = source_name(data["entry"])
    document = parsed_source(entry, read_source(root, entry)["text"])
    if (
        entry == paths["playbook"]
        or not isinstance(document, list)
        or not document
        or not all(
            isinstance(p, dict)
            and any(k in p for k in ("hosts", "import_playbook", "ansible.builtin.import_playbook"))
            for p in document
        )
    ):
        raise ValueError("Choose a saved entry playbook.")
    inventory = data["inventoryText"]
    inv = _validated(parsed_source(paths["inventory"], inventory), "inventory")
    if not any(_hosts(group) for group in inv.values()):
        raise ValueError("The test inventory must define at least one host.")
    extra = data.get("extra", {})
    if not isinstance(extra, dict):
        raise ValueError("Input variables must be a JSON object.")
    condition = data["assertion"]
    if not isinstance(condition, str) or not condition.strip():
        raise ValueError("Enter the condition that must pass.")
    targets = data.get("providers", [])
    if not isinstance(targets, list) or set(targets) - {"github", "gitlab"}:
        raise ValueError("Select GitHub Actions or GitLab CI.")
    if targets and not (root / ".git").exists() and any((p / ".git").exists() for p in root.parents):
        raise ValueError("Open the checkout root to generate a pipeline that the Git provider can discover.")
    dependency = "ansible-core"
    version = data.get("version", "").strip()
    if version:
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}(?:(?:a|b|rc)[0-9]+)?", version):
            raise ValueError("Enter a numeric Ansible Core version such as 2.19.0.")
        dependency += "==" + version
    setup = ["python -m pip install " + dependency]
    for req in ("collections/requirements.yml", "requirements.yml", "roles/requirements.yml"):
        if _check_path(root, req).is_file():
            setup.append(
                (
                    "ansible-galaxy role install -r "
                    if req.startswith("roles/")
                    else "ansible-galaxy install -r "
                )
                + req
            )
    verify = [
        {"import_playbook": posixpath.relpath(entry, posixpath.dirname(paths["playbook"]))},
        {
            "name": "Verify " + name,
            "hosts": "all",
            "gather_facts": False,
            "tasks": [
                {
                    "name": "Studio assertion",
                    "ansible.builtin.assert": {
                        "that": [condition.strip()],
                        "fail_msg": _MARKER + paths["playbook"],
                    },
                }
            ],
        },
    ]
    changes = {
        paths["playbook"]: dump(verify),
        paths["vars_file"]: dump(extra),
        paths["inventory"]: inventory,
        runner_name(paths): coverage_script(),
    }
    originals = dict.fromkeys(changes)
    command = cli_command(paths)
    if "github" in targets:
        target, content = _github(name, paths, setup, command)
        originals[target] = None
        changes[target] = content
    if "gitlab" in targets:
        target, original, content = _gitlab(root, name, setup, command)
        originals[target] = original
        changes[target] = content
    return _review(root, data, paths, changes, originals, save)


def upgrade(root, data, *, save=False):
    name = data["name"]
    paths = case_paths(name)
    if name not in saved_cases(root):
        raise ValueError("Choose a saved regression case.")
    script = runner_name(paths)
    changes, originals = {script: coverage_script()}, {script: None}
    old, new = _legacy_command(paths), cli_command(paths)
    warnings = []
    for target in (".gitlab-ci.yml", ".github/workflows/studio-" + name + ".yml"):
        try:
            file = _check_path(root, target)
            if not file.is_file():
                continue
            original = _read(file)
            config = _load(original)
        except (ValueError, OSError):
            warnings.append(f"Could not inspect {target}. Review its case command separately.")
            continue
        if not isinstance(config, dict):
            warnings.append(f"{target} needs manual review before changing its case command.")
            continue
        changed = False
        if target == ".gitlab-ci.yml":
            job = config.get("studio-" + name)
            steps = job.get("script") if isinstance(job, dict) else None
            if isinstance(steps, list) and old in steps:
                steps[steps.index(old)] = new
                changed = True
        else:
            jobs = config.get("jobs") or {}
            job = jobs.get("regression") if isinstance(jobs, dict) else None
            for step in (job.get("steps") or []) if isinstance(job, dict) else []:
                if isinstance(step, dict) and step.get("name") == "Run regression case" and old in str(step.get("run", "")):
                    step["run"] = step["run"].replace(old, new, 1)
                    changed = True
        if changed:
            # Preserve the surrounding pipeline verbatim when YAML wrapped the generated shell command.
            command_text = r"\s+".join(re.escape(word) for word in old.split())
            updated, count = re.subn(command_text, new, original, count=2)
            if count != 1 or _load(updated) != config:
                updated = _dump(config, original)
            changes[target], originals[target] = updated, original
        elif (target.startswith(".github/") or isinstance(job, dict)) and new not in original:
            warnings.append(f"{target} uses a custom case command. Review it against the portable command shown here.")
    result = _review(root, data, paths, changes, originals, save)
    result["warnings"] = warnings
    return result


def _review(root, data, paths, changes, originals, save):
    for target, content in changes.items():
        _current(root, target, originals[target])
        parsed_source(target, content)
    revision = sha256(json.dumps([changes, originals], sort_keys=True).encode()).hexdigest()
    if save:
        if revision != data.get("revision"):
            raise FileExistsError("The case or CI configuration changed. Preview it again.")
        commit_files(root, changes, originals, ci=True)
    return dict(
        paths=paths,
        command=cli_command(paths),
        revision=revision,
        diffs={
            n: "".join(
                unified_diff(
                    (originals[n] or "").splitlines(keepends=True),
                    text.splitlines(keepends=True),
                    "saved/" + n,
                    "case/" + n,
                )
            )[:120000]
            for n, text in changes.items()
        },
    )


def assertion_locations(text):
    return list(
        dict.fromkeys(re.findall(r"STUDIO_ASSERT (tests/studio/[a-z][a-z0-9_-]{0,62}/verify\.yml)\b", text))
    )
