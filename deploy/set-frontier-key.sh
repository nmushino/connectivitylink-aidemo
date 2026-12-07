#!/usr/bin/env bash
# Put your Claude API key (created in the Claude Console) into the cluster.
# Input is hidden; the key is not echoed, not in shell history, not written to disk.
#   KUBECONFIG=... NAMESPACE=ai-gateway-demo ./deploy/set-frontier-key.sh
set -euo pipefail
NS="${NAMESPACE:-ai-gateway-demo}"
echo "cluster: $(oc whoami --show-server)  ns: ${NS}"
read -r -s -p "Claude API key (sk-ant-...): " KEY; echo
[ -n "$KEY" ] || { echo "empty key"; exit 1; }
case "$KEY" in sk-ant-*) ;; *) echo "That does not look like a Claude API key (expected to start with sk-ant-). Nothing changed."; exit 1;; esac
b64() { printf '%s' "$1" | base64 | tr -d '\n'; }
oc -n "$NS" patch secret llm-backends --type merge -p "{\"data\":{
  \"FRONTIER_API_KEY\":\"$(b64 "$KEY")\",
  \"FRONTIER_BASE_URL\":\"$(b64 "${FRONTIER_BASE_URL:-https://api.anthropic.com}")\",
  \"FRONTIER_MODEL\":\"$(b64 "${FRONTIER_MODEL:-claude-sonnet-5-5}")\"}}"
oc -n "$NS" rollout restart deployment/difficulty-router
oc -n "$NS" rollout status deployment/difficulty-router --timeout=120s
echo "done. /stats should show frontier mock=false"
