"""Brand kit: uploaded images and templates (watermark, follow text at the end, outro card, caption colours).

  data/brand/brand.json   {"assets": [...], "templates": [...], "default": "<template id>" | null}
  data/brand/assets/      the uploaded images

A campaign can pick a template (`template_id`); otherwise the default template is used.
Nothing here posts anything: templates are burned into the rendered MP4.
"""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

POSITIONS = {  # x, y of the watermark's top-left corner on the 1080x1920 frame; chosen to dodge TikTok/Reels UI
    "top-left": (48, 210), "top-right": (None, 210), "middle-left": (48, 860), "bottom-left": (48, 1380),
    "top-center": ("center", 210),
}
HIGHLIGHTS = {"yellow": "&H0000E5FF&", "green": "&H0060E070&", "cyan": "&H00F0E040&", "pink": "&H00B469FF&",
              "orange": "&H00008CFF&", "white": "&H00FFFFFF&"}
HOOK_STYLES = {"light": ("&H00111111&", "&H00FFFFFF&"), "dark": ("&H00FFFFFF&", "&H00111111&"),
               "yellow": ("&H00111111&", "&H0000E5FF&")}  # (text colour, box colour), BGR

# Recommended starting template: small handle watermark, a short follow prompt over the last seconds,
# no separate outro card (end cards lower completion rate, which the feeds reward).
RECOMMENDED = {
    "name": "Recommended",
    "watermark": {"type": "text", "asset_id": None, "text": "@yourhandle", "position": "top-left", "size_pct": 16, "opacity": 0.7},
    "end_text": {"enabled": True, "text": "Follow @yourhandle for more", "seconds": 3},
    "outro": {"enabled": False, "seconds": 1.5, "asset_id": None, "text": "Follow for part 2", "background": "#000000"},
    "highlight": "yellow", "hook_style": "light",
}

MAGIC = {b"\x89PNG": "png", b"\xff\xd8\xff": "jpg", b"RIFF": "webp"}
MAX_BYTES = 8 * 1024 * 1024


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Brand:
    def __init__(self, data: Path, lock=None):
        self.root = data / "brand"
        self.path = self.root / "brand.json"
        self.lock = lock

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return {"assets": d.get("assets", []), "templates": d.get("templates", []), "default": d.get("default")}

    def _save(self, d: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".brand.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def _locked(self, fn):
        if self.lock is None:
            return fn()
        with self.lock:
            return fn()

    # ---------- assets
    def add_asset(self, raw: bytes, name: str) -> dict:
        if len(raw) > MAX_BYTES:
            raise ValueError("Images must be under 8 MB")
        ext = next((e for m, e in MAGIC.items() if raw.startswith(m)), None)
        if ext == "webp" and raw[8:12] != b"WEBP":
            ext = None
        if not ext:
            raise ValueError("Upload a PNG, JPG or WebP image (PNG with transparency works best for logos)")
        aid = uuid.uuid4().hex[:10]
        (self.root / "assets").mkdir(parents=True, exist_ok=True)
        f = self.root / "assets" / f"{aid}.{ext}"
        f.write_bytes(raw)
        w = h = None
        try:
            from .media import probe
            m = probe(f)
            w, h = m.get("width"), m.get("height")
        except Exception:
            pass
        asset = {"id": aid, "name": (re.sub(r"[^\w .()-]", "", name or "")[:60] or f"image.{ext}"),
                 "file": f.name, "width": w, "height": h, "bytes": len(raw), "added_at": now()}

        def go():
            d = self.load()
            d["assets"].append(asset)
            self._save(d)
            return asset
        return self._locked(go)

    def delete_asset(self, aid: str) -> None:
        def go():
            d = self.load()
            a = next((x for x in d["assets"] if x["id"] == aid), None)
            if not a:
                raise KeyError("Image not found")
            used = [t["name"] for t in d["templates"] if aid in ((t.get("watermark") or {}).get("asset_id"), (t.get("outro") or {}).get("asset_id"))]
            if used:
                raise ValueError("Used by template " + ", ".join(used) + ". Change it there first.")
            d["assets"] = [x for x in d["assets"] if x["id"] != aid]
            self._save(d)
            # the file stays on disk (deleting is off in your folders); it's no longer listed or used
        self._locked(go)

    def asset_path(self, aid: str | None) -> Path | None:
        if not aid:
            return None
        a = next((x for x in self.load()["assets"] if x["id"] == aid), None)
        p = self.root / "assets" / a["file"] if a else None
        return p if p and p.is_file() else None

    # ---------- templates
    def clean_template(self, body: dict, d: dict) -> dict:
        name = str(body.get("name") or "").strip()[:60]
        if not name:
            raise ValueError("Give the template a name")
        ids = {a["id"] for a in d["assets"]}
        wm = body.get("watermark") or {}
        wtype = wm.get("type") if wm.get("type") in ("none", "image", "text") else "none"
        if wtype == "image" and wm.get("asset_id") not in ids:
            raise ValueError("Pick an uploaded image for the watermark")
        if wtype == "text" and not str(wm.get("text") or "").strip():
            raise ValueError("Type the watermark text (e.g. your @handle)")
        pos = wm.get("position") if wm.get("position") in POSITIONS else "top-left"
        def num(v, lo, hi, default):
            try:
                return max(lo, min(hi, float(v)))
            except (TypeError, ValueError):
                return default
        et = body.get("end_text") or {}
        ou = body.get("outro") or {}
        if ou.get("enabled") and ou.get("asset_id") and ou["asset_id"] not in ids:
            raise ValueError("Pick an uploaded image for the outro, or leave it on text only")
        bg = str(ou.get("background") or "#000000")
        if not re.match(r"^#[0-9a-fA-F]{6}$", bg):
            raise ValueError("Outro background must be a colour like #000000")
        tid = str(body.get("id") or "")
        if not any(t["id"] == tid for t in d["templates"]):
            tid = uuid.uuid4().hex[:8]
        return {
            "id": tid, "name": name,
            "watermark": {"type": wtype, "asset_id": wm.get("asset_id") if wtype == "image" else None,
                          "text": str(wm.get("text") or "").strip()[:40], "position": pos,
                          "size_pct": int(num(wm.get("size_pct"), 6, 40, 16)), "opacity": round(num(wm.get("opacity"), 0.2, 1, 0.7), 2)},
            "end_text": {"enabled": bool(et.get("enabled")), "text": str(et.get("text") or "").strip()[:60],
                         "seconds": num(et.get("seconds"), 1, 8, 3)},
            "outro": {"enabled": bool(ou.get("enabled")), "seconds": num(ou.get("seconds"), 0.5, 5, 1.5),
                      "asset_id": ou.get("asset_id") or None, "text": str(ou.get("text") or "").strip()[:60], "background": bg},
            "language": body.get("language") if re.match(r"^[a-z]{2}$", str(body.get("language") or "")) else "",
            "highlight": body.get("highlight") if body.get("highlight") in HIGHLIGHTS else "yellow",
            "hook_style": body.get("hook_style") if body.get("hook_style") in HOOK_STYLES else "light",
            "updated_at": now(),
        }

    def save_template(self, body: dict) -> dict:
        def go():
            d = self.load()
            t = self.clean_template(body, d)
            d["templates"] = [x for x in d["templates"] if x["id"] != t["id"]] + [t]
            if body.get("make_default") or not d.get("default"):
                d["default"] = t["id"]
            self._save(d)
            return t
        return self._locked(go)

    def delete_template(self, tid: str) -> None:
        def go():
            d = self.load()
            if not any(t["id"] == tid for t in d["templates"]):
                raise KeyError("Template not found")
            d["templates"] = [t for t in d["templates"] if t["id"] != tid]
            if d.get("default") == tid:
                d["default"] = d["templates"][0]["id"] if d["templates"] else None
            self._save(d)
        self._locked(go)

    def set_default(self, tid: str | None) -> None:
        def go():
            d = self.load()
            if tid and not any(t["id"] == tid for t in d["templates"]):
                raise KeyError("Template not found")
            d["default"] = tid or None
            self._save(d)
        self._locked(go)

    def resolve(self, template_id: str | None, language: str | None = None) -> dict | None:
        """Render-ready template with image paths, or None. template_id: an id, "none", or None for automatic:
        the template set for the project's language (e.g. Spanish -> @colmadoclips), else the default."""
        if template_id == "none":
            return None
        d = self.load()
        if not template_id and language:
            template_id = next((x["id"] for x in d["templates"] if x.get("language") == language), None)
        t = next((x for x in d["templates"] if x["id"] == (template_id or d.get("default"))), None)
        if not t:
            return None
        wm, ou = dict(t["watermark"]), dict(t["outro"])
        wm["image"] = self.asset_path(wm.get("asset_id")) if wm.get("type") == "image" else None
        if wm.get("type") == "image" and wm["image"] is None:
            wm["type"] = "none"
        ou["image"] = self.asset_path(ou.get("asset_id"))
        return {**t, "watermark": wm, "outro": ou}
