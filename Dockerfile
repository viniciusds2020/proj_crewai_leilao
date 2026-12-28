FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 CREWAI_STORAGE_DIR=/app/data/crewai
COPY . .
RUN pip install --no-cache-dir -e .
EXPOSE 8000
CMD ["python","-m","desconto_real.main","servir"]
