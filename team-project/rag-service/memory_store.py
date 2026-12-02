"""팀원 3: 대화 메모리의 분할·임베딩·저장(PostgreSQL + pgvector)과 대화별 검색.

모든 공개 함수는 동기 함수입니다. 이벤트 루프에서는 asyncio.to_thread로 감싸서 호출하세요.
"""
from datetime import datetime, timezone
import logging
import os
import uuid

import numpy as np
import psycopg
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool
from sentence_transformers import SentenceTransformer
import torch

logger = logging.getLogger("uvicorn.error")

EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "jhgan/ko-sroberta-multitask")
# 0이면 모델의 max_seq_length에 맞춰 자동 결정합니다.
CHUNK_TOKENS = int(os.getenv("CHUNK_TOKENS", "0"))
CHUNK_OVERLAP_TOKENS = int(os.getenv("CHUNK_OVERLAP_TOKENS", "20"))
# torch는 기본으로 모든 vCPU를 쓰는데, Docker Desktop에서는 이게 오히려 수십 배 느려졌습니다(8개: ~550ms, 4개: ~30ms).
TORCH_NUM_THREADS = int(os.getenv("TORCH_NUM_THREADS", "4"))
# 청크 경계에서 다시 토큰화할 때 토큰 수가 조금 달라질 수 있어 남겨두는 여유분입니다.
_SPECIAL_AND_MARGIN_TOKENS = 8

_model: SentenceTransformer | None = None
_pool: ConnectionPool | None = None
_chunk_tokens = 0


def init() -> None:
    """모델을 로드하고 스키마를 보장한 뒤 커넥션 풀을 엽니다. 앱 시작 시 한 번 호출합니다."""
    global _model, _pool, _chunk_tokens
    torch.set_num_threads(min(TORCH_NUM_THREADS, os.cpu_count() or 1))
    _model = SentenceTransformer(EMBEDDING_MODEL, device="cpu")
    limit = _model.max_seq_length - _SPECIAL_AND_MARGIN_TOKENS
    _chunk_tokens = min(CHUNK_TOKENS, limit) if CHUNK_TOKENS > 0 else limit
    if CHUNK_OVERLAP_TOKENS >= _chunk_tokens:
        raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than the chunk size")

    # register_vector는 vector 타입이 있어야 동작하므로 풀을 열기 전에 확장부터 만듭니다.
    _ensure_schema(_model.get_embedding_dimension())
    _pool = ConnectionPool(
        kwargs={"autocommit": True},
        configure=register_vector,
        min_size=1,
        max_size=int(os.getenv("PG_POOL_MAX", "5")),
        open=True,
    )
    logger.info(
        "memory_store ready: model=%s max_seq_length=%d chunk_tokens=%d overlap=%d",
        EMBEDDING_MODEL, _model.max_seq_length, _chunk_tokens, CHUNK_OVERLAP_TOKENS,
    )


def close() -> None:
    if _pool is not None:
        _pool.close()


def _ensure_schema(dim: int) -> None:
    # init.sql은 빈 볼륨의 첫 실행에만 적용되므로 기존 볼륨을 위해 여기서도 멱등하게 보장합니다.
    # PG* 환경변수(PGHOST, PGUSER 등)로 접속합니다.
    with psycopg.connect(autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute(
            f"ALTER TABLE memory_chunks ADD COLUMN IF NOT EXISTS embedding vector({int(dim)})"
        )


def extract_texts(user_message: str, assistant_message: str) -> list[str]:
    """한 턴의 대화에서 저장할 텍스트 목록을 만듭니다.

    지금은 원문을 그대로 저장합니다. 팀이 LLM 사실 추출 방식으로 결정하면
    이 함수만 "사실 문장 목록"을 반환하도록 교체하면 됩니다.
    """
    parts = []
    if user_message.strip():
        parts.append(f"사용자: {user_message.strip()}")
    if assistant_message.strip():
        parts.append(f"어시스턴트: {assistant_message.strip()}")
    return ["\n".join(parts)] if parts else []


def split_into_chunks(text: str) -> list[str]:
    """모델 토크나이저 기준으로 토큰 수가 한도를 넘지 않도록 겹치는 창으로 자릅니다.

    오프셋으로 원문을 잘라내므로 디코딩으로 띄어쓰기가 바뀌는 문제가 없습니다.
    """
    enc = _model.tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
    offsets = enc["offset_mapping"]
    if not offsets:
        return []
    chunks = []
    step = _chunk_tokens - CHUNK_OVERLAP_TOKENS
    for start in range(0, len(offsets), step):
        end = min(start + _chunk_tokens, len(offsets))
        chunk = text[offsets[start][0]:offsets[end - 1][1]].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(offsets):
            break
    return chunks


def _embed(texts: list[str]) -> np.ndarray:
    return _model.encode(texts, convert_to_numpy=True, show_progress_bar=False)


def store(
    conversation_id: str,
    user_message: str,
    assistant_message: str,
    event_id: str | None = None,
    occurred_at: datetime | None = None,
) -> bool:
    """한 턴을 저장합니다. 새로 저장했으면 True, 같은 event_id가 이미 있으면 False."""
    event_id = event_id or str(uuid.uuid4())
    occurred_at = occurred_at or datetime.now(timezone.utc)

    with _pool.connection() as conn:
        # 재전송된 이벤트라면 임베딩 계산 전에 빠르게 끝냅니다.
        if conn.execute(
            "SELECT 1 FROM memory_events WHERE event_id = %s", (event_id,)
        ).fetchone():
            logger.info("Duplicate memory event skipped: %s", event_id)
            return False

        chunks = [c for t in extract_texts(user_message, assistant_message) for c in split_into_chunks(t)]
        embeddings = _embed(chunks) if chunks else []

        # 이벤트와 청크를 한 트랜잭션으로 저장합니다. 동시에 같은 이벤트가 들어와도
        # ON CONFLICT로 한쪽만 성공하고, 실패한 쪽은 청크를 쓰지 않습니다.
        with conn.transaction():
            inserted = conn.execute(
                """
                INSERT INTO memory_events
                    (event_id, conversation_id, user_message, assistant_message, occurred_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (event_id) DO NOTHING
                RETURNING event_id
                """,
                (event_id, conversation_id, user_message, assistant_message, occurred_at),
            ).fetchone()
            if inserted is None:
                logger.info("Duplicate memory event skipped: %s", event_id)
                return False
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO memory_chunks (event_id, chunk_index, content, embedding)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [(event_id, i, c, e) for i, (c, e) in enumerate(zip(chunks, embeddings))],
                )
    logger.info("Stored memory event %s (%d chunks)", event_id, len(chunks))
    return True


def search(conversation_id: str, query: str, top_k: int = 5) -> list[dict]:
    """같은 conversation_id의 청크만 대상으로 코사인 유사도 상위 top_k개를 반환합니다."""
    query_embedding = _embed([query])[0]
    # HNSW 같은 근사 인덱스는 전체에서 후보를 뽑은 뒤 대화 필터를 적용하므로 결과가
    # top_k보다 적게 나올 수 있습니다. 대화별 청크 수는 작아서 정확 검색(전수 비교)을 씁니다.
    with _pool.connection() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.content, 1 - (c.embedding <=> %s) AS score
            FROM memory_chunks c
            JOIN memory_events e ON e.event_id = c.event_id
            WHERE e.conversation_id = %s AND c.embedding IS NOT NULL
            ORDER BY c.embedding <=> %s
            LIMIT %s
            """,
            (query_embedding, conversation_id, query_embedding, top_k),
        ).fetchall()
    return [{"id": str(r[0]), "content": r[1], "score": float(r[2])} for r in rows]


def mode() -> str:
    return "pgvector"
