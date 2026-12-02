FROM python:3.12-slim
ENV HF_HOME=/models
WORKDIR /app
# GPU용 CUDA 패키지(수 GB)가 함께 설치되지 않도록 CPU 전용 torch를 먼저 설치합니다.
RUN pip install --no-cache-dir torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
COPY rag-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# 실행 시 다운로드하지 않도록 빌드 중에 임베딩 모델을 이미지에 넣어둡니다.
ARG EMBEDDING_MODEL=jhgan/ko-sroberta-multitask
ENV EMBEDDING_MODEL=${EMBEDDING_MODEL}
RUN python -c "import os; from sentence_transformers import SentenceTransformer; SentenceTransformer(os.environ['EMBEDDING_MODEL'])"
ENV HF_HUB_OFFLINE=1
COPY proto /proto
RUN python -m grpc_tools.protoc -I /proto --python_out=. --grpc_python_out=. /proto/chat.proto
COPY rag-service/main.py rag-service/memory_consumer.py rag-service/memory_store.py ./
EXPOSE 8000 50052
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
