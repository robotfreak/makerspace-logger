import os
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables from .env file (project root)
env_path = Path(__file__).parent.parent / '.env'
load_dotenv(dotenv_path=env_path, override=True)

class Config:
    """Application configuration from environment variables."""
    
    # Flask
    SECRET_KEY = os.environ.get('FLASK_SECRET_KEY', 'dev-key-change-me')
    
    # Database
    DATABASE_PATH = os.environ.get('DATABASE_PATH', 'data/makerspace.db')
    
    # Telegram
    TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '')
    TELEGRAM_ADMIN_CHAT_ID = os.environ.get('TELEGRAM_ADMIN_CHAT_ID', '')
    
    # Access control
    ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', '')    # user name: admin
    TERMINAL_TOKEN = os.environ.get('TERMINAL_TOKEN', '')    # shared token of terminals with old firmware
    # True: only terminals with their own approved token, no shared token and no open access
    TERMINAL_OWN_TOKEN_ONLY = os.environ.get('TERMINAL_OWN_TOKEN_ONLY', '').strip().lower() in ('true', '1', 'yes', 'on')
    
    # False: unauthorized prints are only logged and reported, not aborted
    ABORT_UNAUTHORIZED = os.environ.get('ABORT_UNAUTHORIZED', 'true').strip().lower() not in ('false', '0', 'no', 'off')
    
    # Server
    HOST = os.environ.get('HOST', '0.0.0.0')
    PORT = int(os.environ.get('PORT', 5000))
    
    @classmethod
    def init_app(cls, app):
        pass
