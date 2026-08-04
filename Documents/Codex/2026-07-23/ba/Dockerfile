FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
ENV MARKET_DATABASE_PATH=/data/market-engine.db
ENV MARKET_ENV=production
EXPOSE 8000
CMD ["uvicorn", "market_engine.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
