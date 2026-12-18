#!/bin/sh
# Start simple-kb for dots. On the first start, make the token dots and swarmkit share: it may
# create bases starting `dots-` and reach only those (`skb token create --create-prefix`). It's
# written to $SKB_TOKEN_FILE (a volume both read), never printed.
set -eu
: "${SKB_TOKEN_FILE:=/skb-token/token}"

if [ ! -s "$SKB_TOKEN_FILE" ]; then
  umask 077
  out="$(skb token create dots --create-prefix dots- --max-bases "${SKB_MAX_BASES:-200}")"
  printf '%s' "$out" | grep -o 'skb_[^[:space:]]*' | head -n 1 > "$SKB_TOKEN_FILE.tmp"
  [ -s "$SKB_TOKEN_FILE.tmp" ] || { echo "skb token create printed no token" >&2; exit 1; }
  # Readable by the other containers' users; the volume is only mounted where it's needed.
  chmod 0644 "$SKB_TOKEN_FILE.tmp"
  mv "$SKB_TOKEN_FILE.tmp" "$SKB_TOKEN_FILE"
  echo "made dots' token (create prefix dots-) in $SKB_TOKEN_FILE"
fi

# Engines for the extras installed: fdoc for PDFs, the speech engine for recordings. They download
# in the background on the first start, so the server is up at once; until they're in, a PDF uses
# simple-kb's built-in reader and a recording is listed as needing the engine. A failed download
# doesn't stop anything. SKB_INSTALL_ENGINES=none skips them (offline machines).
if [ "${SKB_INSTALL_ENGINES:-auto}" != "none" ] && [ ! -e /data/.dots-engines-done ]; then
  (
    # `install` never switches engines, so choose each once it's in.
    python -c "import docling" 2>/dev/null \
      && { skb engines install fdoc \
           && skb engines use fdoc "$(ls /data/engines/fdoc | sort -V | tail -n 1)" \
           || echo "fdoc not installed" >&2; }
    python -c "import sherpa_onnx" 2>/dev/null \
      && { skb engines install speech && skb engines use speech parakeet-v3 || echo "speech engine not installed" >&2; }
    skb engines list || true
    touch /data/.dots-engines-done
  ) &
fi

# Every caller needs a token. `--auth local --allow-remote` would make anyone on the compose network
# simple-kb's owner, so dots' scoped token would mean nothing. Proxy mode with a trusted-proxy
# address no container has (127.0.0.2) names nobody by header, so the only way in is a token:
# dots' reaches the `dots-` bases and nothing else. Make an admin token with `docker compose exec skb
# skb token create <name>` if you need one.
exec skb serve --host 0.0.0.0 --port 8765 --auth proxy --trusted-proxy 127.0.0.2/32
