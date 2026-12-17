#!/usr/bin/env bash
# Kubernetes self-healing test, run in CI on a throwaway kind cluster.
#
#   1. Install the chart into a namespace that enforces the "restricted" Pod Security Standard.
#   2. Crash test: trigger the app's chaos crash while an in-cluster client sends traffic.
#      Expect: readiness pulls the pod from the Service, the container restarts on its own,
#      and the client sees (almost) no failed requests.
#   3. Bad release test: upgrade to a misconfigured release (app listens on the wrong port).
#      Expect: the new pod never becomes ready, the old pods keep serving (maxUnavailable: 0),
#      and Helm rolls the release back automatically.
#
# Every kubectl/helm call is pinned to a kind context, so this can never touch a real cluster.
set -euo pipefail

KCTX="${KCTX:-kind-aiops}"
NS="${NS:-aiops}"
RELEASE="${RELEASE:-aiops}"
IMAGE_TAG="${IMAGE_TAG:?set IMAGE_TAG (the image loaded into kind as aiops-app:<tag>)}"
MIN_AVAILABILITY="${MIN_AVAILABILITY:-95}"
HERE="$(cd "$(dirname "$0")" && pwd)"
CHART="$HERE/../aiops-app"
REPORT="${REPORT:-$HERE/../../reports/k8s-resilience.md}"

[[ "$KCTX" == kind-* ]] || { echo "refusing to run against non-kind context '$KCTX'"; exit 2; }
k() { kubectl --context "$KCTX" -n "$NS" "$@"; }
h() { helm --kube-context "$KCTX" -n "$NS" "$@"; }
SVC="http://$RELEASE-aiops-app/api/info"
mkdir -p "$(dirname "$REPORT")"
log() { echo "::group::$*" 2>/dev/null || true; echo "== $*"; }
end() { echo "::endgroup::" 2>/dev/null || true; }

restarts() { k get pods -l "app.kubernetes.io/name=aiops-app,app.kubernetes.io/instance=$RELEASE" -o jsonpath='{range .items[*]}{.status.containerStatuses[0].restartCount}{"\n"}{end}' | awk '{s+=$1} END {print s+0}'; }
ready_pods() { k get pods -l "app.kubernetes.io/name=aiops-app,app.kubernetes.io/instance=$RELEASE" -o jsonpath='{range .items[*]}{.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' | grep -c True || true; }
probe() { k exec client -- python -c "$(cat "$HERE/probe.py")" "$SVC" "$1"; }
pct_ok() { python3 -c "import json,sys; d=json.loads(sys.argv[1]); sys.exit(0 if d['availability_pct']>=float(sys.argv[2]) else 1)" "$1" "$MIN_AVAILABILITY"; }
field() { python3 -c "import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])" "$1" "$2"; }

log "Namespace with the restricted Pod Security Standard"
kubectl --context "$KCTX" create namespace "$NS" --dry-run=client -o yaml | kubectl --context "$KCTX" apply -f -
kubectl --context "$KCTX" label namespace "$NS" --overwrite \
  pod-security.kubernetes.io/enforce=restricted pod-security.kubernetes.io/warn=restricted
CHAOS_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
k create secret generic aiops-chaos-key --from-literal=chaos-key="$CHAOS_KEY" --dry-run=client -o yaml | k apply -f -
end

log "Install revision 1"
h upgrade --install "$RELEASE" "$CHART" -f "$HERE/../ci-values.yaml" \
  --set image.tag="$IMAGE_TAG" --wait --rollback-on-failure --timeout 3m
h test "$RELEASE" --timeout 2m
sed "s|IMAGE_PLACEHOLDER|aiops-app:$IMAGE_TAG|" "$HERE/client.yaml" | k apply -f -
k wait --for=condition=Ready pod/client --timeout=90s
k get pods -o wide
end

# ------------------------------------------------------------------ 1. crash -> self-heal
log "Crash test"
before=$(restarts)
probe 60 > /tmp/probe-crash.json &
probe_pid=$!
sleep 5
t0=$(date +%s)
k exec client -- python -c "
import json, sys, urllib.request
req = urllib.request.Request('http://$RELEASE-aiops-app/chaos/crash', method='POST',
      data=b'{}', headers={'x-chaos-key': sys.argv[1], 'content-type': 'application/json'})
print(urllib.request.urlopen(req, timeout=5).read().decode())" "$CHAOS_KEY"
healed=""
for _ in $(seq 1 60); do
  if (( $(restarts) > before )) && (( $(ready_pods) >= 2 )); then healed=$(( $(date +%s) - t0 )); break; fi
  sleep 2
done
wait "$probe_pid"
crash_probe=$(cat /tmp/probe-crash.json)
k get pods -o wide
echo "probe during crash: $crash_probe"
[[ -n "$healed" ]] || { echo "FAIL: the crashed pod did not restart and become ready within 120 s"; k describe pods; exit 1; }
pct_ok "$crash_probe" || { echo "FAIL: availability during the crash fell below $MIN_AVAILABILITY %"; exit 1; }
echo "PASS: restarted and ready again ${healed}s after the crash was armed"
end

# ------------------------------------------------------------------ 2. bad release -> auto rollback
log "Bad release test"
good_rev=$(h history "$RELEASE" -o json | python3 -c 'import json,sys; print(json.load(sys.stdin)[-1]["revision"])')
probe 150 > /tmp/probe-release.json &
probe_pid=$!
sleep 5
set +e
h upgrade "$RELEASE" "$CHART" -f "$HERE/../ci-values.yaml" --set image.tag="$IMAGE_TAG" \
  --set-json 'extraEnv=[{"name":"PORT","value":"9999"}]' \
  --rollback-on-failure --timeout 90s
upgrade_rc=$?
set -e
wait "$probe_pid"
release_probe=$(cat /tmp/probe-release.json)
h history "$RELEASE"
history_json=$(h history "$RELEASE" -o json)
echo "probe during bad release: $release_probe"
[[ $upgrade_rc -ne 0 ]] || { echo "FAIL: the broken release was accepted"; exit 1; }
python3 - "$history_json" "$good_rev" <<'PY'
import json, sys
hist, good = json.loads(sys.argv[1]), int(sys.argv[2])
last = hist[-1]
assert last["status"] == "deployed", f"latest revision is {last['status']}"
if "rollback" not in last.get("description", "").lower():
    print(f"note: latest revision description is {last.get('description')!r}")
assert any(r["status"] == "failed" for r in hist if r["revision"] > good), "no failed revision recorded"
print(f"rolled back: revision {last['revision']} = {last['description']}")
PY
# Look only at the PORT variable: a bare grep for 9999 can match the image tag in APP_VERSION.
if [[ -n "$(k get deploy "$RELEASE-aiops-app" -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="PORT")].value}')" ]]; then
  echo "FAIL: the bad config is still live"; exit 1
fi
(( $(ready_pods) >= 2 )) || { echo "FAIL: fewer than 2 ready pods after rollback"; exit 1; }
pct_ok "$release_probe" || { echo "FAIL: availability during the bad release fell below $MIN_AVAILABILITY %"; exit 1; }
h test "$RELEASE" --timeout 2m
echo "PASS: broken release rejected and rolled back automatically"
end

# ------------------------------------------------------------------ report
cat > "$REPORT" <<MD
## Kubernetes self-healing test (kind)

| Scenario | What happened | Requests served | Availability |
|---|---|---|---|
| Pod crash (chaos) | Readiness pulled the pod, container restarted, ready again in **${healed}s** | $(field "$crash_probe" ok) / $(field "$crash_probe" total) | **$(field "$crash_probe" availability_pct) %** |
| Broken release (app on wrong port) | Never became ready, Helm rolled back automatically | $(field "$release_probe" ok) / $(field "$release_probe" total) | **$(field "$release_probe" availability_pct) %** |

Namespace enforces the \`restricted\` Pod Security Standard. Image \`aiops-app:${IMAGE_TAG}\`.
MD
cat "$REPORT"
[[ -n "${GITHUB_STEP_SUMMARY:-}" ]] && cat "$REPORT" >> "$GITHUB_STEP_SUMMARY"
echo "ALL PASSED"
