# API image for Render (and local docker compose). Heavy work that needs OCR/crawling can run in GitHub Actions,
# so Tesseract/poppler are intentionally NOT installed. PDF branding uses PyMuPDF, which ships as a wheel.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv

COPY pyproject.toml constraints.txt ./
# Install dependencies first for layer caching; the empty package dir lets setuptools resolve the project.
RUN mkdir app && touch app/__init__.py && pip install -c constraints.txt . && rm -rf app

COPY alembic.ini ./
COPY app ./app
# The front and back cover pages used by PDF branding (COVER_FRONT_PATH / COVER_BACK_PATH).
COPY public ./public

RUN useradd --create-home appuser && mkdir -p /srv/data /srv/.storage && chown -R appuser /srv
USER appuser

EXPOSE 8000
# Migrations run at start (alembic is idempotent: nothing happens when the schema is current). Set RUN_MIGRATIONS=false to skip.
CMD ["sh", "-c", "if [ \"${RUN_MIGRATIONS:-true}\" = \"true\" ]; then alembic upgrade head; fi && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
