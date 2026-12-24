FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1

WORKDIR /app
COPY requirements.txt /app/mock_site/requirements.txt
RUN pip install --no-cache-dir -r /app/mock_site/requirements.txt

COPY . /app/mock_site

EXPOSE 8100
CMD ["uvicorn", "mock_site.app:app", "--host", "0.0.0.0", "--port", "8100"]
