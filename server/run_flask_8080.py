#!/usr/bin/env python3
import sys
import os

# Stelle sicher, dass das server-Verzeichnis im Pfad ist
server_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, server_dir)
os.chdir(server_dir)

from app import create_app
from config import Config

app = create_app(Config)
print('Flask app created, serving on 0.0.0.0:8080...')
app.run(host='0.0.0.0', port=8080, debug=False, threaded=True)
