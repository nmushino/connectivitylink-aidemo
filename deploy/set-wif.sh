#!/usr/bin/env bash
# Point the router at your Claude WIF rule after creating it in the Console. None of these ids is a secret.
#   KUBECONFIG=... NAMESPACE=ai-gateway-demo ./deploy/set-wif.sh
set -euo pipefail
NS="${NAMESPACE:-ai-gateway-demo}"
echo "cluster: $(oc whoami --show-server)  ns: ${NS}"
read -r -p "Federation rule id (fdrl_...): " RULE
read -r -p "Organization id (uuid): " ORG
read -r -p "Service account id (svac_..., optional): " SA
read -r -p "Workspace id (wrkspc_..., optional): " WS
[ -n "$RULE" ] && [ -n "$ORG" ] || { echo "rule id and organization id are required"; exit 1; }
b64() { printf '%s' "$1" | base64 | tr -d '\n'; }
oc -n "$NS" patch secret llm-backends --type merge -p "{\"data\":{
  \"ANTHROPIC_FEDERATION_RULE_ID\":\"$(b64 "$RULE")\",\"ANTHROPIC_ORGANIZATION_ID\":\"$(b64 "$ORG")\",
  \"ANTHROPIC_SERVICE_ACCOUNT_ID\":\"$(b64 "$SA")\",\"ANTHROPIC_WORKSPACE_ID\":\"$(b64 "$WS")\",
  \"FRONTIER_BASE_URL\":\"$(b64 https://api.anthropic.com)\",\"FRONTIER_MODEL\":\"$(b64 claude-sonnet-5-5)\"}}"
oc -n "$NS" rollout restart deployment/difficulty-router
oc -n "$NS" rollout status deployment/difficulty-router --timeout=120s
echo "check: curl -sk https://\$(oc -n $NS get route ai-gateway -o jsonpath='{.spec.host}')/stats  (frontier mock should be false)"
