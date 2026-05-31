"""Makerspace Logger — Flask application factory."""

import os
from flask import Flask
from apscheduler.schedulers.background import BackgroundScheduler

def create_app(config_class=None):
    app = Flask(__name__, static_folder='static', static_url_path='/static')
    
    if config_class:
        app.config.from_object(config_class)
    else:
        # Auto-load config if none provided
        from config import Config
        app.config.from_object(Config)
    
    # Resolve database path to absolute
    db_path = app.config.get('DATABASE_PATH', 'data/makerspace.db')
    if not os.path.isabs(db_path):
        db_path = os.path.join(os.path.dirname(app.root_path), db_path)
    
    # Ensure data directory exists
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    
    # Initialize database
    from app.database import Database
    app.db = Database(db_path)
    
    # Initialize Telegram notifier
    from app.telegram_bot import TelegramNotifier
    app.telegram = TelegramNotifier(
        token=app.config.get('TELEGRAM_BOT_TOKEN', ''),
        admin_chat_id=app.config.get('TELEGRAM_ADMIN_CHAT_ID', '')
    )
    
    # Initialize machine poller (if any machines are configured)
    from app.machine_poller import MachinePoller
    app.poller = MachinePoller(app.db, app.telegram)
    
    # Register blueprints
    from app.api import api_bp
    from app.dashboard import dashboard_bp
    app.register_blueprint(api_bp, url_prefix='/api/v1')
    app.register_blueprint(dashboard_bp)
    
    # Start background scheduler
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        func=app.poller.poll_all,
        trigger='interval',
        seconds=3,
        id='machine_poller',
        replace_existing=True
    )
    scheduler.start()
    
    # Store scheduler reference on app for potential shutdown hooks
    app.scheduler = scheduler
    
    return app
