"""
Kite Connect Authentication Manager

Handles the daily OAuth2 login flow for Zerodha Kite:
1. Read API key/secret from files
2. Generate login URL → user opens in browser
3. User logs in → Kite redirects with request_token
4. Exchange request_token for access_token
5. Persist token for the trading session

Access token is valid for one trading day (until ~6:00 AM next day).
"""

from __future__ import annotations

import json
import time
import logging
from datetime import datetime
from pathlib import Path

from kiteconnect import KiteConnect

logger = logging.getLogger(__name__)
_expired_logged: dict = {"day": None}

TOKEN_FILE = Path(__file__).parent.parent / "data" / "kite_token.json"
DEFAULT_KEY_DIR = Path(__file__).parent.parent.parent  # D:\ZerodhaTrading


class KiteAuth:
    """
    Manages Kite Connect authentication.

    Usage:
        auth = KiteAuth()

        # First time each day:
        url = auth.get_login_url()
        # → User opens URL, logs in, gets redirected
        # → Extract request_token from redirect URL

        auth.generate_session(request_token="xxxxx")

        # After that:
        kite = auth.get_kite()
        kite.ltp("NSE:NIFTY 50")
    """

    def __init__(self, key_dir: str | None = None) -> None:
        key_path = Path(key_dir) if key_dir else DEFAULT_KEY_DIR

        # Read API credentials
        api_key_file = key_path / "APIKey.txt"
        api_secret_file = key_path / "APISecret.txt"

        if not api_key_file.exists() or not api_secret_file.exists():
            raise FileNotFoundError(
                f"API key files not found in {key_path}. "
                "Expected APIKey.txt and APISecret.txt"
            )

        self._api_key = api_key_file.read_text(encoding="utf-8").strip()
        self._api_secret = api_secret_file.read_text(encoding="utf-8").strip()
        self._kite = KiteConnect(api_key=self._api_key)
        self._access_token: str | None = None

        # Try to load saved token
        self._load_saved_token()

    def _load_saved_token(self) -> None:
        """Load access token from file if it's from today."""
        if not TOKEN_FILE.exists():
            return

        try:
            data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
            saved_date = data.get("date", "")
            today = datetime.now().strftime("%Y-%m-%d")

            if saved_date == today and data.get("access_token"):
                self._access_token = data["access_token"]
                self._kite.set_access_token(self._access_token)
                logger.info("Loaded saved access token for today")
            else:
                # Called on every retry of the auto-connect loop: log it once per day, not every 30 seconds.
                if _expired_logged["day"] != today:
                    _expired_logged["day"] = today
                    logger.info("Saved token expired (different day), need fresh login")
        except (json.JSONDecodeError, KeyError) as e:
            logger.warning(f"Could not load saved token: {e}")

    def _save_token(self) -> None:
        """Persist access token for the day."""
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "access_token": self._access_token,
            "timestamp": datetime.now().isoformat(),
        }
        TOKEN_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
        logger.info("Access token saved")

    @property
    def is_authenticated(self) -> bool:
        """
        Check if we have a valid access token.
        The result is cached for 60 seconds. Only an explicit token rejection ends the session.
        A network error or rate limit keeps the last known state.
        """
        if not self._access_token:
            return False
        if time.time() - getattr(self, "_auth_checked_at", 0.0) < 60:
            return getattr(self, "_auth_ok", False)
        try:
            profile = self._kite.profile()
            ok = bool(profile.get("user_id"))
        except Exception as e:
            from kiteconnect.exceptions import TokenException
            if isinstance(e, TokenException):
                self._access_token = None
                self._auth_ok = False
                return False
            logger.warning(f"Kite profile check failed, keeping session: {e}")
            return getattr(self, "_auth_ok", False)
        self._auth_checked_at = time.time()
        self._auth_ok = ok
        if not ok:
            self._access_token = None
        return ok

    def get_login_url(self) -> str:
        """
        Get the Kite login URL.
        User opens this in browser → logs in → gets redirected with request_token.
        """
        return self._kite.login_url()

    def generate_session(self, request_token: str) -> dict:
        """
        Exchange request_token for access_token.

        Args:
            request_token: Token from Kite redirect URL after login.

        Returns:
            Session data with user info.
        """
        try:
            session = self._kite.generate_session(
                request_token, api_secret=self._api_secret
            )
            self._access_token = session["access_token"]
            self._kite.set_access_token(self._access_token)
            self._save_token()

            logger.info(
                f"Authenticated as {session.get('user_name', 'unknown')} "
                f"(ID: {session.get('user_id', 'unknown')})"
            )

            return {
                "success": True,
                "user_id": session.get("user_id"),
                "user_name": session.get("user_name"),
                "email": session.get("email"),
                "broker": session.get("broker", "ZERODHA"),
            }
        except Exception as e:
            logger.error(f"Session generation failed: {e}")
            return {"success": False, "error": str(e)}

    def get_kite(self) -> KiteConnect:
        """
        Get authenticated KiteConnect instance.

        Raises:
            RuntimeError: If not authenticated.
        """
        if not self._access_token:
            raise RuntimeError(
                "Not authenticated. Call get_login_url() → generate_session() first."
            )
        return self._kite

    def get_status(self) -> dict:
        """Get current auth status."""
        status = {
            "api_key": self._api_key[:4] + "****",
            "has_token": bool(self._access_token),
            "token_date": None,
            "authenticated": False,
        }

        if TOKEN_FILE.exists():
            try:
                data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
                status["token_date"] = data.get("date")
            except Exception:
                pass

        if self._access_token:
            try:
                profile = self._kite.profile()
                status["authenticated"] = True
                status["user_id"] = profile.get("user_id")
                status["user_name"] = profile.get("user_name")
            except Exception:
                status["authenticated"] = False
                status["error"] = "Token expired or invalid"

        return status
