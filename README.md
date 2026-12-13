# Rx Assistant: WhatsApp prescription bot for doctors

## ⚡ Free demo setup (about 1–2 hours, no local install)
Everything here runs on free tiers: Meta's WhatsApp **test number**, **Groq** (free AI API), and **Render** (free hosting).

1. **Groq key (5 min):** sign up at console.groq.com > API Keys > create one (`gsk_...`).
2. **Push this folder to GitHub** as a public repo. That is also your resume link.
3. **Meta WhatsApp test number (20 min):**
   - developers.facebook.com > My Apps > Create app > *Business* > add **WhatsApp**.
   - WhatsApp > API Setup: you get a free **test phone number** and a **Phone number ID**.
   - Under "To", add and verify up to **5 recipient numbers**: your phone (the doctor) and a second phone (the patient).
   - Copy the temporary access token. It expires after 24h; for a lasting demo, create a System User token in
     Business Settings > System users with `whatsapp_business_messaging` permission.
   - App Settings > Basic: copy the **App Secret**.
4. **Deploy on Render (15 min):** render.com > New + > **Blueprint** > select the repo (it reads `render.yaml`).
   Fill in `WA_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_APP_SECRET`, `AI_API_KEY`, and `ALLOWED_DOCTORS` (your number, e.g. `919876543210`).
   When it's live, open `https://<your-app>.onrender.com/health` and you should see `{"ok": true}`.
5. **Connect the webhook:** Meta > WhatsApp > Configuration > Edit > Callback URL `https://<your-app>.onrender.com/webhook`,
   Verify token = the `WA_VERIFY_TOKEN` value Render generated (shown under Environment). Then **subscribe to `messages`**.
6. **Run the demo:**
   - From the **patient phone**, send "hi" to the test number first. This opens WhatsApp's 24h window so the bot can send the PDF without a template.
   - From the **doctor phone**: "hi" > setup > **new** > `Demo Patient, 30, M, <patient number>` > Yes > voice notes > Done > review > Approve.
   - The patient phone receives the prescription PDF.

**Demo gotchas**
- Render's free plan sleeps after ~15 min idle, so the first message can take ~1 min. Open `/health` just before demoing.
- The free disk is temporary, so a restart or redeploy wipes the doctor profile. Redo setup before recording.
- Use **made-up patients only**. Free AI tiers aren't meant for real patient data.
- For production: approve the `prescription_ready` template (below), set `PATIENT_SEND_MODE=template`, use a paid
  host with a persistent disk, and choose an AI provider with a proper data agreement.


Doctors speak during the visit (WhatsApp voice notes). The bot transcribes the conversation, writes up a
structured prescription, draws it on the doctor's own letterhead with their stamp, has the doctor
**review and approve it**, and then sends the PDF to the patient on WhatsApp.

## Flow
1. **Setup (once):** name, qualifications, registration no., clinic details, blank letterhead image, stamp/signature photo.
   The bot removes the stamp's paper background and sends back a sample prescription.
2. **new**: enter `Name, Age, Sex, WhatsApp number`, then confirm patient consent.
3. **Speak**: send one or more voice notes during the consultation, then tap **Done**.
4. **Review**: the bot sends a DRAFT PDF and a text summary, plus a "Please check" list (missing doses, unclear drug names).
   Type or speak corrections ("make paracetamol 650, add ORS") as often as needed.
5. **Approve & send**: the final PDF goes to the patient through an approved WhatsApp template, and the doctor gets a copy.

## Setup
1. **Meta / WhatsApp Cloud API**
   - Create an app at developers.facebook.com and add WhatsApp. Register a business phone number.
   - Create a System User and a permanent token with `whatsapp_business_messaging` (and `_management`).
   - **Create and get approval for the template** `prescription_ready` (category: Utility):
     - Header: **Document**
     - Body: `Hello {{1}}, your prescription from {{2}} is attached. Please follow the dosage as advised. For any concerns, contact the clinic.`
   - You need this template because a patient usually hasn't messaged the bot in the last 24h, and WhatsApp only allows
     template messages to start a conversation.
2. **Run**
   ```bash
   cp .env.example .env   # fill in the values
   pip install -r requirements.txt
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   # or: docker build -t rxbot . && docker run -p 8000:8000 --env-file .env -v $PWD/data:/data rxbot
   ```
   Expose it over HTTPS (a server, Cloud Run, or `ngrok http 8000` for testing).
3. **Webhook**: in WhatsApp > Configuration, set the callback to `https://<host>/webhook` with your `WA_VERIFY_TOKEN`,
   and subscribe to **messages**.
4. Put the doctors' numbers in `ALLOWED_DOCTORS`. Anyone else who messages the bot gets a polite redirect.

## Letterhead tips
- Upload a blank A4 page (portrait) as a **Document** so WhatsApp doesn't compress it.
- If your header or footer artwork is taller or shorter than the default, change `HEADER_FRACTION` / `FOOTER_FRACTION`.
- No letterhead? Send `skip` and the bot uses a clean text header built from the profile.

## Test without any keys
```bash
python -m tests.test_flow     # simulates the whole conversation with WhatsApp + OpenAI mocked
```

## Project layout
| File | Purpose |
|---|---|
| `app/main.py` | FastAPI webhook: verification, signature check, dedupe, background processing |
| `app/flows.py` | Conversation state machine (onboarding, visit, recording, review, send) |
| `app/ai.py` | Speech-to-text + strict-JSON prescription extraction and edits (Groq by default; any OpenAI-compatible API) |
| `app/pdf.py` | Letterhead/stamp PDF rendering, stamp background removal |
| `app/whatsapp.py` | Cloud API client (text, buttons, media, templates) |
| `app/db.py` | SQLite storage for doctors, visits, and processed message IDs |

## Compliance & safety (read before going live)
- **The doctor must always approve.** Nothing goes to a patient without an explicit "Approve & send". The AI is told never to
  invent drugs or doses and to flag gaps instead, but transcription can still mishear drug names, so review every draft.
- **India:** prescriptions must show the doctor's name, qualification, and registration number (Telemedicine Practice
  Guidelines 2020 / NMC). Health data is personal data under the **DPDP Act 2023**: get consent (the bot asks for it),
  minimise what you keep, and let patients request deletion.
- Audio is deleted after transcription by default (`DELETE_AUDIO_AFTER_TRANSCRIBE=true`). Transcripts and PDFs stay in `DATA_DIR`,
  so encrypt that disk and back it up.
- Patient audio is sent to the AI provider (Groq by default). Sign a DPA/BAA as required, or swap in a self-hosted Whisper/LLM in `app/ai.py`.
- Restricted drugs (Schedule X / narcotics) generally can't be prescribed this way. Consider blocking them in `ai.py`.
