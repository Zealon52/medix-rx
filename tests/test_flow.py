"""End-to-end simulation of the doctor conversation with WhatsApp + OpenAI mocked.
Run: python -m tests.test_flow   (needs no network / API keys)"""
import asyncio, json, os, sys, types, tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["ALLOWED_DOCTORS"] = "919000000001"
if "openai" not in sys.modules:  # allow running without the openai package
    m = types.ModuleType("openai"); m.AsyncOpenAI = lambda **k: None; sys.modules["openai"] = m

from PIL import Image, ImageDraw
from app import ai, db, flows, whatsapp as wa
from app.config import settings

DOC, PAT = "919000000001", "919876543210"
sent = []
media_files = {}

async def fake_post(payload): sent.append(payload); return {"messages": [{"id": "x"}]}
async def fake_upload(path, mime=None): return "MEDIA_" + Path(path).name
async def fake_download(mid, dest):
    src = media_files[mid]; out = dest / f"{mid}{src.suffix}"; out.write_bytes(src.read_bytes())
    return out, {".png": "image/png", ".ogg": "audio/ogg"}[src.suffix]
wa._post_message, wa.upload_media, wa.download_media = fake_post, fake_upload, fake_download

RX = {"chief_complaints": ["Fever for 3 days", "Body ache"], "findings": ["Temp 101 F", "Throat congested"],
      "diagnosis": ["Acute pharyngitis"],
      "medications": [
        {"name": "Azithromycin", "strength": "500 mg", "form": "tablet", "dose": "1 tab", "frequency": "1-0-0",
         "duration": "3 days", "route": "oral", "instructions": "after food"},
        {"name": "Paracetamol", "strength": "650 mg", "form": "tablet", "dose": "1 tab", "frequency": "SOS",
         "duration": "", "route": "oral", "instructions": "if temp > 100 F, max 3/day"}],
      "investigations": ["CBC"], "advice": ["Warm saline gargles", "Plenty of fluids"],
      "follow_up": "Review after 3 days", "review_flags": ["Paracetamol duration not stated"]}
async def fake_transcribe(p): return "Doctor: Start Azithromycin 500 once daily for 3 days..."
async def fake_extract(t, p): return json.loads(json.dumps(RX))
async def fake_edit(rx, instr):
    rx = json.loads(json.dumps(rx)); rx["medications"][1]["duration"] = "5 days"; rx["review_flags"] = []; return rx
ai.transcribe, ai.extract_prescription, ai.apply_edit = fake_transcribe, fake_extract, fake_edit

# demo assets: a letterhead and a stamp photo on white paper
tmp = Path(os.environ["DATA_DIR"])
lh = Image.new("RGB", (1240, 1754), "white"); d = ImageDraw.Draw(lh)
d.rectangle([0, 0, 1240, 260], fill=(20, 70, 120)); d.text((80, 90), "SUNRISE CLINIC  |  Dr. Anjali Rao", fill="white")
d.text((80, 150), "MBBS, MD (General Medicine)  -  Banjara Hills, Hyderabad  -  040-1234567", fill="white")
d.rectangle([0, 1640, 1240, 1754], fill=(20, 70, 120)); d.text((80, 1680), "Emergency: 98480 00000", fill="white")
lh.save(tmp / "lh.png")
st = Image.new("RGB", (500, 300), (245, 245, 240)); d = ImageDraw.Draw(st)
d.ellipse([60, 20, 440, 280], outline=(30, 40, 160), width=8); d.text((150, 130), "Dr. ANJALI RAO  Reg 54321", fill=(30, 40, 160))
st.save(tmp / "stamp.png")
(tmp / "v1.ogg").write_bytes(b"OggS-fake")
media_files.update(LH=tmp / "lh.png", ST=tmp / "stamp.png", A1=tmp / "v1.ogg", A2=tmp / "v1.ogg")

n = 0
def txt(t): global n; n += 1; return {"id": f"m{n}", "type": "text", "text": {"body": t}}
def btn(i): global n; n += 1; return {"id": f"m{n}", "type": "interactive", "interactive": {"button_reply": {"id": i}}}
def doc(mid): global n; n += 1; return {"id": f"m{n}", "type": "document", "document": {"id": mid}}
def aud(mid): global n; n += 1; return {"id": f"m{n}", "type": "audio", "audio": {"id": mid}}

async def main():
    db.init()
    script = [txt("hi"), txt("Dr. Anjali Rao"), txt("MBBS, MD (General Medicine)"), txt("TSMC 54321"),
              txt("Sunrise Clinic, Banjara Hills, Hyderabad, 040-1234567"), doc("LH"), doc("ST"),
              txt("new"), txt("Ravi Kumar, 34, M, 9876543210"), btn("consent_yes"),
              aud("A1"), aud("A2"), btn("done"), txt("paracetamol for 5 days"), btn("approve")]
    for m in script:
        before = len(sent)
        await flows.handle_message(DOC, m)
        label = m.get("text", {}).get("body") or m.get("interactive", {}).get("button_reply", {}).get("id") or m["type"]
        print(f"\n>>> DOCTOR: {label}  [state now: {db.get_doctor(DOC)['state']}]")
        for p in sent[before:]:
            body = (p.get("text", {}).get("body") or p.get("interactive", {}).get("body", {}).get("text")
                    or f"<{p['type']}> " + json.dumps(p.get("document") or p.get("template", {}).get("name")))
            print(f"    BOT -> +{p['to']}: {body[:160].replace(chr(10), ' / ')}")
    # patient attempts to use bot
    await flows.handle_message(PAT, txt("hello"))
    print("\n>>> PATIENT hello ->", sent[-1]["text"]["body"][:80])
    import sqlite3; c = sqlite3.connect(settings.DB_PATH); c.row_factory = sqlite3.Row
    v = c.execute("SELECT id,status,pdf_path FROM visits").fetchone()
    print("\nVISIT:", dict(v))
    assert any(p["to"] == PAT and p["type"] == "document" for p in sent)
    assert v["status"] == "SENT"
    Path("/home/user/workspace/rxbot_test_output.pdf").write_bytes(Path(v["pdf_path"]).read_bytes())
    print("ALL CHECKS PASSED")

asyncio.run(main())
