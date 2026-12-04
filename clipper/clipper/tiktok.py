"""Free TikTok posting with your own TikTok developer app: clips land in the account's TikTok inbox as drafts.

Why drafts: TikTok keeps public posting for apps that pass its audit. An app that hasn't can still send
videos to the creator's inbox ("Upload" mode, scope video.upload); you open TikTok, paste the caption and
press Post. No paid service needed. Limits from TikTok: 5 drafts waiting per account per 24 hours.

Setup (once): developers.tiktok.com -> create an app -> Sandbox -> add Login Kit (platform: Desktop,
redirect URIs http://127.0.0.1:8770/tiktok/callback/ and http://localhost:8770/tiktok/callback/) and
Content Posting API -> add both TikTok accounts as target users. Put the Client key and secret in .env
(.\\clip.cmd -SetKey -Provider tiktok), then Connect TikTok on each profile in Settings.

Tokens live in data/tiktok_accounts.json (git-ignored; never share it).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCOPES = "user.info.basic,video.upload"
HOST_OK = re.compile(r"^(127\.0\.0\.1|localhost):\d{2,5}$")
REASONS = {
    "file_format_check_failed": "TikTok didn't accept the video format",
    "duration_check_failed": "the clip is too long or too short for TikTok",
    "frame_rate_check_failed": "TikTok didn't accept the frame rate",
    "picture_size_check_failed": "TikTok didn't accept the video size",
    "internal": "TikTok had an internal error; try again",
    "publish_cancelled": "the draft was cancelled in TikTok",
    "auth_removed": "the account disconnected the app; connect TikTok again",
    "spam_risk_too_many_posts": "TikTok's daily posting limit for this account was reached",
    "spam_risk_user_banned_from_posting": "TikTok has blocked this account from posting",
    "spam_risk_text": "TikTok flagged the text as spam",
    "spam_risk": "TikTok flagged this as spam",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TikTokError(RuntimeError):
    pass


class TikTokBusy(TikTokError):
    """The account already has 5 drafts waiting: not a failure, try again later."""


class TikTokAuth(TikTokError):
    """The connection is gone or expired: the profile has to be connected again."""


class TikTok:
    def __init__(self, data: Path, lock: threading.Lock | None = None):
        self.path = data / "tiktok_accounts.json"
        self.lock = lock or threading.Lock()
        self.api = (os.environ.get("CLIPPER_TIKTOK_API") or "https://open.tiktokapis.com/v2").rstrip("/")
        self.auth_base = os.environ.get("CLIPPER_TIKTOK_AUTH") or "https://www.tiktok.com/v2/auth/authorize/"
        self.pending: dict[str, dict] = {}

    # ---------- app keys and saved accounts
    @staticmethod
    def client() -> tuple[str, str]:
        return os.environ.get("TIKTOK_CLIENT_KEY", "").strip(), os.environ.get("TIKTOK_CLIENT_SECRET", "").strip()

    def configured(self) -> bool:
        return all(self.client())

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8")).get("accounts", {})
        except (OSError, ValueError, AttributeError):
            return {}

    def _save(self, accounts: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"accounts": accounts}, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    def connected(self, profile_id: str) -> bool:
        a = self._load().get(profile_id)
        return bool(a and a.get("refresh_token"))

    def public(self) -> dict:
        """What the dashboard may show: never the tokens."""
        out = {}
        for pid, a in self._load().items():
            out[pid] = {"name": a.get("display_name") or "", "username": a.get("username") or "",
                        "connected_at": a.get("connected_at"), "reconnect_by": a.get("refresh_expires_at")}
        return {"configured": self.configured(), "accounts": out}

    def disconnect(self, profile_id: str) -> None:
        with self.lock:
            accounts = self._load()
            a = accounts.pop(profile_id, None)
            self._save(accounts)
        if a and a.get("access_token"):
            key, secret = self.client()
            try:  # tell TikTok too; the local copy is gone either way
                self._form("/oauth/revoke/", {"client_key": key, "client_secret": secret, "token": a["access_token"]})
            except TikTokError:
                pass

    # ---------- connecting (OAuth with PKCE, as TikTok requires for desktop apps)
    @staticmethod
    def redirect_for(host: str) -> str:
        if not HOST_OK.match(host or ""):
            raise ValueError("Open the dashboard at http://127.0.0.1:8770 to connect TikTok")
        return f"http://{host}/tiktok/callback/"

    def start(self, profile_id: str, host: str) -> str:
        if not self.configured():
            raise ValueError("Add your TikTok app keys first: .\\clip.cmd -SetKey -Provider tiktok")
        redirect = self.redirect_for(host)
        verifier = secrets.token_urlsafe(48)[:64]
        state = secrets.token_urlsafe(16)
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if now - v["at"] < 900}
        self.pending[state] = {"profile_id": profile_id, "verifier": verifier, "redirect": redirect, "at": now}
        challenge = hashlib.sha256(verifier.encode()).hexdigest()  # TikTok's desktop flow uses the hex digest
        q = {"client_key": self.client()[0], "scope": os.environ.get("TIKTOK_SCOPES") or SCOPES, "response_type": "code",
             "redirect_uri": redirect, "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
        return self.auth_base + "?" + urllib.parse.urlencode(q)

    def finish(self, state: str, code: str) -> tuple[str, dict]:
        p = self.pending.pop(state or "", None)
        if not p or time.time() - p["at"] > 900:
            raise ValueError("That TikTok sign-in link expired. Click Connect TikTok again.")
        key, secret = self.client()
        tok = self._form("/oauth/token/", {"client_key": key, "client_secret": secret, "code": code,
                                           "grant_type": "authorization_code", "redirect_uri": p["redirect"],
                                           "code_verifier": p["verifier"]})
        if "video.upload" not in (tok.get("scope") or ""):
            raise ValueError("TikTok didn't grant video uploads. Add the Content Posting API to your app and connect again.")
        acc = self._tokens({}, tok)
        try:
            u = self._json("GET", "/user/info/?fields=open_id,display_name,avatar_url", acc["access_token"])
            info = (u.get("data") or {}).get("user") or {}
            acc["display_name"] = info.get("display_name") or ""
            acc["username"] = info.get("username") or ""
        except TikTokError:
            pass
        acc["connected_at"] = utcnow().isoformat(timespec="seconds")
        with self.lock:
            accounts = self._load()
            accounts[p["profile_id"]] = acc
            self._save(accounts)
        return p["profile_id"], acc

    @staticmethod
    def _tokens(acc: dict, tok: dict) -> dict:
        now = utcnow()
        return {**acc, "open_id": tok.get("open_id") or acc.get("open_id"), "scope": tok.get("scope") or acc.get("scope", ""),
                "access_token": tok["access_token"], "refresh_token": tok.get("refresh_token") or acc.get("refresh_token"),
                "expires_at": (now + timedelta(seconds=int(tok.get("expires_in") or 7200))).isoformat(timespec="seconds"),
                "refresh_expires_at": (now + timedelta(seconds=int(tok.get("refresh_expires_in") or 180 * 86400))).isoformat(timespec="seconds")}

    def token(self, profile_id: str) -> str:
        """A working access token, refreshed when it's about to expire (TikTok rotates the refresh token each time)."""
        with self.lock:
            accounts = self._load()
            a = accounts.get(profile_id)
            if not a or not a.get("refresh_token"):
                raise TikTokAuth("TikTok isn't connected for this profile")
            exp = datetime.fromisoformat(a["expires_at"]) if a.get("expires_at") else utcnow()
            if exp - utcnow() > timedelta(minutes=10):
                return a["access_token"]
            key, secret = self.client()
            try:
                tok = self._form("/oauth/token/", {"client_key": key, "client_secret": secret, "grant_type": "refresh_token",
                                                   "refresh_token": a["refresh_token"]})
            except TikTokError as e:
                raise TikTokAuth(f"TikTok sign-in expired ({e}); connect TikTok again in Settings") from None
            accounts[profile_id] = self._tokens(a, tok)
            self._save(accounts)
            return accounts[profile_id]["access_token"]

    # ---------- posting
    def upload_draft(self, profile_id: str, video: Path) -> str:
        """Send the clip to the account's TikTok inbox. Returns TikTok's publish_id."""
        token = self.token(profile_id)
        size = video.stat().st_size
        mb = 1_000_000
        if size <= 64 * mb:
            chunk, count = size, 1
        else:
            chunk = 10 * mb
            count = size // chunk  # the last chunk takes the leftover bytes
        init = self._json("POST", "/post/publish/inbox/video/init/", token, {"source_info": {
            "source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}})
        data = init.get("data") or {}
        url, pid = data.get("upload_url"), data.get("publish_id")
        if not url or not pid:
            raise TikTokError("TikTok didn't return an upload link")
        with video.open("rb") as f:
            for i in range(count):
                start = i * chunk
                end = size - 1 if i == count - 1 else start + chunk - 1
                f.seek(start)
                body = f.read(end - start + 1)
                req = urllib.request.Request(url, data=body, method="PUT", headers={
                    "Content-Type": "video/mp4", "Content-Length": str(len(body)),
                    "Content-Range": f"bytes {start}-{end}/{size}"})
                try:
                    with urllib.request.urlopen(req, timeout=600) as r:
                        if r.status not in (200, 201, 206):
                            raise TikTokError(f"upload chunk got HTTP {r.status}")
                except urllib.error.HTTPError as e:
                    raise TikTokError(f"video upload to TikTok failed (HTTP {e.code})") from None
                except urllib.error.URLError as e:
                    raise TikTokError(f"can't reach TikTok ({e.reason})") from None
        return pid

    def status(self, profile_id: str, publish_id: str, handle: str = "") -> dict:
        """{"state": pending|inbox|done|failed, "url", "error"}"""
        d = (self._json("POST", "/post/publish/status/fetch/", self.token(profile_id), {"publish_id": publish_id}).get("data") or {})
        st = str(d.get("status") or "").upper()
        if st == "FAILED":
            why = str(d.get("fail_reason") or "")
            return {"state": "failed", "url": None, "error": REASONS.get(why, why or "TikTok reported a failure")}
        if st == "PUBLISH_COMPLETE":
            ids = d.get("publicaly_available_post_id") or d.get("publicly_available_post_id") or []
            h = handle.lstrip("@")
            url = f"https://www.tiktok.com/@{h}/video/{ids[0]}" if ids and h else None
            return {"state": "done", "url": url, "error": None}
        if st == "SEND_TO_USER_INBOX":
            return {"state": "inbox", "url": None, "error": None}
        return {"state": "pending", "url": None, "error": None}

    # ---------- HTTP
    def _form(self, path: str, fields: dict) -> dict:
        body = urllib.parse.urlencode(fields).encode()
        d = self._send(urllib.request.Request(self.api + path, data=body, method="POST",
                                              headers={"Content-Type": "application/x-www-form-urlencoded"}))
        if d.get("error") and not d.get("access_token") and path != "/oauth/revoke/":
            err = d["error"] if isinstance(d["error"], str) else (d["error"].get("code") or "")
            if err and err != "ok":
                raise TikTokError(f"{err}: {str(d.get('error_description') or '')[:200]}".strip(": "))
        return d

    def _json(self, method: str, path: str, token: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(self.api + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"})
        d = self._send(req)
        err = d.get("error") if isinstance(d.get("error"), dict) else {}
        if err.get("code") and err["code"] != "ok":
            self._raise(err["code"], err.get("message") or "")
        return d

    def _send(self, req) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                d = json.loads(e.read().decode() or "{}")
            except ValueError:
                d = {}
            err = d.get("error")
            code = err.get("code") if isinstance(err, dict) else err
            msg = (err.get("message") if isinstance(err, dict) else d.get("error_description")) or ""
            self._raise(code or f"http_{e.code}", msg)
        except urllib.error.URLError as e:
            raise TikTokError(f"can't reach TikTok ({e.reason})") from None
        except ValueError:
            raise TikTokError("TikTok sent something that isn't JSON") from None

    @staticmethod
    def _raise(code: str, msg: str):
        if code == "spam_risk_too_many_pending_share":
            raise TikTokBusy("this TikTok account already has 5 drafts waiting; post or delete some in the app")
        if code in ("access_token_invalid", "scope_not_authorized", "invalid_grant", "auth_removed"):
            raise TikTokAuth(f"TikTok connection problem ({code}); connect TikTok again in Settings")
        if code == "rate_limit_exceeded":
            raise TikTokBusy("TikTok rate limit; trying again shortly")
        raise TikTokError(f"{code}{': ' + msg[:200] if msg else ''}")
