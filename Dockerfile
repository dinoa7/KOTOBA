# KOTOBA demo image. Defaults to the keyless demo (DEMO=1) with the sample
# deck loaded, so it runs anywhere without secrets. To run it live instead:
#   docker run -p 8000:8000 -e DEMO=0 -e COHERE_API_KEY=... kotoba
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEMO=1 \
    SEED_SAMPLE_DECK=1 \
    KOTOBA_DATA_DIR=/tmp/kotoba-data \
    PORT=8000

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY frontend ./frontend
COPY prompts ./prompts
COPY samples ./samples

RUN useradd --create-home kotoba
USER kotoba

EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
