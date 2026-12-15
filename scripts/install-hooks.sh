#!/usr/bin/env bash
# Install local checks for the working tree where a commit is made.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
HOOKS="$(git -C "$ROOT" rev-parse --path-format=absolute --git-path hooks)"
CONFIGURED="$(git -C "$ROOT" config --get core.hooksPath || true)"
if [[ -n "$CONFIGURED" && ( ! -e "$HOOKS" || ! -d "$HOOKS" ) ]]; then
    echo "core.hooksPath resolves to '$HOOKS', which is not a directory. Point core.hooksPath at a usable directory or unset it before installing hooks." >&2
    exit 1
fi
mkdir -p "$HOOKS"
write_hook() {
    local name=$1
    local path="$HOOKS/$name"
    local content
    content=$(cat)
    if [[ -L "$path" || ( -e "$path" && ! -f "$path" ) ]] ||
        { [[ -f "$path" ]] && ! cmp -s "$path" <(printf '%s\n' "$content"); }; then
        echo "Existing $name hook differs. Preserve it and integrate the checks manually." >&2
        return 1
    fi
    if [[ ! -e "$path" ]]; then
        (set -C; printf '%s\n' "$content" > "$path")
    fi
    chmod +x "$path"
    echo "Installed $name hook at $path"
}

chmod +x "$ROOT/scripts/pre-commit.sh"
write_hook pre-commit <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
ROOT="$(git rev-parse --show-toplevel)"
exec "$ROOT/scripts/pre-commit.sh" "$@"
HOOK
write_hook commit-msg <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
ROOT="$(git rev-parse --show-toplevel)"
exec python3 "$ROOT/scripts/check_pr_evidence.py" --commit-message "$1"
HOOK
