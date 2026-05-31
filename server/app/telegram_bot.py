"""Telegram notification handler."""

import threading
import requests
from typing import Optional

class TelegramNotifier:
    def __init__(self, token: str, admin_chat_id: str):
        self.token = token
        self.admin_chat_id = admin_chat_id
        self.enabled = bool(token and admin_chat_id)
        self._base_url = f"https://api.telegram.org/bot{token}"
    
    def notify(self, message: str, chat_id: Optional[str] = None):
        """Send a message to admin (and optionally to a user)."""
        if not self.enabled:
            return
        
        target = chat_id or self.admin_chat_id
        if not target:
            return
        
        def _send():
            try:
                requests.post(
                    f"{self._base_url}/sendMessage",
                    json={
                        "chat_id": target,
                        "text": message,
                        "parse_mode": "Markdown"
                    },
                    timeout=10
                )
            except Exception as e:
                print(f"[TELEGRAM] Failed to send: {e}")
        
        threading.Thread(target=_send, daemon=True).start()
    
    def notify_user(self, user_chat_id: str, message: str):
        """Send message to a specific user."""
        self.notify(message, chat_id=user_chat_id)
