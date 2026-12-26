FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 ca-certificates && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -c "import argostranslate.package as p; p.update_package_index(); packages=p.get_available_packages(); pkg=next(x for x in packages if x.from_code == 'en' and x.to_code == 'fa'); p.install_from_path(pkg.download())"
COPY main.py paper_trading.py backtest_strategy.py scalp_strategy.py source_integrations.py market_models.py market_model_backtest.py ./
EXPOSE 10000
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
