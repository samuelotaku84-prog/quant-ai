#!/usr/bin/env bash
# QUANT AI — instalador para Linux/macOS.
# Uso:  curl -fsSL https://raw.githubusercontent.com/samuelotaku84-prog/quant-ai/main/scripts/install_linux.sh | bash
set -euo pipefail
REPO="samuelotaku84-prog/quant-ai"
DIR="$HOME/quant-ai"
echo -e "\n=== QUANT AI — instalação ===\n"

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)'; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11+ não encontrado. Instale (ex.: sudo apt install python3 python3-venv) e rode de novo."; exit 1
fi
"$PY" -c "import venv, ensurepip" 2>/dev/null || { echo "Falta o módulo venv: sudo apt install python3-venv"; exit 1; }
echo "» Python OK ($($PY --version))"

echo "» Baixando o QUANT AI em $DIR ..."
TMP="$(mktemp -d)"
curl -fsSL "https://codeload.github.com/$REPO/tar.gz/refs/heads/main" | tar xz -C "$TMP"
mkdir -p "$DIR"
cp -R "$TMP"/quant-ai-main/. "$DIR"/   # preserva var/ e .env existentes
rm -rf "$TMP"

cd "$DIR"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -e . -q
echo "» Dependências instaladas"

cat > iniciar.sh <<'EOS'
#!/usr/bin/env bash
cd "$(dirname "$0")" && exec .venv/bin/quant-ai start
EOS
chmod +x iniciar.sh
echo "» Para iniciar depois: ~/quant-ai/iniciar.sh"

if [ "${QUANT_INSTALL_ONLY:-0}" = "1" ]; then echo "» Instalação concluída (QUANT_INSTALL_ONLY=1)"; exit 0; fi
if [ -t 0 ] || [ -e /dev/tty ]; then
  read -r -p $'\nQuer configurar o Telegram agora para receber os sinais no celular? (s/n) ' r < /dev/tty || r=n
  case "$r" in [sS]*) .venv/bin/quant-ai telegram < /dev/tty ;; esac
fi

echo -e "\n» Iniciando o QUANT AI (deixe o terminal aberto; Ctrl+C para parar)...\n"
exec .venv/bin/quant-ai start < /dev/tty
