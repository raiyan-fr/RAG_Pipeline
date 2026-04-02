# -----------------------------------------------------------------------------
# Base image
# -----------------------------------------------------------------------------
FROM python:3.12-slim

WORKDIR /app

# -----------------------------------------------------------------------------
# System dependencies
# -----------------------------------------------------------------------------
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# -----------------------------------------------------------------------------
# Install Python dependencies
# -----------------------------------------------------------------------------
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# -----------------------------------------------------------------------------
# Copy only needed files
# -----------------------------------------------------------------------------
COPY app/ ./app/
COPY static/ ./static/
COPY firebase_key.json /app/firebase_key.json

# -----------------------------------------------------------------------------
# Environment
# -----------------------------------------------------------------------------
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    GOOGLE_APPLICATION_CREDENTIALS=/app/firebase_key.json

EXPOSE 8080

# -----------------------------------------------------------------------------
# Start app
# -----------------------------------------------------------------------------
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]