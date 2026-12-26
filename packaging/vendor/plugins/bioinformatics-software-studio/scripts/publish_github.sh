#!/usr/bin/env bash
# Create an independent private GitHub repository and push this plugin into it.
# Requires GitHub CLI authentication on the user's own computer.
set -euo pipefail

REPO="${1:-thanh727/bioinformatics-software-studio}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

if ! command -v gh >/dev/null 2>&1; then
  echo "GitHub CLI (gh) is required. Install and authenticate it before publishing." >&2
  exit 2
fi
if ! command -v git >/dev/null 2>&1; then
  echo "Git is required." >&2
  exit 2
fi
if ! gh auth status >/dev/null 2>&1; then
  echo "Not authenticated to GitHub CLI. Run: gh auth login" >&2
  exit 2
fi
if gh repo view "$REPO" >/dev/null 2>&1; then
  echo "Repository $REPO already exists. Refusing to overwrite or push automatically." >&2
  exit 3
fi
if [ -d .git ]; then
  echo "Found an existing .git directory. Refusing to change its remotes or history." >&2
  exit 3
fi
if [ ! -f .codex-plugin/plugin.json ] || [ ! -d skills ]; then
  echo "Not a recognized Bioinformatics Software Studio plugin root." >&2
  exit 4
fi

python3 scripts/validate_plugin.py .
python3 -m unittest discover -s tests -v

git init -b main
git add .
git commit -m "feat: initialize Bioinformatics Software Studio plugin v0.1.0"

echo "Creating a PRIVATE GitHub repository: $REPO"
gh repo create "$REPO" --private --description "Reusable bioinformatics software development plugin with scientific QA and Codex agents" --source=. --remote=origin --push

echo "Published: https://github.com/$REPO"
gh repo view "$REPO" --json nameWithOwner,visibility,url --jq '{repository:.nameWithOwner,visibility:.visibility,url:.url}'
