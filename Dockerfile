FROM python:3.13-slim
WORKDIR /app
COPY engine.py validate.py compiler.py server.py ./
ENV PYTHONUNBUFFERED=1 PORT=8080
EXPOSE 8080
CMD ["python", "server.py"]
