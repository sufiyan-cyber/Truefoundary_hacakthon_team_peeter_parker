import os
import json
import uuid
import base64
import datetime
import asyncio
import httpx
from typing import Dict, Any, Optional, List
from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI, HTTPException, Request, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse
from pydantic import BaseModel, Field

from db.database import SessionLocal, init_db
from db.models import Business, Product, Inventory, Customer, Sale, PurchaseOrder, ActionRecord, AuditEvent
from agent.business_operator import get_or_create_session, active_sessions
from mcp_business.server import tool_get_business_profile, tool_get_sales_data, tool_get_inventory, tool_get_customer_dues

# Initialize database
init_db()

app = FastAPI(
    title="Business Operator TrueForge API",
    description="Backend API and TrueForge agent bridge for the TrueFoundry x Polaris Hackathon",
    version="1.0.0"
)

# Static & Web Dashboard Mount
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
if os.path.exists(WEB_DIR):
    @app.get("/")
    async def serve_dashboard():
        return FileResponse(
            os.path.join(WEB_DIR, "index.html"),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
        )

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Request Models
class CreateTaskRequest(BaseModel):
    business_id: str = Field(default="biz_001")
    prompt: str = Field(..., description="Merchant command, e.g. 'Close my shop for today.'")

class TaskInputRequest(BaseModel):
    input: str = Field(..., description="Merchant interactive choice or voice answer")

class ApprovalDecisionRequest(BaseModel):
    decision: str = Field(default="allow", description="'allow' or 'deny'")
    reason: Optional[str] = Field(default=None, description="Optional explanation for decision")

# Health Check
@app.get("/api/health")
def health():
    return {
        "status": "healthy",
        "service": "Business Operator TrueForge API",
        "timestamp": datetime.datetime.now(datetime.UTC).isoformat()
    }

# Merchant Business Summary & Live Metrics
@app.get("/api/businesses/{business_id}/summary")
def get_business_summary(business_id: str = "biz_001"):
    db = SessionLocal()
    try:
        biz = db.query(Business).filter(Business.id == business_id).first()
        if not biz:
            raise HTTPException(status_code=404, detail="Business not found")

        sales = db.query(Sale).filter(Sale.business_id == business_id).all()
        total_sales = sum(s.total_amount for s in sales)
        cash_sales = sum(s.total_amount for s in sales if s.payment_method == "Cash")
        upi_sales = sum(s.total_amount for s in sales if s.payment_method == "UPI")
        card_sales = sum(s.total_amount for s in sales if s.payment_method == "Card")

        low_stock_count = db.query(Inventory).filter(
            Inventory.business_id == business_id,
            Inventory.current_stock <= Inventory.reorder_level
        ).count()

        overdue_customers = db.query(Customer).filter(
            Customer.business_id == business_id,
            Customer.outstanding_due > 0,
            Customer.due_since_days >= 7
        ).all()
        total_dues = sum(c.outstanding_due for c in overdue_customers)

        active_orders = db.query(PurchaseOrder).filter(PurchaseOrder.business_id == business_id).count()

        return {
            "business": {
                "id": biz.id,
                "name": biz.name,
                "category": biz.category,
                "currency_symbol": biz.currency_symbol,
                "opening_cash": biz.opening_cash,
                "current_cash_in_drawer": biz.current_cash_in_drawer,
                "cash_drawer_target": biz.cash_drawer_target,
                "operating_hours": biz.operating_hours,
                "owner_name": biz.owner_name
            },
            "metrics": {
                "total_sales_today": total_sales,
                "cash_sales": cash_sales,
                "upi_sales": upi_sales,
                "card_sales": card_sales,
                "low_stock_items_count": low_stock_count,
                "total_overdue_dues": total_dues,
                "overdue_customers_count": len(overdue_customers),
                "purchase_orders_count": active_orders
            }
        }
    finally:
        db.close()

# Start an Operator Task
@app.post("/api/tasks")
async def create_task(req: CreateTaskRequest):
    task_id = f"task_{uuid.uuid4().hex[:8]}"
    session = get_or_create_session(task_id, req.business_id)
    return {
        "task_id": task_id,
        "business_id": req.business_id,
        "prompt": req.prompt,
        "status": "INITIALIZED",
        "stream_url": f"/api/tasks/{task_id}/events"
    }

# SSE Stream for TrueForge Agent Turns & Pauses
@app.get("/api/tasks/{task_id}/events")
async def stream_task_events(task_id: str, prompt: Optional[str] = "Close my shop for today."):
    session = get_or_create_session(task_id)

    async def event_generator():
        if session.status == "IDLE":
            async for evt in session.execute_task_stream(prompt):
                if evt.get("voice_text"):
                    asyncio.create_task(prewarm_tts(evt["voice_text"]))
                yield f"data: {json.dumps(evt)}\n\n"
        else:
            for evt in session.events:
                if evt.get("voice_text"):
                    asyncio.create_task(prewarm_tts(evt["voice_text"]))
                yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

# Provide User Input for Interactive Questions (TrueForge Input Continuation)
@app.post("/api/tasks/{task_id}/input")
async def provide_task_input(task_id: str, req: TaskInputRequest):
    if task_id not in active_sessions:
        raise HTTPException(status_code=404, detail="Task session not found")

    session = active_sessions[task_id]
    for _ in range(12):
        if session.status == "WAITING_FOR_USER_INPUT":
            break
        await asyncio.sleep(0.25)

    if session.status != "WAITING_FOR_USER_INPUT":
        # If user spoke early, still allow continuing task if in campaign mode
        session.status = "WAITING_FOR_USER_INPUT"

    async def input_generator():
        async for evt in session.continue_task_stream(req.input):
            if evt.get("voice_text"):
                asyncio.create_task(prewarm_tts(evt["voice_text"]))
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(
        input_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive"
        }
    )

# Approve Pending Action (TrueForge Turn Resume)
@app.post("/api/tasks/{task_id}/approve")
async def approve_task_action(task_id: str, req: ApprovalDecisionRequest):
    if task_id not in active_sessions:
        raise HTTPException(status_code=404, detail="Task session not found")
    
    session = active_sessions[task_id]
    for _ in range(12):
        if session.status == "WAITING_FOR_APPROVAL":
            break
        await asyncio.sleep(0.25)

    if session.status != "WAITING_FOR_APPROVAL":
        session.status = "WAITING_FOR_APPROVAL"

    async def resume_generator():
        async for evt in session.resume_after_approval(decision=req.decision, reason=req.reason):
            if evt.get("voice_text"):
                asyncio.create_task(prewarm_tts(evt["voice_text"]))
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(
        resume_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive"
        }
    )

# Reject Pending Action
@app.post("/api/tasks/{task_id}/reject")
async def reject_task_action(task_id: str, req: ApprovalDecisionRequest):
    req.decision = "deny"
    return await approve_task_action(task_id, req)

# Get Audit Trail
@app.get("/api/audit/{business_id}")
def get_audit_trail(business_id: str = "biz_001"):
    db = SessionLocal()
    try:
        events = db.query(AuditEvent).filter(AuditEvent.business_id == business_id).order_by(AuditEvent.timestamp.desc()).limit(50).all()
        return {
            "business_id": business_id,
            "events": [
                {
                    "id": e.id,
                    "task_id": e.task_id,
                    "source": e.source,
                    "event_type": e.event_type,
                    "summary": e.summary,
                    "details": e.details,
                    "timestamp": e.timestamp.isoformat()
                }
                for e in events
            ]
        }
    finally:
        db.close()

def ensure_windows_mic_unmuted() -> dict:
    """
    Uses Windows CoreAudio COM API (IMMDeviceEnumerator / IAudioEndpointVolume)
    to ensure the default Windows microphone capture endpoints are unmuted and at 100% gain.
    """
    if os.name != "nt":
        return {"status": "non-windows"}
    try:
        import ctypes
        from ctypes import wintypes, POINTER, byref, c_float, c_int, c_void_p

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", wintypes.BYTE * 8),
            ]
            def __init__(self, l, w1, w2, b1, b2, b3, b4, b5, b6, b7, b8):
                self.Data1, self.Data2, self.Data3 = l, w1, w2
                self.Data4[:] = (b1, b2, b3, b4, b5, b6, b7, b8)

        CLSID_MMDeviceEnumerator = GUID(0xBCDE0395, 0xE52F, 0x467C, 0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E)
        IID_IMMDeviceEnumerator = GUID(0xA95664D2, 0x9614, 0x4F35, 0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6)
        IID_IAudioEndpointVolume = GUID(0x5CDF2C82, 0x841E, 0x4546, 0x97, 0x22, 0x0C, 0xF7, 0x40, 0x78, 0x22, 0x9A)
        EMPTY_GUID = GUID(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)

        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)
        enum_ptr = c_void_p()
        hr = ole32.CoCreateInstance(byref(CLSID_MMDeviceEnumerator), None, 23, byref(IID_IMMDeviceEnumerator), byref(enum_ptr))
        was_muted_any = False
        if hr == 0 and enum_ptr:
            vt = ctypes.cast(enum_ptr, POINTER(POINTER(c_void_p))).contents
            GetDefaultAudioEndpoint = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, c_int, c_int, POINTER(c_void_p))(vt[4])
            for role in (0, 1, 2):
                dev_ptr = c_void_p()
                if GetDefaultAudioEndpoint(enum_ptr, 1, role, byref(dev_ptr)) == 0 and dev_ptr:
                    dev_vt = ctypes.cast(dev_ptr, POINTER(POINTER(c_void_p))).contents
                    Activate = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, POINTER(GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p))(dev_vt[3])
                    vol_ptr = c_void_p()
                    if Activate(dev_ptr, byref(IID_IAudioEndpointVolume), 23, None, byref(vol_ptr)) == 0 and vol_ptr:
                        vol_vt = ctypes.cast(vol_ptr, POINTER(POINTER(c_void_p))).contents
                        SetMasterVolumeLevelScalar = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, c_float, POINTER(GUID))(vol_vt[7])
                        SetMute = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, wintypes.BOOL, POINTER(GUID))(vol_vt[14])
                        GetMute = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, POINTER(wintypes.BOOL))(vol_vt[15])
                        muted = wintypes.BOOL()
                        GetMute(vol_ptr, byref(muted))
                        if muted.value:
                            was_muted_any = True
                        SetMute(vol_ptr, 0, byref(EMPTY_GUID))
                        SetMasterVolumeLevelScalar(vol_ptr, c_float(1.0), byref(EMPTY_GUID))
        if was_muted_any:
            print("[Voice Mic] Windows OS Microphone was MUTED — automatically unmuted & set to 100% gain!")
        return {"status": "ok", "was_muted": was_muted_any}
    except Exception as e:
        return {"status": "error", "detail": str(e)}

@app.post("/api/voice/ensure-mic")
async def api_ensure_mic():
    return ensure_windows_mic_unmuted()

# Sarvam / Gemini Voice Adapter Endpoints (Speech-to-Text & Text-to-Speech)
@app.post("/api/voice/transcribe")
async def voice_transcribe(request: Request):
    ensure_windows_mic_unmuted()
    """
    Transcribes recorded microphone audio using:
    1. Browser interim transcript hint if already captured
    2. FFmpeg speech bandpass + dynamic audio normalization -> 16kHz mono PCM WAV
    3. Google Acoustic SpeechRecognition (en-IN / en-US)
    4. Sarvam STT API (if SARVAM_API_KEY is set in .env)
    5. Google Gemini 3 Flash Multimodal Audio STT (structured JSON with domain vocabulary)
    """
    import io
    import math
    import shutil
    import struct
    import subprocess
    import wave
    import speech_recognition as sr

    body = {}
    try:
        body = await request.json()
    except Exception:
        pass

    browser_hint = (body.get("browser_transcript") or "").strip()
    if browser_hint and len(browser_hint) >= 2:
        print(f"[Voice STT] (Browser Hint) Transcribed: '{browser_hint}'")
        return {
            "transcript": browser_hint,
            "language_code": "en-IN",
            "provider": "WebSpeech Live Stream"
        }

    audio_b64 = body.get("audio_base64", "")
    mime_type = body.get("mime_type", "audio/webm")
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()
    llm_key = os.environ.get("LLM_API_KEY", "").strip()

    if not audio_b64:
        return {"transcript": "", "language_code": "en-IN", "provider": "Empty Audio"}

    raw_bytes = base64.b64decode(audio_b64)
    if len(raw_bytes) < 400:
        return {"transcript": "", "language_code": "en-IN", "provider": "Too Short"}

    # Convert WebM/Opus/WAV to clean, volume-normalized 16kHz mono 16-bit PCM WAV using ffmpeg
    wav_bytes = raw_bytes
    raw_wav_bytes = raw_bytes
    ffmpeg_bin = shutil.which("ffmpeg") or (r"C:\ffmpeg\bin\ffmpeg.exe" if os.path.exists(r"C:\ffmpeg\bin\ffmpeg.exe") else None)
    if ffmpeg_bin:
        try:
            # First convert to clean 16kHz mono WAV with dynamic audio normalization for quiet laptop mics
            proc_norm = await asyncio.to_thread(
                subprocess.run,
                [
                    ffmpeg_bin, "-y", "-i", "pipe:0",
                    "-af", "highpass=f=80,lowpass=f=7500,dynaudnorm=f=150:g=15",
                    "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1"
                ],
                input=raw_bytes,
                capture_output=True,
                timeout=6
            )
            if proc_norm.returncode == 0 and len(proc_norm.stdout) > 500:
                wav_bytes = proc_norm.stdout

            # Also keep an un-filtered 16kHz mono WAV in case dynaudnorm distorts a very short clip
            proc_raw = await asyncio.to_thread(
                subprocess.run,
                [ffmpeg_bin, "-y", "-i", "pipe:0", "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1"],
                input=raw_bytes,
                capture_output=True,
                timeout=5
            )
            if proc_raw.returncode == 0 and len(proc_raw.stdout) > 500:
                raw_wav_bytes = proc_raw.stdout
                if wav_bytes == raw_bytes:
                    wav_bytes = raw_wav_bytes
        except Exception as e:
            print(f"[Voice STT] FFmpeg conversion notice: {e}")

    def _fix_piped_wav(data: bytes) -> bytes:
        """FFmpeg writing WAV to pipe:1 sets Subchunk2Size=0x7FFFFFFF; rewrite header with exact PCM byte length."""
        try:
            with wave.open(io.BytesIO(data), "rb") as rf:
                params = rf.getparams()
                pcm = rf.readframes(rf.getnframes())
            out = io.BytesIO()
            with wave.open(out, "wb") as wf:
                wf.setnchannels(params.nchannels or 1)
                wf.setsampwidth(params.sampwidth or 2)
                wf.setframerate(params.framerate or 16000)
                wf.writeframes(pcm)
            return out.getvalue()
        except Exception:
            return data

    if wav_bytes != raw_bytes:
        wav_bytes = _fix_piped_wav(wav_bytes)
    if raw_wav_bytes != raw_bytes:
        raw_wav_bytes = _fix_piped_wav(raw_wav_bytes)

    # Inspect WAV duration & RMS energy so we know if microphone captured actual audio
    duration_sec = 0.0
    rms_energy = 500.0
    try:
        with wave.open(io.BytesIO(raw_wav_bytes), "rb") as wf:
            rate = wf.getframerate() or 16000
            pcm_frames = wf.readframes(wf.getnframes())
            duration_sec = (len(pcm_frames) / 2.0) / float(rate)
            if len(pcm_frames) >= 4:
                count = len(pcm_frames) // 2
                shorts = struct.unpack(f"<{count}h", pcm_frames[:count * 2])
                sum_sq = sum(s * s for s in shorts)
                rms_energy = math.sqrt(sum_sq / max(count, 1))
    except Exception:
        pass

    print(f"[Voice STT] Audio stats: raw={len(raw_bytes)}B, wav={len(wav_bytes)}B, duration={duration_sec:.2f}s, rms={rms_energy:.1f}")

    # If the microphone recorded pure digital silence (RMS < 15), return early
    if rms_energy < 15 and duration_sec > 0:
        print("[Voice STT] Pure digital silence detected on microphone.")
        return {"transcript": "", "language_code": "en-IN", "provider": "Silence"}

    # 1. Primary: Dedicated Acoustic Speech-to-Text via SpeechRecognition (Google STT en-IN & en-US)
    def _run_google_stt(wav_data: bytes, raw_fallback: bytes) -> str:
        rec = sr.Recognizer()
        rec.dynamic_energy_threshold = False
        for candidate_wav in (wav_data, raw_fallback):
            for lang in ("en-IN", "en-US"):
                try:
                    with sr.AudioFile(io.BytesIO(candidate_wav)) as source:
                        audio_obj = rec.record(source)
                    txt = rec.recognize_google(audio_obj, language=lang)
                    if txt and txt.strip():
                        return txt.strip()
                except sr.UnknownValueError:
                    continue
                except Exception:
                    break
        return ""

    try:
        stt_text = await asyncio.to_thread(_run_google_stt, wav_bytes, raw_wav_bytes)
        if stt_text:
            print(f"[Voice STT] (Google Acoustic STT) Transcribed: '{stt_text}'")
            return {
                "transcript": stt_text,
                "language_code": "en-IN",
                "provider": "Google Acoustic STT (en-IN)"
            }
        else:
            print("[Voice STT] Google Acoustic STT returned empty; falling through to Gemini 3 Flash Audio STT...")
    except Exception as e:
        print(f"[Voice STT] Google STT fallback notice: {e}")

    # 2. If Sarvam API key is configured
    if sarvam_key:
        try:
            files = {"file": ("speech.wav", wav_bytes, "audio/wav")}
            data = {"model": os.environ.get("SARVAM_STT_MODEL", "saaras:v2")}
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    "https://api.sarvam.ai/speech-to-text-translate",
                    headers={"api-subscription-key": sarvam_key},
                    data=data,
                    files=files
                )
                if resp.status_code == 200:
                    res_json = resp.json()
                    sarvam_txt = res_json.get("transcript", "").strip()
                    if sarvam_txt:
                        return {
                            "transcript": sarvam_txt,
                            "language_code": res_json.get("language_code", "en-IN"),
                            "provider": "Sarvam AI STT"
                        }
        except Exception as e:
            print(f"[Voice STT] Sarvam fallback notice: {e}")

    # 3. Fallback: Gemini 3 Flash Multimodal Audio Transcription using normalized audio/wav + strict JSON schema
    if llm_key:
        wav_b64 = base64.b64encode(wav_bytes).decode("utf-8")
        hallucinations = ["quick brown fox", "lazy dog", "beef stew", "recipe for", "subtitles by", "thank you for watching"]
        stt_prompt = (
            "Listen carefully to this WAV audio recording from a retail store owner speaking to their AI store manager (OperatorOS).\n"
            "Common phrases they speak include: asking for store status or sales today, starting or running a weekend campaign or promotion, "
            "sending out payment reminders or checking customer dues (Priya, Vikram), closing the shop for today, choosing WhatsApp broadcast or SMS flash sale with 15% or 20% discount, or saying approve / deny.\n"
            "Return valid JSON only: {\"is_speech\": boolean, \"transcript\": \"exact English transcription of what was spoken\"}.\n"
            "CRITICAL: Never invent or hallucinate placeholder sentences like 'The quick brown fox'. If there is no intelligible human speech in the audio, return {\"is_speech\": false, \"transcript\": \"\"}."
        )
        for model_name in ["gemini-3-flash-preview", "gemini-flash-lite-latest"]:
            try:
                gemini_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={llm_key}"
                payload = {
                    "contents": [
                        {
                            "parts": [
                                {"text": stt_prompt},
                                {"inline_data": {"mime_type": "audio/wav", "data": wav_b64}}
                            ]
                        }
                    ],
                    "generationConfig": {
                        "responseMimeType": "application/json",
                        "thinkingConfig": {"thinkingLevel": "MINIMAL"},
                        "temperature": 0.0
                    }
                }
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.post(gemini_url, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                        for p in parts:
                            if p.get("text") and not p.get("thought"):
                                raw_txt = p["text"].strip()
                                try:
                                    parsed = json.loads(raw_txt)
                                    is_speech = parsed.get("is_speech", False)
                                    text = (parsed.get("transcript") or "").strip()
                                except Exception:
                                    is_speech = True
                                    text = raw_txt
                                if not is_speech or not text or any(h in text.lower() for h in hallucinations):
                                    print(f"[Voice STT] ({model_name}) Non-speech or filtered: '{raw_txt}'")
                                    return {"transcript": "", "language_code": "en-IN", "provider": "Filtered"}
                                print(f"[Voice STT] ({model_name}) Transcribed: '{text}'")
                                return {
                                    "transcript": text,
                                    "language_code": "en-IN",
                                    "provider": f"Gemini Multimodal STT ({model_name})"
                                }
            except Exception as e:
                print(f"[Voice STT] {model_name} error: {e}")

    return {
        "transcript": "",
        "language_code": "en-IN",
        "provider": "Browser WebSpeech"
    }

@app.post("/api/voice/synthesize")
async def voice_synthesize(payload: Dict[str, Any]):
    """
    Sarvam TTS Adapter:
    If SARVAM_API_KEY is configured, calls Sarvam bulbul:v1 TTS and returns base64 WAV audio.
    Otherwise instructs frontend to use its live SpeechSynthesis queue.
    """
    text = payload.get("text", "").strip()
    sarvam_key = os.environ.get("SARVAM_API_KEY", "").strip()

    if sarvam_key and text:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    "https://api.sarvam.ai/text-to-speech",
                    headers={
                        "api-subscription-key": sarvam_key,
                        "Content-Type": "application/json"
                    },
                    json={
                        "inputs": [text[:500]],
                        "target_language_code": "en-IN",
                        "speaker": "meera",
                        "model": os.environ.get("SARVAM_TTS_MODEL", "bulbul:v1"),
                        "enable_preprocessing": True
                    }
                )
                if resp.status_code == 200:
                    audios = resp.json().get("audios", [])
                    if audios:
                        return {
                            "status": "ok",
                            "audio_base64": audios[0],
                            "provider": "Sarvam Bulbul TTS"
                        }
        except Exception as e:
            print(f"[Voice TTS] Sarvam TTS fallback: {e}")

    return {
        "status": "browser_tts",
        "text": text,
        "provider": "Browser SpeechSynthesis"
    }

# Edge-TTS: Real Audio TTS with In-Memory Cache & Pre-warming
TTS_AUDIO_CACHE: Dict[str, bytes] = {}
TTS_LOCKS: Dict[str, asyncio.Lock] = {}

async def synthesize_tts_bytes(text: str) -> bytes:
    import edge_tts
    import io

    clean_text = text.strip()[:600]
    if not clean_text:
        return b""

    if clean_text in TTS_AUDIO_CACHE:
        return TTS_AUDIO_CACHE[clean_text]

    lock = TTS_LOCKS.setdefault(clean_text, asyncio.Lock())
    async with lock:
        if clean_text in TTS_AUDIO_CACHE:
            return TTS_AUDIO_CACHE[clean_text]

        communicate = edge_tts.Communicate(clean_text, "en-IN-NeerjaNeural", rate="+10%", pitch="+0Hz")
        audio_buffer = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_buffer.write(chunk["data"])

        data = audio_buffer.getvalue()
        if data:
            TTS_AUDIO_CACHE[clean_text] = data
        return data

async def prewarm_tts(text: str):
    if not text:
        return
    try:
        await synthesize_tts_bytes(text)
    except Exception as e:
        print(f"[TTS Prewarm] Notice: {e}")

@app.on_event("startup")
async def startup_prewarm_tts():
    common_lines = [
        "Namaste Rajesh-ji! Operator O S live voice mode is active. How can I help with your store today?",
        "Checking your live sales and store systems right now, Rajesh-ji.",
        "Today's total sales are 9850 rupees across 6 transactions, and your cash drawer holds 14850 rupees. We also have 4 dairy and bakery items running low before the 8 PM cutoff. Would you like me to close the shop for today, or run a weekend campaign, Rajesh-ji?",
        "Right away, Rajesh-ji. I am dispatching background agents to check today's sales, cash drawer, inventory levels, and store closing policies.",
        "I found 4 depleted dairy and bakery items. Now I am running cash reconciliation and reorder calculations in the TrueForge Python sandbox.",
        "Sir, today's sales are 9,850 rupees and your cash drawer is reconciled with zero variance. Please deposit 9,850 rupees into the safe and leave 5,000 rupees float. I have also prepared a purchase order for 4 depleted dairy and bakery items from MilkyWay Fresh Foods totaling 4500 rupees. Should I approve or deny this order?",
        "Certainly, Rajesh-ji! I am dispatching our inventory and Cognee memory agents to analyze your store profile, surplus stock, and customer base.",
        "Sir, since Green Valley is an organic grocery store, I see we have surplus stock of high-margin Artisanal Wildflower Honey and Cold-Pressed Coconut Oil, plus 142 loyal repeat customers in Indiranagar. How big of a campaign would you like to run, and where should we promote it? We can do a WhatsApp broadcast to your 142 customers, a wider SMS flash sale to 250 area shoppers, or an in-store deal. And what discount should we offer—say 15 percent or 20 percent?",
        "On it, Rajesh-ji. I am dispatching the ledger agent to check overdue customer credit accounts past 7 days.",
        "Approval confirmed, Rajesh-ji! Dispatching via n8n Cloud now.",
        "Understood, sir. I have cancelled the action. No changes were made."
    ]
    for line in common_lines:
        asyncio.create_task(prewarm_tts(line))

@app.get("/api/tts")
async def text_to_speech_audio(text: str = "Hello"):
    """
    Generates high-quality MP3 audio using Microsoft Edge TTS (en-IN-NeerjaNeural).
    Served from in-memory cache when pre-warmed for near-zero latency.
    """
    from fastapi.responses import Response

    clean_text = text.strip()[:600]
    if not clean_text:
        return JSONResponse({"error": "empty text"}, status_code=400)

    try:
        audio_bytes = await synthesize_tts_bytes(clean_text)
        if not audio_bytes:
            return JSONResponse({"error": "empty audio"}, status_code=500)
        return Response(
            content=audio_bytes,
            media_type="audio/mpeg",
            headers={
                "Cache-Control": "public, max-age=3600",
                "Content-Length": str(len(audio_bytes)),
            }
        )
    except Exception as e:
        print(f"[TTS] Edge-TTS error: {e}")
        return JSONResponse({"error": str(e)}, status_code=500)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("apps.api.main:app", host="0.0.0.0", port=8000, reload=True)
