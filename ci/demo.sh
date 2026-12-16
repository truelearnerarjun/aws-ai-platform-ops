#!/usr/bin/env bash
# Demo environment lifecycle, run by the aiops-demo CodeBuild project.
#   ACTION=up      create/refresh the demo layer, schedule auto-teardown in HOURS (1-4)
#   ACTION=deploy  roll a new IMAGE_TAG, keep the existing teardown time
#   ACTION=down    destroy the demo layer (also what the scheduler runs)
set -euo pipefail

ACTION="${ACTION:-up}"
HOURS="${HOURS:-2}"
IMAGE_TAG="${IMAGE_TAG:-}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SCHEDULE="${PROJECT}-demo-autodestroy"

(( HOURS < 1 )) && HOURS=1
(( HOURS > 4 )) && HOURS=4

now_iso() { date -u +%Y-%m-%dT%H:%M:%SZ; }

record() { # severity title body
  printf '%b\n' "$3" > /tmp/demo-event.md
  PYTHONPATH="$ROOT/src" python3 -m aiops.cli record-event --type demo --severity "$1" \
    --title "$2" --summary-file /tmp/demo-event.md --source demo-codebuild || true
}

put_state() {
  aws ssm put-parameter --name "$DEMO_STATE_PARAM" --type String --overwrite --value "$1" >/dev/null
}

current_state() {
  aws ssm get-parameter --name "$DEMO_STATE_PARAM" --query Parameter.Value --output text 2>/dev/null || echo '{}'
}

latest_image_tag() {
  aws ecr describe-images --repository-name "${PROJECT}-app" \
    --query 'sort_by(imageDetails,&imagePushedAt)[-1].imageTags[0]' --output text 2>/dev/null || echo None
}

build_and_push() {
  local tag="$1"
  aws ecr get-login-password | docker login --username AWS --password-stdin "${ECR_REPO_URL%%/*}"
  docker build --pull -t "${ECR_REPO_URL}:${tag}" "$ROOT/app"
  docker push "${ECR_REPO_URL}:${tag}"
}

cd "$ROOT/infra/demo"
terraform init -input=false -no-color -backend-config="bucket=${STATE_BUCKET}"

TFVARS=(-var "state_bucket=${STATE_BUCKET}")

case "$ACTION" in
  up|deploy)
    if [[ -z "$IMAGE_TAG" ]]; then
      IMAGE_TAG="$(latest_image_tag)"
      if [[ "$IMAGE_TAG" == "None" || -z "$IMAGE_TAG" ]]; then
        IMAGE_TAG="$(echo "${CODEBUILD_RESOLVED_SOURCE_VERSION:-$(date +%s)}" | cut -c1-7)"
        echo "ECR is empty: building ${IMAGE_TAG} from source"
        build_and_push "$IMAGE_TAG"
      fi
    fi

    if [[ "$ACTION" == "deploy" ]]; then
      EXPIRES="$(current_state | python3 -c 'import json,sys;print(json.load(sys.stdin).get("expires_at") or "")')"
    fi
    if [[ -z "${EXPIRES:-}" ]]; then
      EXPIRES="$(date -u -d "+${HOURS} hours" +%Y-%m-%dT%H:%M:%SZ)"
    fi

    terraform apply -input=false -no-color -auto-approve -lock-timeout=120s \
      "${TFVARS[@]}" -var "image_tag=${IMAGE_TAG}" -var "expires_at=${EXPIRES}"
    URL="$(terraform output -raw app_url)"

    put_state "$(python3 -c 'import json,sys;print(json.dumps({"up":True,"url":sys.argv[1],"expires_at":sys.argv[2],"image_tag":sys.argv[3],"cluster":sys.argv[4],"service":sys.argv[4]+"-app","updated_at":sys.argv[5]}))' \
      "$URL" "$EXPIRES" "$IMAGE_TAG" "$PROJECT" "$(now_iso)")"

    # (Re)arm the auto-teardown. The schedule deletes itself after it fires.
    aws scheduler delete-schedule --name "$SCHEDULE" >/dev/null 2>&1 || true
    TARGET="$(python3 -c 'import json,sys;print(json.dumps({"Arn":"arn:aws:scheduler:::aws-sdk:codebuild:startBuild","RoleArn":sys.argv[1],"Input":json.dumps({"ProjectName":sys.argv[2],"EnvironmentVariablesOverride":[{"Name":"ACTION","Value":"down","Type":"PLAINTEXT"}]})}))' \
      "$SCHEDULER_ROLE_ARN" "$DEMO_PROJECT")"
    aws scheduler create-schedule --name "$SCHEDULE" \
      --schedule-expression "at(${EXPIRES%Z})" --schedule-expression-timezone UTC \
      --flexible-time-window Mode=OFF --action-after-completion DELETE \
      --target "$TARGET" >/dev/null

    record info "Demo environment ${ACTION}: ${IMAGE_TAG}" \
      "### Demo ${ACTION}\n\n- URL: ${URL}\n- Image: \`${IMAGE_TAG}\`\n- Auto-teardown: ${EXPIRES}"
    echo "Demo is live at ${URL} until ${EXPIRES}"
    ;;

  down)
    # Any syntactically valid tag works for destroy.
    terraform destroy -input=false -no-color -auto-approve -lock-timeout=120s \
      "${TFVARS[@]}" -var "image_tag=teardown"
    put_state "$(python3 -c 'import json,sys;print(json.dumps({"up":False,"url":None,"expires_at":None,"updated_at":sys.argv[1]}))' "$(now_iso)")"
    aws scheduler delete-schedule --name "$SCHEDULE" >/dev/null 2>&1 || true
    record info "Demo environment torn down" "### Demo down\n\nALB, WAF and Fargate tasks destroyed. Cost back to ~\$0/hour."
    echo "Demo destroyed"
    ;;

  *)
    echo "Unknown ACTION=${ACTION} (expected up|deploy|down)"; exit 1 ;;
esac
