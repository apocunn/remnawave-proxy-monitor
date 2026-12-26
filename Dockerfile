FROM python:3.12-slim
COPY --from=ghcr.io/sagernet/sing-box:v1.12.0 /usr/local/bin/sing-box /usr/local/bin/sing-box
ADD https://github.com/XTLS/Xray-core/releases/download/v26.12.22/Xray-linux-64.zip /tmp/xray.zip
RUN python -c "import zipfile; zipfile.ZipFile('/tmp/xray.zip').extract('xray', '/usr/local/bin')" && chmod +x /usr/local/bin/xray && rm /tmp/xray.zip
RUN pip install --no-cache-dir "httpx[socks]==0.28.1"
WORKDIR /app
COPY monitor.py .
CMD ["python", "-u", "monitor.py"]
