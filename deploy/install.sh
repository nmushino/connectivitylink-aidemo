#!/usr/bin/env bash
# Deploy the AI Gateway demo to the OpenShift cluster you are logged in to (`oc whoami`).
#
#   NAMESPACE=ai-gateway-demo \
#   ANTHROPIC_FEDERATION_RULE_ID=fdrl_... ANTHROPIC_ORGANIZATION_ID=... \   # Claude via WIF (no API key)
#   ANTHROPIC_SERVICE_ACCOUNT_ID=svac_... ANTHROPIC_WORKSPACE_ID=wrkspc_... \  # (last two optional)
#   ./deploy/install.sh
#
# FRONTIER_* unset => frontier side runs as MOCK. The key is only read from the
# environment and sent straight into a Secret; it is never printed or written to disk.
set -euo pipefail
cd "$(dirname "$0")/.."

NS="${NAMESPACE:-ai-gateway-demo}"
QWEN_MODEL="${QWEN_MODEL:-qwen3:1.7b}"
# Frontier = Claude Sonnet. Preferred auth: Workload Identity Federation (ANTHROPIC_* ids below, no secret).
# Fallback: FRONTIER_API_KEY. With neither it runs as MOCK; add ids later with deploy/set-wif.sh.
FRONTIER_MODEL_SET="${FRONTIER_MODEL:-}"
FRONTIER_MODEL="${FRONTIER_MODEL:-claude-sonnet-5-5}"
if [ -n "${ANTHROPIC_FEDERATION_RULE_ID:-}" ] || [ -n "${FRONTIER_API_KEY:-}" ]; then
  FRONTIER_BASE_URL="${FRONTIER_BASE_URL:-https://api.anthropic.com}"
fi
SKIP_POLICIES="${SKIP_POLICIES:-0}"
DOMAIN="$(oc get ingresses.config.openshift.io cluster -o jsonpath='{.spec.domain}')"
HOST="${HOST:-ai-gateway.${DOMAIN}}"

echo "cluster : $(oc whoami --show-server)"
echo "user    : $(oc whoami)"
echo "ns/host : ${NS} / ${HOST}"
echo "qwen    : ${QWEN_MODEL} (in-cluster Ollama)"
echo "frontier: ${FRONTIER_BASE_URL:-<MOCK>} (${FRONTIER_MODEL}) wif-rule=${ANTHROPIC_FEDERATION_RULE_ID:-<none>}"
if [ "${ASSUME_YES:-0}" != "1" ]; then
  read -r -p "Deploy to this cluster? [y/N] " a; [ "$a" = "y" ] || { echo aborted; exit 1; }
fi

render() { sed -e "s/NAMESPACE_PLACEHOLDER/${NS}/g" -e "s/HOST_PLACEHOLDER/${HOST}/g" -e "s/qwen3:1.7b/${QWEN_MODEL}/g" "$1"; }

oc create namespace "$NS" --dry-run=client -o yaml | oc apply -f -

echo "== build router image"
render k8s/build.yaml | oc apply -f -
oc -n "$NS" start-build difficulty-router --from-dir=. --follow

echo "== backend secret (existing values are kept unless you pass a non-empty new one)"
# name=value pairs (bash 3.2 compatible: no associative arrays). Empty value = "leave as is".
PAIRS=(
  "OPEN_BASE_URL=http://qwen.${NS}.svc:11434/v1"
  "OPEN_MODEL=${QWEN_MODEL}"
  "FRONTIER_BASE_URL=${FRONTIER_BASE_URL:-}"
  "FRONTIER_MODEL=${FRONTIER_MODEL_SET}"
  "FRONTIER_API_KEY=${FRONTIER_API_KEY:-}"
  "ANTHROPIC_FEDERATION_RULE_ID=${ANTHROPIC_FEDERATION_RULE_ID:-}"
  "ANTHROPIC_ORGANIZATION_ID=${ANTHROPIC_ORGANIZATION_ID:-}"
  "ANTHROPIC_SERVICE_ACCOUNT_ID=${ANTHROPIC_SERVICE_ACCOUNT_ID:-}"
  "ANTHROPIC_WORKSPACE_ID=${ANTHROPIC_WORKSPACE_ID:-}"
)
if oc -n "$NS" get secret llm-backends >/dev/null 2>&1; then
  for kv in "${PAIRS[@]}"; do
    k="${kv%%=*}"; v="${kv#*=}"
    [ -n "$v" ] || continue
    oc -n "$NS" patch secret llm-backends --type merge \
      -p "{\"data\":{\"$k\":\"$(printf '%s' "$v" | base64 | tr -d '\n')\"}}" >/dev/null
  done
  echo "secret/llm-backends patched (kept existing frontier credentials)"
else
  args=()
  for kv in "${PAIRS[@]}"; do args+=(--from-literal="${kv%%=*}=${kv#*=}"); done
  # first install: frontier model default so the router knows what to call once a key is added
  args+=(--from-literal="FRONTIER_MODEL=${FRONTIER_MODEL}")
  oc -n "$NS" create secret generic llm-backends "${args[@]}"
fi

echo "== qwen + router"
render k8s/qwen.yaml   | oc apply -f -
render k8s/router.yaml | oc apply -f -
oc -n "$NS" rollout restart deployment/difficulty-router

echo "== gateway + routes"
render k8s/gateway.yaml | oc apply -f -

if [ "$SKIP_POLICIES" != "1" ]; then
  echo "== demo api keys (created only if missing)"
NAMESPACE="$NS" ./deploy/demo-keys.sh

echo "== auth + token rate limit policies (unverified schema: failures are non-fatal)"
  render k8s/policies.yaml | oc apply -f - || echo "WARN: policies not applied; check 'oc explain tokenratelimitpolicy.spec'"
fi

echo
echo "UI : https://${HOST}/"
echo "Claude WIF subject to register: system:serviceaccount:${NS}:difficulty-router (audience https://api.anthropic.com)"
echo "Qwen model pull progress: oc -n ${NS} logs -f deploy/qwen"
