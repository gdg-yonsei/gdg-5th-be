"""팀원 3: 대화 메모리 검색(Retrieve)과 저장(StoreMemory)을 gRPC와 HTTP로 제공합니다."""
from contextlib import asynccontextmanager
from contextlib import suppress
import asyncio
import logging

import grpc
from fastapi import FastAPI
from pydantic import BaseModel, Field

import chat_pb2 as pb
import chat_pb2_grpc as rpc
import memory_store
from memory_consumer import consume_memory

logger = logging.getLogger("uvicorn.error")

class RagService(rpc.RagServiceServicer):
    async def Retrieve(self, request, context):
        chunks = await asyncio.to_thread(
            memory_store.search, request.conversation_id, request.query
        )
        return pb.RetrieveResponse(chunks=[pb.ContextChunk(**c) for c in chunks])

    async def StoreMemory(self, request, context):
        stored = await asyncio.to_thread(
            memory_store.store,
            request.conversation_id,
            request.user_message,
            request.assistant_message,
        )
        return pb.StoreMemoryResponse(stored=stored)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 모델 로딩과 스키마 확인은 오래 걸리는 동기 작업이라 스레드에서 실행합니다.
    await asyncio.to_thread(memory_store.init)
    server = grpc.aio.server()
    rpc.add_RagServiceServicer_to_server(RagService(), server)
    if server.add_insecure_port("[::]:50052") == 0:
        raise RuntimeError("Could not bind gRPC port 50052")
    await server.start()
    app.state.grpc_server = server
    consumer_task = asyncio.create_task(consume_memory())
    try:
        yield
    finally:
        consumer_task.cancel()
        with suppress(asyncio.CancelledError):
            await consumer_task
        await server.stop(grace=3)
        await asyncio.to_thread(memory_store.close)

app = FastAPI(title="RAG Service", version="0.2.0", lifespan=lifespan)

class RetrieveRequest(BaseModel):
    conversation_id: str = Field(min_length=1)
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=50)

class MemoryRequest(BaseModel):
    conversation_id: str = Field(min_length=1)
    user_message: str
    assistant_message: str
    event_id: str | None = None

@app.get("/health")
async def health():
    return {"status": "ok", "mode": memory_store.mode(), "model": memory_store.EMBEDDING_MODEL}

@app.post("/retrieve")
async def retrieve(request: RetrieveRequest):
    chunks = await asyncio.to_thread(
        memory_store.search, request.conversation_id, request.query, request.top_k
    )
    return {"chunks": chunks}

@app.post("/memories")
async def store_memory(request: MemoryRequest):
    stored = await asyncio.to_thread(
        memory_store.store,
        request.conversation_id,
        request.user_message,
        request.assistant_message,
        request.event_id,
    )
    return {"stored": stored}
