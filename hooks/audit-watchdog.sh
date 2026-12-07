#!/usr/bin/env bash
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

STATE="$HOME/hooks/state/audit-watchdog.json"
LEDGER="$HOME/workspace/agent-phase1/logs/feature_usage.jsonl"
NOW=$(date +%s)

if [ ! -f "$STATE" ]; then
  if [ "${HATCH_HOOK_DRY_RUN:-0}" != "1" ]; then
    printf '{"watermark": %s}' "$NOW" > "$STATE"
  fi
  silent "baseline established" '{}'
  exit 0
fi

WM=$(python3 -c "import json;print(json.load(open('$STATE'))['watermark'])")

CHANGED=$(find "$HOME/workspace" \
  \( -path "$HOME/workspace/feed" -o -path "$HOME/workspace/agents" \
     -o -path "$HOME/workspace/self_improvement" \
     -o -path "$HOME/workspace/custom-skills" \
     -o -path "$HOME/workspace/agent-phase1/logs" \
     -o -name .git -o -name node_modules -o -name .pytest_cache \) -prune \
  -o -type f -newermt "@$WM" \
  -not -path "*/goals/*/hidden_files/*" \
  -not -path "*/dsh-runtime/watchdog.log" \
  -not -path "*/ts-spaces/*/app.db" \
  -not -path "*/ts-spaces/*/app.db-wal" \
  -not -path "*/ts-spaces/*/app.db-shm" \
  -not -name "*.pyc" \
  -not -path "*/agent-phase1/data/memory.db" \
  -not -path "*/agent-phase1/data/memory.db-wal" \
  -not -path "*/agent-phase1/data/memory.db-shm" \
  -not -name ".muse-direction.md" -print 2>/dev/null | head -20 || true)

if [ "${HATCH_HOOK_DRY_RUN:-0}" != "1" ]; then
  printf '{"watermark": %s}' "$NOW" > "$STATE"
fi

if [ -z "$CHANGED" ]; then
  silent "no workspace changes" '{}'
  exit 0
fi

# A change is covered only by a complex-task contract created before the
# file mtime whose pre-edit stages were already satisfied at that time:
# domain routing, skill selection, blueprint, direction lock, and safety net
# (or objective not-applicable).  A later task start does not cover it.
UNCOVERED=$(printf '%s\n' "$CHANGED" | python3 -c '
import glob, json, os, sys, datetime
ledger, now = sys.argv[1], int(sys.argv[2])
logs_dir = os.path.join(os.path.dirname(ledger))
contracts=[]
for path in glob.glob(os.path.join(logs_dir, "contract_*.json")):
    try:
        c=json.load(open(path, errors="ignore"))
    except Exception:
        continue
    try:
        created=datetime.datetime.fromisoformat(c["created_at"]).timestamp()
    except Exception:
        continue
    contracts.append((created,c))
starts=[]
try:
    for line in open(ledger, errors="ignore"):
        try: r=json.loads(line)
        except Exception: continue
        if r.get("feature") in ("core_six_skills","autopilot.start","contract.created"):
            starts.append(datetime.datetime.fromisoformat(r["ts"]).timestamp())
except FileNotFoundError:
    pass

def satisfied_at(contract, req_id, mt):
    req=next((r for r in contract.get("requirements",[]) if r.get("id")==req_id),None)
    if req is None:
        return False
    if req.get("status")=="not_applicable":
        return True
    # Requirements satisfied at contract creation (domain routing, direction
    # lock) have no transition event; creation time is their evidence time.
    if req.get("status") in ("verified","feedback") and not any(
        e.get("requirement_id")==req_id for e in contract.get("events",[])
    ):
        try:
            return datetime.datetime.fromisoformat(contract["created_at"]).timestamp() <= mt
        except Exception:
            return False
    # Event timestamps prove the stage was satisfied before this edit.
    for event in contract.get("events",[]):
        if event.get("requirement_id") != req_id:
            continue
        if event.get("to_status") not in ("verified","feedback","rejected","not_applicable"):
            continue
        try:
            ts=datetime.datetime.fromisoformat(event["ts"]).timestamp()
        except Exception:
            continue
        if ts <= mt:
            return True
    return False

pre_edit=["domain_routing","skill_selection","blueprint","direction_lock","safety_net"]
for path in sys.stdin.read().splitlines():
    if not path: continue
    try: mt=os.path.getmtime(path)
    except OSError: continue
    covered=False
    missing=[]
    for created,contract in contracts:
        if not (0 <= mt-created <= 86400):
            continue
        project=contract.get("project_dir") or ""
        target=contract.get("target_path") or ""
        if project and not (path==project or path.startswith(project.rstrip("/")+"/")):
            # A contract for another project does not cover this file unless
            # it is the only recent contract and the file is in workspace.
            if len([1 for ts,_ in contracts if 0 <= mt-ts <= 86400]) > 1:
                continue
        missing=[req for req in pre_edit if not satisfied_at(contract,req,mt)]
        if not missing:
            covered=True
            break
    if covered:
        continue
    # Pre-contract fallback: recent task record only, retained for old runs.
    if not contracts and any(0 <= mt-ts <= 900 for ts in starts):
        continue
    suffix=(" missing="+",".join(missing)) if missing else " missing=contract"
    print(path+suffix)
' "$LEDGER" "$NOW")

if [ -z "$UNCOVERED" ]; then
  silent "changes covered by task contract pre-edit stages" '{}'
else
  FILES=$(printf '%s' "$UNCOVERED" | head -5 | tr '\n' ';')
  wake "workspace files changed without completed task-contract pre-edit stages" "{\"files\":\"$FILES\"}"
fi
