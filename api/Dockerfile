FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# LibreOffice Writer (no GUI) turns Word / ODT / RTF / TXT uploads into PDF.
# Fonts metric-compatible with Arial/Times/Calibri/Cambria keep layouts right.
# jpegtran: lossless JPEG optimisation inside PDFs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui \
        fonts-liberation fonts-dejavu-core fonts-crosextra-carlito fonts-crosextra-caladea \
        libjpeg-turbo-progs \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN useradd --create-home app && chown -R app /app
USER app
ENV HOME=/home/app

EXPOSE 8000
# 3 workers x 4 threads: PDF rendering and SMTP sends are I/O heavy.
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--threads", "4", "--timeout", "120", "--access-logfile", "-"]
