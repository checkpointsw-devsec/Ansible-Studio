"""Compare host task outcomes from a recorded local run and one AWX job."""

from collections import Counter, defaultdict
from difflib import SequenceMatcher
from math import gcd
import re

from studio.execution.failure_details import Redactor, enabled, protected_result, return_code
from studio.execution.runtime_jobs import get_job
from studio.integrations.awx_tools import task_location
from studio.integrations.remote_api import Remote, ResponseTooLarge, ServiceError, identifier


_OUTCOMES = {"ok","changed","failed","ignored","skipped","unreachable"}
_FINISHED = {"successful","failed","cancelled","canceled","error","no targets","skipped"}
_PAGE_SIZE = 200
_MAX_PAGES = 25


def _remote_event(raw, headers):
    event = str(raw.get("event", ""))
    if not event.startswith("runner_on_"):
        return None
    outcome = event[len("runner_on_"):]
    outcome = {"async_failed":"failed", "async_ok":"ok"}.get(outcome,outcome)
    if outcome not in _OUTCOMES:
        return None
    data = raw.get("event_data") or {}
    res = data.get("res") or {}
    if not isinstance(res, dict):
        res = {}
    hidden = protected_result(res,data,raw)
    if not hidden:
        cleaner = Redactor(headers, res, data.get("task_args"))
    changed = raw.get("changed", res.get("changed"))
    if outcome == "ok" and enabled(changed):
        outcome = "changed"
    if outcome == "failed" and enabled(data.get("ignore_errors")):
        outcome = "ignored"
    path, line = task_location(data.get("task_path"))
    rc=return_code(res.get("rc")) if not hidden else None
    message=cleaner.excerpt(res.get("msg"),500,3)[0] if not hidden and outcome in ("failed","ignored","unreachable") and res.get("msg") else ""
    return dict(host=str(raw.get("host_name") or data.get("host") or ""),play="" if hidden else cleaner.excerpt(data.get("play") or "",300,2)[0],
                task="Protected task" if hidden else cleaner.excerpt(data.get("task") or raw.get("task") or "",500,2)[0],
                path=path,line=line,protected=hidden,outcome=outcome,rc=rc,failureMessage=message,unknownChanged=outcome=="ok" and changed is None,
                eventId=raw.get("id"), order=raw.get("counter") if isinstance(raw.get("counter"),int) else 0)


def _stream(rows):
    by_host=defaultdict(list)
    for position,event in enumerate(rows):
        if event.get("outcome") in _OUTCOMES:
            by_host[event.get("host") or ""].append((position,event))
    return by_host


def _task_name(event):
    """Align the role-qualified display name in a callback with AWX's plain task name."""
    name = event.get("task") or ""
    prefix, separator, task = name.partition(" : ")
    if separator:
        parts = (event.get("repoPath") or event.get("path") or "").split("/")
        for index, part in enumerate(parts[:-1]):
            if part == "roles" and prefix.rsplit(".", 1)[-1] == parts[index + 1]:
                return task
    return name


def differences(local, remote, *, partial_local=False, partial_remote=False, lost_prefix=False):
    a,b=_stream(local),_stream(remote)
    rows=[]
    compatible=0
    unknown_local={_task_name(e) for _,e in a.get("",[])}
    unknown_remote={_task_name(e) for _,e in b.get("",[])}
    def add(kind,left,right,position,uncertain=False):
        rows.append(dict(kind=kind,local=left,awx=right,position=position,uncertain=uncertain))
    for host in sorted(a.keys() | b.keys()):
        left,right=a[host],b[host]
        paths, plays = defaultdict(set), defaultdict(set)
        incomplete_names = set()
        missing_plays = set()
        for _, event in left + right:
            name = _task_name(event)
            path = event.get("repoPath") or event.get("path") or ""
            if path:
                paths[name].add(path)
            else:
                incomplete_names.add(name)
            if event.get("play"):
                plays[path,name].add(event["play"])
            else:
                missing_plays.add((path, name))

        def ambiguous(event):
            name = _task_name(event)
            path = event.get("repoPath") or event.get("path") or ""
            return (name in incomplete_names and len(paths[name]) > 1 or
                    (path, name) in missing_plays and len(plays[path, name]) > 1)

        def identities(items):
            result, seen = [], Counter()
            for _, e in items:
                path, name = e.get("repoPath") or e.get("path") or "", _task_name(e)
                if not path and len(paths[name]) == 1:
                    path = next(iter(paths[name]))
                play = e.get("play","") if len(plays[path,name]) > 1 and (path,name) not in missing_plays else ""
                key = (play,path,"",e["line"]) if not name or e.get("protected") else (play,path,name,0)
                seen[key] += 1
                result.append((*key, seen[key]))
            return result
        keys_a,keys_b=identities(left),identities(right)
        loc_a={key:index for index,key in enumerate(keys_a)}
        loc_b={key:index for index,key in enumerate(keys_b)}
        repetitions=Counter(key[:-1] for key in keys_b)
        matcher=SequenceMatcher(None,keys_a,keys_b,autojunk=False)
        for tag,i,j,k,l in matcher.get_opcodes():
            if tag=="equal":
                for offset,((pos,x),(_,y)) in enumerate(zip(left[i:j],right[k:l])):
                    if not host or lost_prefix and repetitions[keys_b[k+offset][:-1]]>1:
                        add("Occurrence or host unverified",x,y,(pos,1,0),True)
                    elif ambiguous(x) or ambiguous(y):
                        add("Task source or play unverified",x,y,(pos,1,0),True)
                    elif y.get("unknownChanged") and x["outcome"] in ("ok","changed"):
                        add("Change status unavailable",x,y,(pos,1,0),True)
                    elif (x.get("protected") or y.get("protected")) and not (x.get("path") and y.get("path")):
                        add("Protected task location unavailable",x,y,(pos,1,0),True)
                    elif x["outcome"]!=y["outcome"]:
                        add("Different outcome",x,y,(pos,1,0))
                    elif (x.get("rc") is not None and y.get("rc") is not None and x["rc"]!=y["rc"]
                          or x.get("failureMessage") and y.get("failureMessage") and x["failureMessage"]!=y["failureMessage"]):
                        add("Different failure detail",x,y,(pos,1,0))
                    else:
                        compatible+=1
                continue
            if tag == "replace" and j-i == l-k == 1 and keys_a[i] not in loc_b and keys_b[k] not in loc_a:
                pos,x=left[i]; _,y=right[k]
                if (x.get("repoPath") or x.get("path")) == y.get("path") and y.get("path") and x["line"] == y["line"] and x.get("task") != y.get("task"):
                    add("Different task at the same line",x,y,(pos,1,0),not host or lost_prefix)
                    continue
            before=left[i][0] if i<len(left) else left[-1][0]+1 if left else len(local)
            for index in range(i,j):
                pos,x=left[index]
                other=loc_b.get(keys_a[index])
                if other is not None:
                    _,y=right[other]
                    anchor=left[min(index,other)][0]
                    add("Different task order",dict(x,hostPosition=index+1),dict(y,hostPosition=other+1),
                        (anchor,0,0),not host or lost_prefix)
                else:
                    add("Only observed locally",x,None,(pos,1,0),partial_remote or ambiguous(x) or not host or _task_name(x) in unknown_remote)
            for index in range(k,l):
                _,y=right[index]
                if keys_b[index] not in loc_a:
                    add("Only observed in AWX",None,y,(before,0,y.get("order") or index),partial_local or ambiguous(y) or not host or _task_name(y) in unknown_local)
    rows.sort(key=lambda r:r["position"])
    for row in rows:
        row.pop("position")
    return rows,compatible


def _local(job):
    snapshot=job.snapshot()
    if job.kind!="playbook":
        raise ValueError("Choose a local playbook run or check.")
    all_events=snapshot["events"]
    archive=job.sources
    rows=[]
    for event in all_events:
        if event.get("outcome") not in _OUTCOMES:
            continue
        row={key:event.get(key) for key in ("host","play","task","path","line","outcome","protected","eventId","sourceRevisions","sourceStatus")}
        row.update(task=row["task"] or "", path=row["path"] or "", line=row["line"] or 1)
        if archive and getattr(archive,"repo_prefix","") and row["path"]:
            row["repoPath"] = archive.repo_prefix + row["path"]
        if row["protected"]:
            row.update(task="Protected task",play="")
        else:
            failure=event.get("failure") or {}
            row.update(rc=return_code(failure.get("rc",event.get("rc"))),failureMessage=str(failure.get("message") or "")[:500])
        rows.append(row)
    retained=bool(all_events and (all_events[0].get("eventId") or 1)>1)
    reason="Earlier local events are outside the retained history." if retained else ""
    if not reason and snapshot["status"]=="running":
        reason="The local run is still in progress."
    if not reason and not rows and snapshot["status"] in ("failed","error","cancelled") and not snapshot.get("coverage"):
        reason="The local run ended before recording host task outcomes."
    return dict(id=job.id,entry=archive.entry if archive else (job.inputs or {}).get("playbook",""),
                status=snapshot["status"],revision=archive.head if archive else "",dirty=getattr(archive,"dirty",None),
                inventory=(snapshot.get("inventory") or {}).get("label"),inventoryRevision=(snapshot.get("inventory") or {}).get("revision"),
                environment="WSL (default distribution)" if job.runtime=="wsl" else "Native control node",
                mode=(job.inputs or {}).get("mode"),core=snapshot.get("runtimeInfo",{}).get("core"),
                partial=bool(reason),retained=retained,reason=reason), rows


def _asset(client, job, key, route, label):
    info = dict((job.get("summary_fields") or {}).get(key) or {})
    ident = job.get(key) or info.get("id")
    source = "job record"
    if (str(ident).isascii() and str(ident).isdigit() and int(ident)>0
            and (not info.get("name") or key == "execution_environment" and not info.get("image"))):
        try:
            asset = client.request(f"api/v2/{route}/{identifier(ident)}/")
            if str(asset.get("id")) != str(ident):
                raise ValueError(f"AWX returned a different {label.lower()}.")
            if asset.get("name") and not info.get("name"):
                info["name"] = asset["name"]
            if asset.get("image") and not info.get("image"):
                info["image"] = asset["image"]
                source = "current configuration"
        except ServiceError as exc:
            if exc.status not in (403,404):
                raise
    return dict(name=info.get("name") or (label+" #"+str(ident) if ident else ""),
                image=info.get("image") or "",source=source)


def read_awx(client, key, records, pages):
    job=client.request(f"api/v2/jobs/{key}/")
    if identifier(job.get("id")) != key:
        raise ValueError("AWX returned a different job.")
    record=records.observe(client.base,job) if records else None
    rows, seen, incomplete, reason=[],set(),False,""
    received=0; more=False
    headers=getattr(client,"headers",{})
    page, size, read, oversized = 1, _PAGE_SIZE, 0, 0
    while read < pages:
        try:
            batch=client.request(f"api/v2/jobs/{key}/job_events/",query={
                "page":page,"page_size":size,"order_by":"counter","event__startswith":"runner_on_"})
        except ResponseTooLarge:
            if size > 1:
                smaller = max(1, size // 4)
                size = gcd(received, smaller) if received else smaller
                page = received // size + 1
                continue
            oversized += 1
            received += 1
            read += 1
            page += 1
            more = read == pages and pages < _MAX_PAGES
            continue
        except ServiceError as exc:
            if exc.status not in (403,404):
                raise
            incomplete,reason=True,"AWX events are unavailable to this account."
            break
        batch_rows=batch.get("results") or []
        received += len(batch_rows)
        read += 1
        for raw in batch_rows:
            if raw.get("job") is not None and str(raw["job"]) != key:
                raise ValueError("AWX returned an event belonging to another job.")
            ident=raw.get("id") or raw.get("counter")
            if ident is not None and ident in seen:
                continue
            if ident is not None:
                seen.add(ident)
            event=_remote_event(raw,headers)
            if event:
                rows.append(event)
        if not batch.get("next"):
            if isinstance(batch.get("count"),int) and received < batch["count"]:
                incomplete,reason=True,"The controller returned fewer events than its reported count."
            break
        if read==pages:
            incomplete=True; more=pages<_MAX_PAGES
            reason="More AWX event pages are available." if more else f"Comparison covers the first {received} AWX events."
        page += 1
    if oversized:
        incomplete = True
        reason = (reason + " " if reason else "") + f"{oversized} AWX event(s) exceeded the response-size limit."
    if rows and all(e["order"] for e in rows):
        rows.sort(key=lambda e:e["order"])
    env=_asset(client,job,"execution_environment","execution_environments","Execution environment")
    inv=_asset(client,job,"inventory","inventories","Inventory")
    live=job.get("status") not in _FINISHED
    if job.get("event_processing_finished") is False:
        incomplete=True;reason=reason or "AWX is still processing job events."
    core=str(job.get("ansible_version") or "")
    core=core if re.fullmatch(r"[0-9][\w.+-]{1,59}",core) else ""
    revision=str((record or {}).get("actual") or job.get("scm_revision") or "")
    revision=revision.lower() if re.fullmatch(r"[a-fA-F0-9]{7,64}",revision) else ""
    return dict(id=job.get("id"),entry=job.get("playbook") or "",status=job.get("status"),revision=revision,
                intended=((record or {}).get("review") or {}).get("revision"),inventory=inv["name"],
                environment=env["name"],image=env["image"],imageSource=env["source"],core=core,
                mode=job.get("job_type"),partial=incomplete or live,reason=reason or ("AWX is still running." if live else ""),
                more=more,reviewRun=record),rows


def compare_job(project,data,records=None,client=None):
    key=identifier(data.get("id"))
    local, a=_local(get_job(project,data.get("local")))
    pages=max(1,min(int(data.get("pages",3)),_MAX_PAGES))
    remote,b=read_awx(client or Remote(data.get("connection",{}),"awx"),key,records,pages)
    rows,same=differences(a,b,partial_local=local["partial"],partial_remote=remote["partial"],lost_prefix=local["retained"])
    verified=[r for r in rows if not r["uncertain"]]
    complete=not local["partial"] and not remote["partial"]
    state="different" if verified else "incomplete" if not complete or rows or not a and not b else "same"
    totals=Counter(r["kind"] for r in rows)
    host_outcomes={}
    for side,events in (("local",a),("awx",b)):
        for event in events:
            counts=host_outcomes.setdefault(event.get("host") or "", {"local":Counter(),"awx":Counter()})[side]
            counts["ok or changed" if event.get("unknownChanged") else event["outcome"]] += 1
    host,kind=data.get("host"),data.get("kind")
    hosts=sorted({e["host"] for e in a+b if e.get("host")})
    filtered=[r for r in rows if (not host or (r["local"] or r["awx"])["host"]==host) and (not kind or r["kind"]==kind)]
    limit=60
    offset=min(max(0,int(data.get("offset",0))),max(0,(len(filtered)-1)//limit*limit))
    return dict(local=local,awx=remote,state=state,first=verified[0] if verified else None,matched=same,
                differences=filtered[offset:offset+limit],total=len(rows),counts=dict(totals),localCount=len(a),awxCount=len(b),pages=pages,
                hosts=hosts,hostOutcomes=host_outcomes,filtered=len(filtered),offset=offset,limit=limit)
