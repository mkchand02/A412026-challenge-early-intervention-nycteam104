#!/usr/bin/env zsh
set -euo pipefail

echo "==> Setting up Python 3.12 + Google ADK environment for dds_triage_agent..."
if ! command -v /opt/homebrew/bin/python3.12 >/dev/null 2>&1; then
  echo "==> Installing python@3.12 via Homebrew (google-adk requires Python 3.10+)..."
  brew install python@3.12
fi

/opt/homebrew/bin/python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo ""
echo "✅ Google ADK installed!"
echo "1. Export your key:  export GOOGLE_API_KEY='your-gemini-api-key'"
echo "2. Launch ADK Web:   .venv/bin/adk web"
echo "   (or run our integrated studio with ADK enabled: .venv/bin/python server.py --port 8765)"
