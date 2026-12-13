"""FastAPI webhook for the WhatsApp Cloud API.

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000
Set the webhook URL in Meta App Dashboard -> WhatsApp -> Configuration to  https://<your-domain>/webhook
and subscribe to the `messages` field.
"""
import json
import logging

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from . import db, flows
from . import whatsapp as wa
from .config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("rxbot")

app = FastAPI(title="Rx Assistant WhatsApp Bot")
db.init()


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/webhook")
def verify(request: Request):
    """Meta calls this once when you register the webhook."""
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == settings.WA_VERIFY_TOKEN:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(status_code=403, detail="verification failed")


@app.post("/webhook")
async def receive(request: Request, bg: BackgroundTasks):
    raw = await request.body()
    if not wa.verify_signature(raw, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=401, detail="bad signature")
    body = json.loads(raw or b"{}")
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []) or []:
                if db.already_processed(msg["id"]):
                    continue
                # Respond 200 immediately; do slow work (download, AI, PDF) in the background
                bg.add_task(_safe_handle, msg["from"], msg)
    return {"status": "ok"}


async def _safe_handle(sender: str, msg: dict):
    try:
        await flows.handle_message(sender, msg)
    except Exception:
        log.exception("handler error")
        try:
            await wa.send_text(sender, "Something went wrong. Please try again, or send *help*.")
        except Exception:
            pass
