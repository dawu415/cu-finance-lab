# The shared MCP server: the tools, the saved reports and the policy. Nothing else from the repo.
FROM python:3.12-slim
WORKDIR /app
COPY requirements-server.txt .
RUN pip install --no-cache-dir -r requirements-server.txt
COPY cu_tools ./cu_tools
COPY reports ./reports
COPY mcp_server ./mcp_server

# Not root. /exports and /logs are owned by the app user so named volumes start writable.
RUN useradd --uid 10001 --create-home app && mkdir -p /exports /logs && chown app /exports /logs
USER app

ENV MCP_HOST=0.0.0.0 MCP_PORT=8765 PYTHONUNBUFFERED=1
EXPOSE 8765
CMD ["python", "mcp_server/server.py", "--http"]
