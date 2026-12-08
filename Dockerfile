FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY pill_identify.py med_profile.py label_text.py report.py server.py ./
EXPOSE 8000
CMD ["python", "server.py"]
