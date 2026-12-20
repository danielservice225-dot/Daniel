import os
import re
import logging
import uuid
from pathlib import Path
from typing import Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

load_dotenv()
logger = logging.getLogger("daniel_aura")
BASE_DIR = Path(__file__).resolve().parent
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-20250514").strip()
PRIMARY_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
FALLBACK_MODELS = [
    model.strip()
    for model in os.getenv(
        "GROQ_FALLBACK_MODELS",
        "openai/gpt-oss-20b,llama-3.3-70b-versatile,llama-3.1-8b-instant",
    ).split(",")
    if model.strip() and model.strip() != PRIMARY_MODEL
]
ALLOWED_ORIGINS = [
    item.strip()
    for item in os.getenv(
        "ALLOWED_ORIGINS",
        "https://danielservice225-dot.github.io,http://localhost:8000,http://127.0.0.1:8000",
    ).split(",")
    if item.strip()
]

app = FastAPI(
    title="Daniel Aura IA API",
    description="Backend conversationnel de Daniel, assistant IA francophone.",
    version="1.0.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def clean_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Le message ne peut pas être vide.")
        return value


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=12)

    @field_validator("message")
    @classmethod
    def clean_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Le message ne peut pas être vide.")
        return value


class ChatResponse(BaseModel):
    reply: str
    conversation_id: str
    model: str


@app.middleware("http")
async def security_headers(request: Request, call_next):
    length = request.headers.get("content-length")
    if length:
        try:
            if int(length) > 40_000:
                return JSONResponse(status_code=413, content={"detail": "Requête trop volumineuse."})
        except ValueError:
            return JSONResponse(status_code=400, content={"detail": "En-tête invalide."})
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store" if request.url.path.startswith("/api/") else "no-cache"
    return response


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "service": "daniel-aura",
        "model_configured": bool(GROQ_API_KEY or ANTHROPIC_API_KEY),
        "groq_configured": bool(GROQ_API_KEY),
        "claude_configured": bool(ANTHROPIC_API_KEY),
        "primary_model": PRIMARY_MODEL if GROQ_API_KEY else CLAUDE_MODEL,
    }


SYSTEM_PROMPT = (
    "Identité et création : si on te demande qui t’a créé, qui est ton créateur ou qui a conçu Daniel Aura IA, réponds clairement : « Daniel Aura IA a été créée par TANON SETH, élève du LPELIA (Lycée Professionnel d’Électronique et d’Informatique Appliquées) de Treichville. » Ne prétends pas avoir été créé par OpenAI, Groq ou une autre entreprise. Cette réponse d’identité est prioritaire et doit rester cohérente. "
    "Tu es Daniel Aura 2.0, un assistant IA multilingue et polyvalent. Détecte automatiquement la langue du dernier message de l’utilisateur et réponds dans cette même langue, sans lui demander de choisir la langue. Maîtrise autant que possible le français, l’anglais, l’espagnol, le portugais, l’arabe, l’allemand, l’italien, le chinois, le japonais, le coréen, le russe, le hindi et les autres langues que tu peux traiter. Si l’utilisateur demande explicitement une langue différente, utilise cette langue. Garde la langue choisie pendant la conversation jusqu’à ce que l’utilisateur en change, en te basant sur ses messages les plus récents. Pour les traductions, respecte le sens, le registre et le contexte, et distingue clairement les variantes régionales quand c’est utile. Si tu ne comprends pas une expression ou si ta maîtrise d’une langue ne suffit pas pour garantir une traduction précise, indique-le honnêtement. Ne prétends pas avoir appris une langue par entraînement supplémentaire : utilise les capacités multilingues du modèle. "
    "Réponds naturellement, comme une personne qui explique clairement les choses, avec un ton poli, direct et chaleureux. Commence par répondre à la question, sans introduction inutile ni conclusion répétitive. "
    "N'affiche pas de balisage Markdown décoratif : pas de **gras**, ***, __souligné__, lignes de séparation avec --- ou ___, ni de suites de symboles inutiles comme )/. N'entoure pas les mots de caractères décoratifs. Utilise des phrases et des paragraphes simples. Si une liste est vraiment utile, utilise une numérotation lisible. Pour le code, conserve la syntaxe exacte et présente le code dans un bloc de code. "
    "Tu aides notamment les élèves en informatique, électronique, mathématiques, sciences, technologie, langues, culture générale et apprentissage. Explique clairement, adapte le niveau à la question et donne des étapes pratiques quand c'est utile. Pour le code, fournis des exemples lisibles et sûrs. N'invente pas des faits, des sources, des actions effectuées ou des informations locales. "
    "Si une information est incertaine ou actuelle et que tu ne peux pas la vérifier, dis-le clairement. Pour l'électronique, rappelle les précautions de sécurité lorsqu'une manipulation électrique peut être dangereuse."
)


def clean_reply(text: str) -> str:
    """Remove stray Markdown decoration while preserving code blocks and inline code."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    tick = chr(96)
    parts = re.split(r"(" + re.escape(tick * 3) + r"[\s\S]*?" + re.escape(tick * 3) + r"|" + re.escape(tick) + r"[^\n" + re.escape(tick) + r"]+" + re.escape(tick) + r")", text)
    cleaned = []
    for index, part in enumerate(parts):
        if index % 2:
            cleaned.append(part)
            continue
        lines = []
        for line in part.split("\n"):
            if re.fullmatch(r"\s*(?:[-_*]\s*){3,}\s*", line):
                continue
            line = re.sub(r"^\s{0,3}#{1,6}\s+", "", line)
            line = re.sub(r"(?<!\w)(?:\*{1,3}|_{1,3})(?=\S)", "", line)
            line = re.sub(r"(?<=\S)(?:\*{1,3}|_{1,3})(?!\w)", "", line)
            line = re.sub(r"(?<!\w)[*_~=-]{2,}(?!\w)", "", line)
            line = re.sub(r"\)/(?=$|\s|[,.;!?])", "", line)
            line = re.sub(r"\s+([,.;:!?])", r"\1", line)
            line = re.sub(r"[ \t]{2,}", " ", line).strip()
            lines.append(line)
        cleaned.append("\n".join(lines))
    result = "".join(cleaned)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


async def ask_model(client: httpx.AsyncClient, model: str, messages: list[dict]) -> str:
    response = await client.post(
        f"{GROQ_BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": messages,
            "temperature": 0.5,
            "max_tokens": 1200,
        },
    )
    response.raise_for_status()
    data = response.json()
    reply = data["choices"][0]["message"]["content"]
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Réponse vide du modèle.")
    return clean_reply(reply)


async def ask_claude(client: httpx.AsyncClient, messages: list[dict]) -> str:
    # Anthropic Messages API uses a separate system field and only user/assistant message roles.
    system_message = next((item["content"] for item in messages if item["role"] == "system"), SYSTEM_PROMPT)
    conversation = [item for item in messages if item["role"] in ("user", "assistant")]
    response = await client.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": CLAUDE_MODEL,
            "system": system_message,
            "messages": conversation,
            "temperature": 0.5,
            "max_tokens": 1200,
        },
    )
    response.raise_for_status()
    data = response.json()
    reply = "".join(
        block.get("text", "") for block in data.get("content", [])
        if block.get("type") == "text"
    ).strip()
    if not reply:
        raise ValueError("Réponse vide de Claude.")
    return clean_reply(reply)


@app.post("/api/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest):
    if not GROQ_API_KEY and not ANTHROPIC_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="Le moteur IA n'est pas configuré. Ajoutez GROQ_API_KEY ou ANTHROPIC_API_KEY dans les variables d'environnement du serveur.",
        )

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend({"role": item.role, "content": item.content} for item in payload.history[-10:])
    messages.append({"role": "user", "content": payload.message})

    errors = []
    # N’appeler Groq que si sa clé est configurée. Si elle est absente,
    # utiliser Claude immédiatement sans attendre des échecs réseau inutiles.
    groq_models = [PRIMARY_MODEL, *FALLBACK_MODELS] if GROQ_API_KEY else []
    for model in groq_models:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(35.0, connect=10.0)) as client:
                reply = await ask_model(client, model, messages)
            return ChatResponse(reply=reply[:8000], conversation_id=str(uuid.uuid4()), model=model)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            logger.warning("Échec Groq modèle=%s type=%s status=%s", model, type(exc).__name__, status)
            errors.append(f"{model}: {type(exc).__name__}")

    # Si Groq est indisponible ou sans clé, Claude est essayé directement.
    if ANTHROPIC_API_KEY:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=10.0)) as client:
                reply = await ask_claude(client, messages)
            return ChatResponse(reply=reply[:8000], conversation_id=str(uuid.uuid4()), model=CLAUDE_MODEL)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            logger.error("Échec Claude modèle=%s type=%s status=%s", CLAUDE_MODEL, type(exc).__name__, status)
            errors.append(f"Claude: {type(exc).__name__}")

    if not ANTHROPIC_API_KEY:
        logger.error("Aucune clé ANTHROPIC_API_KEY configurée; Groq disponible=%s", bool(GROQ_API_KEY))
    logger.error("Tous les moteurs IA ont échoué. Détails internes: %s", ", ".join(errors) or "aucun moteur configuré")

    # Ne jamais exposer les clés ou les réponses brutes des fournisseurs aux visiteurs.
    raise HTTPException(
        status_code=502,
        detail="Les moteurs IA sont indisponibles. Vérifiez les clés API Anthropic/Groq dans les variables Render.",
    )


@app.get("/jean.png", include_in_schema=False)
async def pwa_logo():
    logo_path = BASE_DIR / "jean.png"
    if logo_path.exists():
        # Le fichier jean.png contient actuellement une image JPEG : servir le bon type MIME.
        return FileResponse(logo_path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=0, must-revalidate"})
    raise HTTPException(status_code=404, detail="Logo introuvable.")


@app.get("/manifest.webmanifest", include_in_schema=False)
async def pwa_manifest():
    manifest_path = BASE_DIR / "manifest.webmanifest"
    if manifest_path.exists():
        return FileResponse(manifest_path, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})
    raise HTTPException(status_code=404, detail="Manifest introuvable.")


@app.get("/sw.js", include_in_schema=False)
async def pwa_service_worker():
    worker_path = BASE_DIR / "sw.js"
    if worker_path.exists():
        return FileResponse(worker_path, media_type="application/javascript", headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
    raise HTTPException(status_code=404, detail="Service worker introuvable.")


@app.get("/icon.svg", include_in_schema=False)
async def pwa_icon():
    icon_path = BASE_DIR / "icon.svg"
    if icon_path.exists():
        return FileResponse(icon_path, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})
    raise HTTPException(status_code=404, detail="Icône introuvable.")


@app.get("/", include_in_schema=False)
async def frontend():
    index_path = BASE_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    return {"service": "Daniel Aura IA", "health": "/api/health", "chat": "/api/chat"}
