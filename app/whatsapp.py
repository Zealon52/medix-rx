"""Thin async client for the WhatsApp Business Cloud API."""
import hashlib
import hmac
import mimetypes
from pathlib import Path

import httpx

from .config import settings

GRAPH = f"https://graph.facebook.com/{settings.WA_API_VERSION}"
HEADERS = {"Authorization": f"Bearer {settings.WA_TOKEN}"}


def verify_signature(raw_body: bytes, signature_header: str | None) -> bool:
    """Validate X-Hub-Signature-256 so only Meta can call the webhook."""
    if not settings.WA_APP_SECRET:
        return True  # signature check disabled (dev only)
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(settings.WA_APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.split("=", 1)[1])


async def _post_message(payload: dict) -> dict:
    payload = {"messaging_product": "whatsapp", **payload}
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{GRAPH}/{settings.WA_PHONE_NUMBER_ID}/messages", headers=HEADERS, json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"WhatsApp API error {r.status_code}: {r.text}")
        return r.json()


async def send_text(to: str, text: str):
    # WhatsApp text limit is 4096 chars
    return await _post_message({"to": to, "type": "text", "text": {"body": text[:4096]}})


async def send_buttons(to: str, body: str, buttons: list[tuple[str, str]]):
    """buttons: up to 3 (id, title) pairs; titles max 20 chars."""
    return await _post_message({
        "to": to, "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body[:1024]},
            "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": t[:20]}} for i, t in buttons]},
        },
    })


async def upload_media(path: str | Path, mime: str | None = None) -> str:
    path = Path(path)
    mime = mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(
            f"{GRAPH}/{settings.WA_PHONE_NUMBER_ID}/media",
            headers=HEADERS,
            data={"messaging_product": "whatsapp", "type": mime},
            files={"file": (path.name, path.read_bytes(), mime)},
        )
        r.raise_for_status()
        return r.json()["id"]


async def send_document(to: str, media_id: str, filename: str, caption: str = ""):
    return await _post_message({
        "to": to, "type": "document",
        "document": {"id": media_id, "filename": filename, "caption": caption[:1024]},
    })


async def send_document_template(to: str, media_id: str, filename: str, body_params: list[str]):
    """Business-initiated message (works outside the 24h window) using an approved template."""
    return await _post_message({
        "to": to, "type": "template",
        "template": {
            "name": settings.WA_TEMPLATE_NAME,
            "language": {"code": settings.WA_TEMPLATE_LANG},
            "components": [
                {"type": "header", "parameters": [{"type": "document", "document": {"id": media_id, "filename": filename}}]},
                {"type": "body", "parameters": [{"type": "text", "text": p} for p in body_params]},
            ],
        },
    })


async def download_media(media_id: str, dest_dir: Path) -> tuple[Path, str]:
    """Returns (local_path, mime_type)."""
    async with httpx.AsyncClient(timeout=60) as c:
        meta = (await c.get(f"{GRAPH}/{media_id}", headers=HEADERS)).raise_for_status().json()
        mime = meta.get("mime_type", "application/octet-stream")
        ext = mimetypes.guess_extension(mime.split(";")[0].strip()) or ".bin"
        if "ogg" in mime:
            ext = ".ogg"
        data = (await c.get(meta["url"], headers=HEADERS)).raise_for_status().content
    dest = dest_dir / f"{media_id}{ext}"
    dest.write_bytes(data)
    return dest, mime
