FROM python:3.12-slim
WORKDIR /app
COPY server.py calendar.json ./
ENV PORT=8080 STATE_FILE=/data/state.json
VOLUME /data
EXPOSE 8080
CMD ["python", "server.py"]
