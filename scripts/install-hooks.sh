#!/usr/bin/env bash
# Install Troubadour's tracked pre-commit hook into this checkout (works in worktrees too).
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
HOOK_PATH="$(git rev-parse --git-path hooks/pre-commit)"
TARGET="$ROOT/scripts/pre-commit.sh"

chmod +x "$TARGET"
mkdir -p "$(dirname "$HOOK_PATH")"
cat > "$HOOK_PATH" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
ROOT="$(git rev-parse --show-toplevel)"
exec "$ROOT/scripts/pre-commit.sh" "$@"
EOF
chmod +x "$HOOK_PATH"
echo "Installed pre-commit hook at $HOOK_PATH -> $TARGET"
