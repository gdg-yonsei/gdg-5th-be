-- 팀원 3이 메모리 저장과 검색을 구현할 때 사용할 초기 테이블입니다.
-- 새로운 데이터 볼륨의 첫 실행에서만 자동 적용됩니다.
-- 기존 볼륨에서는 rag-service 시작 시 memory_store._ensure_schema()가 확장과 컬럼을 추가합니다.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS memory_events (
    event_id UUID PRIMARY KEY,
    conversation_id TEXT NOT NULL CHECK (length(conversation_id) > 0),
    user_message TEXT NOT NULL,
    assistant_message TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS memory_events_conversation_idx
    ON memory_events (conversation_id, occurred_at DESC);

CREATE TABLE IF NOT EXISTS memory_chunks (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id UUID NOT NULL REFERENCES memory_events (event_id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL CHECK (chunk_index >= 0),
    content TEXT NOT NULL CHECK (length(btrim(content)) > 0),
    -- jhgan/ko-sroberta-multitask의 임베딩 차원. 모델을 바꾸면 차원도 맞춰야 합니다.
    embedding vector(768),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (event_id, chunk_index)
);

-- 중복 처리·저장 트랜잭션과 대화별 검색은 rag-service/memory_store.py에 있습니다.
-- 검색은 대화 범위 안에서 정확 검색(전수 비교)을 합니다. HNSW 인덱스는 전체에서 후보를 고른 뒤
-- 대화 필터를 적용해 결과가 top_k보다 적어질 수 있어 추가하지 않았습니다.

-- TODO (팀원 5): 채팅 목록과 원문 메시지를 보관할 대화 및 메시지 테이블을 설계하세요.
-- TODO (팀원 5): 대화별 메시지 순서, 최근 갱신 시각 및 메시지 중복 저장 방식을 정의하세요.
-- 위 메모리 테이블은 팀원 3의 검색용 저장소이며 채팅 내역 테이블은 별도로 설계하세요.
