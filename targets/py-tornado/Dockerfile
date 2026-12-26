FROM python:3.12-slim
WORKDIR /app
COPY py-tornado/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY _lib/py /lib
COPY py-tornado/app.py .
EXPOSE 8080
CMD ["python", "app.py"]
