"""Makerspace Logger — Flask application factory."""

import os
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
from flask import Flask
from apscheduler.schedulers.background import BackgroundScheduler

def _acquire_poller_lock(db_path):
    """Only one process per database may poll, otherwise every print is billed twice."""
    if fcntl is None:
        return True
    lock = open(db_path + '.poller.lock', 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock  # keep the file open, closing it releases the lock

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
    app.poller = MachinePoller(
        app.db, app.telegram,
        abort_unauthorized=app.config.get('ABORT_UNAUTHORIZED', True)
    )
    
    # Access control
    from app.auth import check_access
    app.before_request(check_access)
    
    # Register blueprints
    from app.api import api_bp
    from app.dashboard import dashboard_bp
    app.register_blueprint(api_bp, url_prefix='/api/v1')
    app.register_blueprint(dashboard_bp)
    
    # Start background scheduler
    scheduler = BackgroundScheduler()
    app.poller_lock = _acquire_poller_lock(db_path)
    if app.poller_lock:
        scheduler.add_job(
            func=app.poller.poll_all,
            trigger='interval',
            seconds=3,
            id='machine_poller',
            replace_existing=True
        )
        scheduler.start()
    else:
        print("[POLLER] Another process already polls this database, not starting a second poller.")
    
    # Store scheduler reference on app for potential shutdown hooks
    app.scheduler = scheduler
    
    return app
