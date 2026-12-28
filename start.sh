#!/bin/bash
# Makerspace Logger - Quick start for testing

# Project directory = folder of this script
PROJECT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
SERVER_DIR="$PROJECT_DIR/server"

# Create data directory
mkdir -p "$PROJECT_DIR/data"

# Activate virtualenv and set environment
cd "$SERVER_DIR"
source venv/bin/activate

export DATABASE_PATH="$PROJECT_DIR/data/makerspace.db"
export FLASK_DEBUG=1
export PYTHONPATH="$SERVER_DIR"

echo "========================================="
echo "  Makerspace Logger - Testing"
echo "========================================="
echo "  DB:     $DATABASE_PATH"
echo "  URL:    http://$(hostname -I | awk '{print $1}'):8080"
echo "========================================="

# Use Flask dev server for testing (easier debugging than gunicorn)
python -c "from app import create_app; app = create_app(); app.run(host='0.0.0.0', port=8080, debug=True, use_reloader=False)"
