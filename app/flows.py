"""Conversation state machine for doctors.

States
  ONBOARD_NAME -> ONBOARD_QUAL -> ONBOARD_REG -> ONBOARD_CLINIC -> ONBOARD_LETTERHEAD -> ONBOARD_STAMP -> IDLE
  IDLE --"new"--> VISIT_PATIENT --(typed details)--> VISIT_CONSENT --(yes)--> RECORDING
                         --(voice note)--> VISIT_PATIENT_CONFIRM --(yes)--> VISIT_CONSENT
  RECORDING --voice notes...--> "done" --> (transcribe + extract + PDF) --> REVIEW
  REVIEW --approve--> send to patient --> IDLE
         --edit (text or voice)--> REVIEW (regenerated)
         --cancel--> IDLE
"""
import asyncio
import json
import logging
import re
from pathlib import Path

from . import ai, db, layout, pdf
from . import whatsapp as wa
from .config import settings

log = logging.getLogger("rxbot.flows")

HELP = (
    "*Rx Assistant commands*\n"
    "• *new* – start a patient visit\n"
    "• *done* – finish recording & create prescription\n"
    "• *cancel* – cancel the current visit\n"
    "• *setup* – change your profile, letterhead or stamp\n"
    "• *profile* – show your saved profile"
)


async def handle_message(sender: str, msg: dict):
    """Entry point for every inbound WhatsApp message."""
    if settings.ALLOWED_DOCTORS and sender not in settings.ALLOWED_DOCTORS:
        await wa.send_text(sender, "This number is used by your doctor to send prescriptions. "
                                   "For queries, please contact the clinic directly.")
        return

    doctor = db.get_doctor(sender)
    if not doctor:  # first contact: greet and start onboarding
        db.create_doctor(sender)
        return await wa.send_text(sender, "👋 Welcome to Rx Assistant. I turn your spoken consultation into a "
                                          "prescription on your letterhead and send it to the patient.\n\n"
                                          "One-time setup first. What is your *full name*? (without 'Dr.')")
    mtype = msg.get("type")
    text = (msg.get("text", {}).get("body") or "").strip()
    button_id = (msg.get("interactive", {}).get("button_reply", {}) or {}).get("id", "")
    cmd = (button_id or text).lower()
    state = doctor["state"]

    # ---- global commands ----
    if cmd in ("help", "menu", "hi", "hello") and not state.startswith("ONBOARD"):
        return await wa.send_text(sender, HELP)
    if cmd == "setup":
        db.update_doctor(sender, state="ONBOARD_NAME", state_data={})
        return await wa.send_text(sender, "Let's set up your profile.\n\nWhat is your *full name* as it should "
                                          "appear on prescriptions? (without 'Dr.')")
    if cmd == "profile":
        return await wa.send_text(sender, _profile_text(doctor))
    if cmd == "cancel":
        vid = db.state_data(doctor).get("visit_id")
        if vid:
            db.update_visit(vid, status="CANCELLED")
        db.update_doctor(sender, state="IDLE" if doctor.get("stamp_path") else doctor["state"], state_data={})
        return await wa.send_text(sender, "Cancelled. Send *new* to start another visit.")

    handler = HANDLERS.get(state.split(":")[0], _idle)
    await handler(sender, doctor, msg, mtype, text, cmd)


# ---------------- onboarding ----------------
async def _onboard_name(s, d, msg, mtype, text, cmd):
    if not text:
        return await wa.send_text(s, "Please type your full name.")
    name = re.sub(r"^dr\.?\s*", "", text, flags=re.I)
    db.update_doctor(s, name=name, state="ONBOARD_QUAL")
    await wa.send_text(s, f"Thanks Dr. {name}. Your *qualifications*? (e.g. MBBS, MD – General Medicine)")


async def _onboard_qual(s, d, msg, mtype, text, cmd):
    db.update_doctor(s, qualification=text, state="ONBOARD_REG")
    await wa.send_text(s, "Your *medical registration number* (with council, e.g. TSMC 12345)?\n"
                          "_This is mandatory on prescriptions._")


async def _onboard_reg(s, d, msg, mtype, text, cmd):
    db.update_doctor(s, reg_no=text, state="ONBOARD_CLINIC")
    await wa.send_text(s, "Clinic *name, address and phone* (one message)?")


async def _onboard_clinic(s, d, msg, mtype, text, cmd):
    db.update_doctor(s, clinic=text, state="ONBOARD_LETTERHEAD")
    await wa.send_text(s, "Now send your *letterhead* — a scan/photo of a *blank* A4 letterhead page.\n\n"
                          "Tip: send it as a *Document* (📎 → Document) so WhatsApp doesn't compress it. "
                          "PNG or JPG please. Send *skip* to use a plain text header.")


async def _onboard_letterhead(s, d, msg, mtype, text, cmd):
    if cmd == "skip":
        db.update_doctor(s, letterhead_path=None, state="ONBOARD_STAMP")
    else:
        path = await _save_image(s, msg, mtype, f"letterhead_{s}")
        if not path:
            return
        db.update_doctor(s, letterhead_path=str(path), state="ONBOARD_STAMP")
        lay = await asyncio.to_thread(layout.get_layout, path) if settings.LETTERHEAD_AUTODETECT else None
        found = layout.describe(lay)
        if found:
            await wa.send_text(s, f"🔎 I found these pre-printed fields on your letterhead: *{found}*. "
                                  "I'll fill them in automatically.")
    await wa.send_text(s, "Great. Finally, send a clear photo of your *stamp with signature* on white paper. "
                          "I'll remove the paper background automatically.")


async def _onboard_stamp(s, d, msg, mtype, text, cmd):
    path = await _save_image(s, msg, mtype, f"stamp_raw_{s}")
    if not path:
        return
    clean = pdf.make_stamp_transparent(path, settings.DATA_DIR / "assets" / f"stamp_{s}.png")
    db.update_doctor(s, stamp_path=str(clean), state="IDLE", state_data={})
    d = db.get_doctor(s)
    # send a sample so the doctor can check the layout
    sample = pdf.build_prescription_pdf(
        d, {"id": "SAMPLE", "patient_name": "Sample Patient", "patient_age": "30", "patient_sex": "M"},
        {"chief_complaints": ["Fever x 2 days"], "findings": ["Temp 100.4 F"], "diagnosis": ["Viral fever"],
         "medications": [{"name": "Paracetamol", "strength": "650 mg", "form": "tablet", "dose": "1 tab",
                          "frequency": "1-1-1", "duration": "3 days", "route": "oral", "instructions": "after food"}],
         "investigations": [], "advice": ["Plenty of fluids"], "follow_up": "After 3 days if fever persists",
         "review_flags": []},
        settings.DATA_DIR / "pdf" / f"sample_{s}.pdf")
    mid = await wa.upload_media(sample, "application/pdf")
    await wa.send_document(s, mid, "Sample_Prescription.pdf", "Here's how your prescriptions will look.")
    await wa.send_text(s, "✅ Setup complete! If anything looks misplaced on your letterhead, send *setup* to redo it "
                          "(a clean, blank A4 scan works best).\n\n" + HELP)


async def _save_image(s, msg, mtype, stem) -> Path | None:
    media = msg.get("image") if mtype == "image" else msg.get("document") if mtype == "document" else None
    if not media:
        await wa.send_text(s, "Please send an image (PNG/JPG), as a photo or as a document.")
        return None
    path, mime = await wa.download_media(media["id"], settings.DATA_DIR / "assets")
    if not mime.startswith("image/"):
        path.unlink(missing_ok=True)
        await wa.send_text(s, "That file isn't an image. Please send a PNG or JPG "
                              "(if your letterhead is a PDF, take a screenshot of it).")
        return None
    final = path.with_name(stem + path.suffix)
    path.replace(final)
    return final


# ---------------- visits ----------------
async def _idle(s, d, msg, mtype, text, cmd):
    if not d.get("stamp_path"):
        db.update_doctor(s, state="ONBOARD_NAME")
        return await wa.send_text(s, "👋 Welcome to Rx Assistant. I turn your spoken consultation into a "
                                     "prescription on your letterhead and send it to the patient.\n\n"
                                     "First, a one-time setup. What is your *full name*? (without 'Dr.')")
    if cmd in ("new", "visit", "new_visit"):
        db.update_doctor(s, state="VISIT_PATIENT", state_data={})
        return await wa.send_text(s, "New visit. Send the patient details as a *voice note* "
                                     "(say name, age, sex and WhatsApp number) or type them in one line:\n"
                                     "*Name, Age, Sex, WhatsApp number*\n\n"
                                     "e.g. _Ravi Kumar, 34, M, 9876543210_")
    if mtype == "audio":
        return await wa.send_text(s, "Send *new* first to start a visit, then send your voice notes.")
    await wa.send_text(s, HELP)


def _parse_patient(text: str) -> dict | None:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) < 4:
        return None
    name, age, sex, phone = parts[0], parts[1], parts[2].upper()[:1], re.sub(r"\D", "", parts[3])
    if len(phone) == 10:  # assume India if no country code
        phone = "91" + phone
    if not name or len(phone) < 11:
        return None
    return {"patient_name": name, "patient_age": age, "patient_sex": sex, "patient_phone": phone}


async def _ask_consent(s, p):
    vid = db.create_visit(s, **p)
    db.update_doctor(s, state="VISIT_CONSENT", state_data={"visit_id": vid})
    await wa.send_buttons(s, f"Patient: *{p['patient_name']}* ({p['patient_age']}/{p['patient_sex']}), "
                             f"+{p['patient_phone']}\n\nHas the patient *consented* to this consultation being "
                             f"recorded and to receiving the prescription on WhatsApp?",
                          [("consent_yes", "Yes, consented"), ("cancel", "No / Cancel")])


def _patient_from_voice(d: dict) -> tuple[dict | None, list[str]]:
    """Normalise the AI-extracted details; returns (patient or None, list of missing fields)."""
    phone = re.sub(r"\D", "", d.get("phone") or "")
    if len(phone) == 10:
        phone = "91" + phone
    if len(phone) == 11 and phone.startswith("0"):
        phone = "91" + phone[1:]
    missing = [label for label, ok in (("name", bool((d.get("name") or "").strip())),
                                       ("age", bool((d.get("age") or "").strip())),
                                       ("sex", bool(d.get("sex"))),
                                       ("10-digit mobile number", 11 <= len(phone) <= 15)) if not ok]
    if missing:
        return None, missing
    return {"patient_name": d["name"].strip(), "patient_age": d["age"].strip(),
            "patient_sex": d["sex"], "patient_phone": phone}, []


async def _transcribe_voice(msg) -> str:
    path, _ = await wa.download_media(msg["audio"]["id"], settings.DATA_DIR / "audio")
    try:
        return await ai.transcribe(path)
    finally:
        if settings.DELETE_AUDIO_AFTER_TRANSCRIBE:
            Path(path).unlink(missing_ok=True)


async def _visit_patient(s, d, msg, mtype, text, cmd):
    if mtype == "audio":  # doctor speaks the patient details
        try:
            heard = await _transcribe_voice(msg)
            p, missing = _patient_from_voice(await ai.parse_patient_details(heard))
        except Exception:
            log.exception("voice patient details failed")
            return await wa.send_text(s, "Sorry, I couldn't process that voice note. Please try again or type: "
                                         "*Name, Age, Sex, WhatsApp number*")
        if not p:
            return await wa.send_text(s, f"I heard: _{heard[:200]}_\n\nBut I couldn't get the patient's "
                                         f"*{', '.join(missing)}*. Please send the voice note again, or type "
                                         f"*Name, Age, Sex, WhatsApp number*.")
        db.update_doctor(s, state="VISIT_PATIENT_CONFIRM", state_data={"pending": p})
        return await wa.send_buttons(
            s, f"I heard:\n*{p['patient_name']}*, {p['patient_age']}, {p['patient_sex']}\n"
               f"WhatsApp: *+{p['patient_phone']}*\n\nIs this correct? Check the number carefully. "
               f"(Or type the corrected details: _Name, Age, Sex, Number_)",
            [("patient_ok", "Yes, correct"), ("patient_redo", "Re-enter")])
    p = _parse_patient(text)
    if not p:
        return await wa.send_text(s, "I couldn't read that. Send a voice note, or type: "
                                     "*Name, Age, Sex, WhatsApp number*")
    await _ask_consent(s, p)


async def _visit_patient_confirm(s, d, msg, mtype, text, cmd):
    if cmd == "patient_ok":
        return await _ask_consent(s, db.state_data(d)["pending"])
    if cmd == "patient_redo" or mtype == "audio":
        db.update_doctor(s, state="VISIT_PATIENT", state_data={})
        if mtype == "audio":
            return await _visit_patient(s, db.get_doctor(s), msg, mtype, text, cmd)
        return await wa.send_text(s, "OK. Send the patient details again, as a voice note or typed: "
                                     "*Name, Age, Sex, WhatsApp number*")
    p = _parse_patient(text)  # typed correction
    if not p:
        return await wa.send_text(s, "Tap *Yes, correct*, or type: *Name, Age, Sex, WhatsApp number*")
    await _ask_consent(s, p)


async def _visit_consent(s, d, msg, mtype, text, cmd):
    if cmd not in ("consent_yes", "yes", "y"):
        return await wa.send_buttons(s, "Please confirm consent to continue.",
                                     [("consent_yes", "Yes, consented"), ("cancel", "No / Cancel")])
    vid = db.state_data(d)["visit_id"]
    db.update_visit(vid, consent=1)
    db.update_doctor(s, state="RECORDING", state_data={"visit_id": vid})
    await wa.send_text(s, "🎙️ *Recording.* Hold the mic and speak naturally during the visit — you can send "
                          "several voice notes. Mention diagnosis, medicines with dose/frequency/duration, "
                          "tests and follow-up.\n\nSend *done* when finished.")


async def _recording(s, d, msg, mtype, text, cmd):
    vid = db.state_data(d)["visit_id"]
    visit = db.get_visit(vid)
    if mtype == "audio":
        path, _ = await wa.download_media(msg["audio"]["id"], settings.DATA_DIR / "audio")
        paths = json.loads(visit["audio_paths"]) + [str(path)]
        db.update_visit(vid, audio_paths=paths)
        return await wa.send_buttons(s, f"Got voice note {len(paths)}. Send more, or tap *Done*.",
                                     [("done", "Done"), ("cancel", "Cancel visit")])
    if cmd != "done":
        return await wa.send_text(s, "Send voice notes, then *done*. (Typed notes aren't supported here — "
                                     "you can type corrections at the review step.)")
    paths = json.loads(visit["audio_paths"])
    if not paths:
        return await wa.send_text(s, "No voice notes received yet.")

    await wa.send_text(s, "⏳ Transcribing and preparing the prescription…")
    try:
        parts = [await ai.transcribe(p) for p in paths]
        transcript = "\n".join(parts)
        if settings.DELETE_AUDIO_AFTER_TRANSCRIBE:
            for p in paths:
                Path(p).unlink(missing_ok=True)
        patient = {k: visit[k] for k in ("patient_name", "patient_age", "patient_sex")}
        rx = await ai.extract_prescription(transcript, patient)
    except Exception as e:  # keep the visit so the doctor can retry with "done"
        log.exception("AI processing failed")
        return await wa.send_text(s, f"Sorry, processing failed ({type(e).__name__}). Send *done* to retry.")
    db.update_visit(vid, transcript=transcript, rx_json=rx)
    await _send_draft(s, vid)


async def _send_draft(s, vid):
    d, v = db.get_doctor(s), db.get_visit(vid)
    rx = json.loads(v["rx_json"])
    out = pdf.build_prescription_pdf(d, v, rx, settings.DATA_DIR / "pdf" / f"{vid}.pdf")
    db.update_visit(vid, pdf_path=str(out), status="REVIEW")
    db.update_doctor(s, state="REVIEW", state_data={"visit_id": vid})
    mid = await wa.upload_media(out, "application/pdf")
    await wa.send_document(s, mid, f"{vid}_DRAFT.pdf", "Draft – not yet sent to patient")
    await wa.send_buttons(
        s, pdf.rx_summary_text(rx) + "\n\nApprove to send to the patient, or *type / speak a correction* "
                                     "(e.g. \"make it Paracetamol 650, add ORS sachets\").",
        [("approve", "✅ Approve & send"), ("cancel", "Discard")])


async def _review(s, d, msg, mtype, text, cmd):
    vid = db.state_data(d)["visit_id"]
    v = db.get_visit(vid)
    if cmd == "approve":
        return await _approve_and_send(s, d, v)
    # anything else = an edit instruction (text or voice)
    if mtype == "audio":
        path, _ = await wa.download_media(msg["audio"]["id"], settings.DATA_DIR / "audio")
        instruction = await ai.transcribe(path)
        path.unlink(missing_ok=True)
    elif text:
        instruction = text
    else:
        return await wa.send_text(s, "Type or speak a correction, or tap *Approve & send*.")
    await wa.send_text(s, f"✏️ Applying: _{instruction}_")
    rx = await ai.apply_edit(json.loads(v["rx_json"]), instruction)
    db.update_visit(vid, rx_json=rx)
    await _send_draft(s, vid)


async def _approve_and_send(s, d, v):
    vid = v["id"]
    # regenerate so the approval timestamp on the slip is the actual approval time
    final = pdf.build_prescription_pdf(d, v, json.loads(v["rx_json"]), settings.DATA_DIR / "pdf" / f"{vid}.pdf")
    db.update_visit(vid, approved_at=db.now(), pdf_path=str(final))
    fname = f"Prescription_{v['patient_name'].replace(' ', '_')}_{vid}.pdf"
    try:
        mid = await wa.upload_media(final, "application/pdf")
        caption = f"Hello {v['patient_name']}, your prescription from Dr. {d['name']} is attached."
        if settings.PATIENT_SEND_MODE == "template":
            try:
                await wa.send_document_template(v["patient_phone"], mid, fname, [v["patient_name"], f"Dr. {d['name']}"])
            except Exception:
                log.warning("template send failed; trying direct document send")
                await wa.send_document(v["patient_phone"], mid, fname, caption)
        else:
            await wa.send_document(v["patient_phone"], mid, fname, caption)
    except Exception as e:
        log.exception("send to patient failed")
        return await wa.send_text(s, f"⚠️ Couldn't deliver to +{v['patient_phone']}: {e}\n"
                                     "Check the number / template, then tap Approve again or *cancel*.")
    db.update_visit(vid, status="SENT", sent_at=db.now())
    db.update_doctor(s, state="IDLE", state_data={})
    await wa.send_document(s, mid, fname, f"✅ Sent to {v['patient_name']} (+{v['patient_phone']}). "
                                          "Send *new* for the next patient.")


def _profile_text(d):
    return (f"*Dr. {d.get('name') or '—'}*\n{d.get('qualification') or ''}\nReg: {d.get('reg_no') or '—'}\n"
            f"{d.get('clinic') or ''}\nLetterhead: {'✅' if d.get('letterhead_path') else '— (text header)'}\n"
            f"Stamp: {'✅' if d.get('stamp_path') else '—'}")


HANDLERS = {
    "ONBOARD_NAME": _onboard_name, "ONBOARD_QUAL": _onboard_qual, "ONBOARD_REG": _onboard_reg,
    "ONBOARD_CLINIC": _onboard_clinic, "ONBOARD_LETTERHEAD": _onboard_letterhead, "ONBOARD_STAMP": _onboard_stamp,
    "IDLE": _idle, "VISIT_PATIENT": _visit_patient, "VISIT_PATIENT_CONFIRM": _visit_patient_confirm, "VISIT_CONSENT": _visit_consent,
    "RECORDING": _recording, "REVIEW": _review,
}
