FROM mcr.microsoft.com/playwright/python:v1.50.0-jammy
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8080
# Railway sets $PORT; default to 8080 for local Docker runs
CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT:-8080} --timeout 900 --workers 1 app:app"]
