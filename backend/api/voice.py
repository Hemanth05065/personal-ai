from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from backend.security.dependencies import PrincipalDependency
from backend.services import voice

router = APIRouter(prefix="/voice", tags=["voice"])


@router.get("/status")
def voice_status(_principal: PrincipalDependency) -> dict:
    return {"local_dictation": voice.available()}


@router.post("/transcribe")
async def transcribe(request: Request, _principal: PrincipalDependency, language: str = "") -> dict:
    """The recorded audio is the raw request body. It is transcribed here and not saved."""
    if not voice.available():
        raise HTTPException(503, "Local dictation isn't set up. See the readme to install it.")
    audio = await request.body()
    if not audio:
        raise HTTPException(400, "No audio was received.")
    if len(audio) > voice.MAX_AUDIO_BYTES:
        raise HTTPException(413, "That recording is too long. Keep dictation under about 15 minutes.")
    language = language.split("-")[0].lower()[:5] if language else ""
    try:
        text = await run_in_threadpool(voice.transcribe, audio, language or None)
    except voice.VoiceUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:  # undecodable audio
        raise HTTPException(400, "The recording couldn't be read. Try again.") from exc
    return {"text": text}
