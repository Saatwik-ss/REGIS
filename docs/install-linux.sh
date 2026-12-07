#!/usr/bin/env sh
# Default REGIS Linux installer: fetches the verified OS package and AI models.
set -eu

REPO="${REGIS_REPO:-Saatwik-ss/REGIS}"
KEY_FP="7f57e98f253e0d33a4fe0f9f08feaa188258be25899713939dd85ba9c3e2a635"
NAME="regis-linux-ai"
WITH_OLLAMA="yes"

for arg in "$@"; do
    case "$arg" in
        --basic)
            NAME="regis-linux-basic"
            WITH_OLLAMA="no"
            ;;
        --ai)
            NAME="regis-linux-ai"
            ;;
        --with-ollama)
            WITH_OLLAMA="yes"
            ;;
        --no-ollama)
            WITH_OLLAMA="no"
            ;;
        *)
            echo "Usage: install-linux.sh [--ai | --basic] [--with-ollama | --no-ollama]" >&2
            exit 2
            ;;
    esac
done

DEST="$HOME/$NAME"
mkdir -m 700 -p "$DEST"
cd "$DEST"

echo "==> Downloading RSA public key and $NAME package..."
curl -fsSLO "https://raw.githubusercontent.com/$REPO/main/docs/regis-public.pem"
curl -fsSLO "https://github.com/$REPO/releases/latest/download/$NAME.tar.gz"
curl -fsSLO "https://github.com/$REPO/releases/latest/download/$NAME.tar.gz.sig"

printf '%s  regis-public.pem\n' "$KEY_FP" | sha256sum -c -
openssl dgst -sha256 -verify regis-public.pem -signature "$NAME.tar.gz.sig" "$NAME.tar.gz"

echo "==> Extracting $NAME into $DEST..."
tar --strip-components=1 -xzf "$NAME.tar.gz"

if [ "$WITH_OLLAMA" = "yes" ]; then
    if ! command -v ollama >/dev/null 2>&1; then
        if [ -t 0 ]; then
            printf 'Ollama CLI not found. Install Ollama and pull qwen3:4b as well? [Y/n] '
            read -r ans || ans="n"
        else
            ans="y"
        fi
        case "$ans" in
            ""|y|Y|yes|YES)
                curl -fsSL https://ollama.com/install.sh | sh
                ;;
        esac
    fi
    if command -v ollama >/dev/null 2>&1; then
        if ! curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
            nohup ollama serve >/dev/null 2>&1 &
            i=0
            while [ "$i" -lt 20 ]; do
                sleep 0.5
                if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then break; fi
                i=$((i + 1))
            done
        fi
        echo "==> Pulling qwen3:4b into local Ollama..."
        ollama pull qwen3:4b
    fi
fi

echo "==> Ready. Launch with: $DEST/start"
