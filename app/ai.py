"""Speech-to-text and structured prescription extraction (OpenAI).

Safety principle: the model only *transcribes and structures* what the doctor said.
It must never invent drugs, doses or diagnoses. Anything unclear goes into
`review_flags`, which the doctor sees before approving.
"""
import json
from pathlib import Path

from openai import AsyncOpenAI

from .config import settings

client = AsyncOpenAI(api_key=settings.AI_API_KEY or None, base_url=settings.AI_BASE_URL)

MED = {
    "type": "object", "additionalProperties": False,
    "required": ["name", "strength", "form", "dose", "frequency", "duration", "route", "instructions"],
    "properties": {
        "name": {"type": "string", "description": "Drug name exactly as dictated (brand or generic)"},
        "strength": {"type": "string", "description": "e.g. 500 mg; empty if not said"},
        "form": {"type": "string", "description": "tablet, syrup, capsule, injection, ointment..."},
        "dose": {"type": "string", "description": "e.g. 1 tablet, 5 ml"},
        "frequency": {"type": "string", "description": "e.g. 1-0-1, twice daily, SOS"},
        "duration": {"type": "string", "description": "e.g. 5 days"},
        "route": {"type": "string", "description": "oral, topical, IV...; empty if not said"},
        "instructions": {"type": "string", "description": "e.g. after food"},
    },
}

RX_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["chief_complaints", "findings", "diagnosis", "medications",
                 "investigations", "advice", "follow_up", "review_flags"],
    "properties": {
        "chief_complaints": {"type": "array", "items": {"type": "string"}},
        "findings": {"type": "array", "items": {"type": "string"}, "description": "Vitals and examination findings"},
        "diagnosis": {"type": "array", "items": {"type": "string"}},
        "medications": {"type": "array", "items": MED},
        "investigations": {"type": "array", "items": {"type": "string"}, "description": "Tests advised"},
        "advice": {"type": "array", "items": {"type": "string"}, "description": "Diet, lifestyle, precautions"},
        "follow_up": {"type": "string"},
        "review_flags": {"type": "array", "items": {"type": "string"},
                          "description": "Anything ambiguous, missing (dose/frequency/duration) or possibly mis-heard, "
                                         "and any obvious safety concern (e.g. allergy mentioned + conflicting drug)."},
    },
}

SYSTEM = """You are a medical scribe. You receive the transcript of a doctor-patient consultation
(it may mix English, Hindi, Telugu or other languages; the doctor may also dictate directly to you).
Produce a structured prescription in English.

Rules:
- Only include what the DOCTOR stated or clearly decided. Never invent or "complete" a drug, dose,
  frequency, duration or diagnosis. If something is missing or unclear, leave the field empty and add a review_flag.
- Patient statements are used only for chief complaints / history.
- Keep drug names as dictated; if a name sounds mis-transcribed, keep your best reading AND add a review_flag.
- Use common Indian prescription notation where the doctor used it (e.g. 1-0-1, BD, TDS, SOS).
- Be concise; no commentary outside the JSON."""


async def transcribe(audio_path: str | Path) -> str:
    with open(audio_path, "rb") as f:
        r = await client.audio.transcriptions.create(
            model=settings.TRANSCRIBE_MODEL,
            file=f,
            prompt=("Doctor-patient consultation in English mixed with Hindi/Telugu, written in Roman script. "
                    "Fever hai, paracetamol 650 mg, 1-0-1, BD, TDS, SOS, after food, 3 din."),
        )
    return r.text.strip()


async def _structured(messages: list[dict], schema: dict = None, name: str = "prescription", loose=None) -> dict:
    """Prefer strict JSON-schema output; fall back to plain JSON mode for providers/models
    (e.g. many free Groq models) that don't support json_schema."""
    schema = schema or RX_SCHEMA
    loose = loose or _normalise
    try:
        r = await client.chat.completions.create(
            model=settings.EXTRACT_MODEL, temperature=0, messages=messages,
            response_format={"type": "json_schema",
                             "json_schema": {"name": name, "strict": True, "schema": schema}},
        )
        return json.loads(r.choices[0].message.content)
    except Exception:
        hint = {"role": "system", "content": "Return ONLY a JSON object matching this JSON schema "
                                             "(every key present, use empty strings/arrays when unknown):\n"
                                             + json.dumps(schema)}
        r = await client.chat.completions.create(
            model=settings.EXTRACT_MODEL, temperature=0, messages=[messages[0], hint, *messages[1:]],
            response_format={"type": "json_object"},
        )
        return loose(json.loads(r.choices[0].message.content))


def _normalise(rx: dict) -> dict:
    """Make sure every expected key exists so the PDF renderer never crashes on a loose model output."""
    out = {k: rx.get(k, "" if k == "follow_up" else []) for k in RX_SCHEMA["properties"]}
    out["medications"] = [{f: str(m.get(f, "") or "") for f in MED["properties"]}
                          for m in (out["medications"] or []) if isinstance(m, dict)]
    for k in ("chief_complaints", "findings", "diagnosis", "investigations", "advice", "review_flags"):
        v = out[k]
        out[k] = [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])
    out["follow_up"] = str(out["follow_up"] or "")
    return out


async def extract_prescription(transcript: str, patient: dict) -> dict:
    return await _structured([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Patient: {json.dumps(patient)}\n\nTranscript:\n{transcript}"},
    ])


async def apply_edit(rx: dict, instruction: str) -> dict:
    """Doctor sends a correction like 'change paracetamol to 650 mg, add ORS'."""
    return await _structured([
        {"role": "system", "content": SYSTEM + "\nYou are now EDITING an existing prescription. Apply the doctor's "
                                               "instruction exactly; leave everything else unchanged. Clear review_flags "
                                               "that the instruction resolves."},
        {"role": "user", "content": f"Current prescription JSON:\n{json.dumps(rx)}\n\nDoctor's edit:\n{instruction}"},
    ])


PATIENT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["name", "age", "sex", "phone"],
    "properties": {
        "name": {"type": "string", "description": "Patient's full name, Latin script, properly capitalised"},
        "age": {"type": "string", "description": "As said, e.g. '34' or '6 months'; empty if not said"},
        "sex": {"type": "string", "enum": ["M", "F", "O", ""], "description": "M, F or O; empty if not said"},
        "phone": {"type": "string", "description": "Digits only. Convert spoken digits (English/Hindi/Telugu words) "
                                                   "to numerals. Empty if not said."},
    },
}

PATIENT_SYSTEM = """You extract a patient's registration details from a short voice message by a doctor
(English, possibly mixed with Hindi/Telugu/other Indian languages). Return name, age, sex and the patient's
WhatsApp/mobile number. Never guess: if a detail was not said, leave it empty. For the phone number output
digits only, exactly as spoken (do not add or drop digits)."""


def _loose_patient(d: dict) -> dict:
    return {k: str(d.get(k, "") or "") for k in PATIENT_SCHEMA["properties"]}


async def parse_patient_details(transcript: str) -> dict:
    return await _structured(
        [{"role": "system", "content": PATIENT_SYSTEM}, {"role": "user", "content": transcript}],
        schema=PATIENT_SCHEMA, name="patient", loose=_loose_patient)
