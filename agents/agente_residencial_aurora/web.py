"""API HTTP do assistente residencial."""
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from google.adk import Runner
from google.adk.apps import App
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel
from . import storage
from .agent import root_agent

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")
APP_NAME = "residencial_aurora"
SESSION_DB = os.environ.get("AURORA_SESSION_DB", str(ROOT / ".adk" / "sessions.db"))
if not SESSION_DB.strip():
    SESSION_DB = str(ROOT / ".adk" / "sessions.db")
Path(SESSION_DB).parent.mkdir(parents=True, exist_ok=True)
session_service = SqliteSessionService(SESSION_DB)
runner = Runner(app=App(name=APP_NAME, root_agent=root_agent), session_service=session_service)


@asynccontextmanager
async def lifespan(_: FastAPI):
    storage.initialize()
    yield


app = FastAPI(title="Assistente Residencial Aurora", lifespan=lifespan)


class CreateSession(BaseModel):
    apartamento: str


class Message(BaseModel):
    texto: str


class Confirmation(BaseModel):
    id: str
    confirmado: bool


async def get_session(session_id: str):
    # user_id está persistido na própria sessão; o id público é imprevisível.
    for apartment in ("101", "102", "201", "202", "301", "302"):
        session = await session_service.get_session(app_name=APP_NAME, user_id=apartment, session_id=session_id)
        if session: return session
    return None


async def run_message(session, text: str):
    answer = ""
    content = types.Content(role="user", parts=[types.Part.from_text(text=text)])
    async for event in runner.run_async(session_id=session.id, user_id=session.user_id, new_message=content):
        if event.is_final_response() and event.content and event.content.parts:
            answer = "\n".join(p.text for p in event.content.parts if p.text)
    return {"resposta": answer, "confirmacoes_pendentes": storage.pending(session.id)}


@app.post("/sessoes", status_code=201)
async def create_session(request: CreateSession):
    session = await session_service.create_session(app_name=APP_NAME, user_id=request.apartamento, state={"apartamento": request.apartamento})
    return {"session_id": session.id}


@app.post("/sessoes/{session_id}/mensagens")
async def send_message(session_id: str, request: Message):
    session = await get_session(session_id)
    if not session: raise HTTPException(404, "Sessão não encontrada.")
    return await run_message(session, request.texto)


@app.post("/sessoes/{session_id}/confirmacoes")
async def confirm(session_id: str, request: Confirmation):
    session = await get_session(session_id)
    if not session: raise HTTPException(404, "Sessão não encontrada.")
    pending = storage.claim_confirmation(session.id, request.id)
    if pending is None: raise HTTPException(409, "Confirmação inexistente ou já respondida nesta sessão.")
    if not pending.get("function_call_id"):
        storage.release_confirmation(request.id)
        raise HTTPException(409, "Não foi possível correlacionar a confirmação à chamada original.")
    try:
        # The API confirmation is the authorization boundary. Execute the
        # domain write here rather than asking the LLM to resume a tool call:
        # the latter can produce a success message without invoking the tool.
        result = storage.execute_confirmed_tool(
            pending["function_call_id"], request.confirmado
        )
    except Exception:
        storage.release_confirmation(request.id)
        raise
    details = json.loads(pending["details"])
    if not request.confirmado:
        if pending["action"] == "reservar_area":
            answer = f"A solicitação de reserva foi recusada. Nenhuma reserva foi registrada para {details['data']}."
        else:
            answer = "A autorização do visitante foi recusada. Nenhuma alteração foi realizada."
    elif result.get("ok") and pending["action"] == "reservar_area":
        answer = f"A reserva foi confirmada com sucesso para {details['data']} (código: {result['codigo']})."
    elif result.get("ok"):
        answer = "A autorização do visitante foi registrada com sucesso."
    else:
        answer = result.get("mensagem", "Não foi possível concluir a solicitação.")
    return {"resposta": answer, "confirmacoes_pendentes": storage.pending(session.id)}


@app.get("/sessoes/{session_id}/eventos")
async def events(session_id: str):
    session = await get_session(session_id)
    if not session: raise HTTPException(404, "Sessão não encontrada.")
    return [event.model_dump(mode="json", exclude_none=True) for event in session.events]


@app.get("/apartamentos/{apartment}/reservas")
async def apartment_reservations(apartment: str):
    return storage.reservations(apartment)


@app.get("/apartamentos/{apartment}/visitantes")
async def apartment_visitors(apartment: str):
    return storage.visitors(apartment)
