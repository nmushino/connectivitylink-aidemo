FROM registry.access.redhat.com/ubi9/python-311:latest
WORKDIR /opt/app-root/src
COPY router/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY router/ router/
COPY ui/ ui/
ENV UI_DIR=/opt/app-root/src/ui
WORKDIR /opt/app-root/src/router
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
