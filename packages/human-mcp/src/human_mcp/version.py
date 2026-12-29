from importlib.metadata import version

VERSION = version("human-mcp")
API_VERSION = 2
VERSION_PATH = "/api/agent/version"
SUPPORTED_API_VERSIONS = range(2, 3)
SERVER_UPDATE_COMMAND = "docker compose pull && docker compose up -d"
