#!/usr/bin/env bash
# Create (or --rotate) the demo API keys for the gateway's AuthPolicy.
# Keys are random, applied straight to the cluster, and saved ONLY to ./.demo-keys (mode 600, git-ignored).
#   KUBECONFIG=... NAMESPACE=ai-gateway-demo ./deploy/demo-keys.sh [--rotate]
set -euo pipefail
cd "$(dirname "$0")/.."
NS="${NAMESPACE:-ai-gateway-demo}"
ROTATE="${1:-}"
FILE=.demo-keys

mk() {  # name user tier
  local name="$1" user="$2" tier="$3"
  if [ "$ROTATE" != "--rotate" ] && oc -n "$NS" get secret "$name" >/dev/null 2>&1; then
    echo "exists: $name (use --rotate to replace)"; return
  fi
  local key; key="$(openssl rand -hex 24)"
  oc -n "$NS" apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Secret
metadata:
  name: ${name}
  namespace: ${NS}
  labels: { authorino.kuadrant.io/managed-by: authorino, app: ai-gateway-demo }
  annotations: { secret.kuadrant.io/user-id: ${user}, tier: ${tier} }
stringData: { api_key: ${key} }
YAML
  touch "$FILE"; chmod 600 "$FILE"
  { grep -v "^${tier}=" "$FILE" 2>/dev/null || true; echo "${tier}=${key}"; } > "$FILE.tmp" && mv "$FILE.tmp" "$FILE" && chmod 600 "$FILE"
  echo "created: $name (key saved to $FILE)"
}
mk demo-key-free alice free
mk demo-key-pro  bob   pro
