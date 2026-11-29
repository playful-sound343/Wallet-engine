FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Run as an unprivileged user rather than root.
RUN useradd --create-home --uid 10001 wallet
COPY --chown=wallet:wallet . .
USER wallet

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
