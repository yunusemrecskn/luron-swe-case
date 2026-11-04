FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY callpipe callpipe
COPY migrations migrations
COPY seed seed
COPY tests tests
COPY crm-mock crm-mock
# Runs as a normal user: a compromise of the worker does not get root in the container.
RUN useradd --create-home app && mkdir -p /secrets /models && chown app /secrets /models
USER app
