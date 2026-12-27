FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/
COPY wsgi.py config.py ./
ENV FLASK_APP=app
ENV PYTHONPATH=/app
EXPOSE 5000
# Exactly one worker: the printer poller runs inside the app process
CMD ["gunicorn", "-w", "1", "--threads", "4", "-b", "0.0.0.0:5000", "--timeout", "30", "wsgi:app"]
