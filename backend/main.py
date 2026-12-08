import os
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import logging

from api import core_router, remote_router

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Smart TV Backend")

# Include modules
app.include_router(core_router, prefix="/api")
app.include_router(remote_router, prefix="/api/remote")

# Directories
base_dir = os.path.dirname(os.path.dirname(__file__))
frontend_dir = os.path.join(base_dir, "frontend")
templates_dir = os.path.join(frontend_dir, "templates")
static_dir = os.path.join(frontend_dir, "static")

# Serve specific pages
@app.get("/")
async def root():
    return FileResponse(os.path.join(templates_dir, "index.html"))

@app.get("/remote")
async def remote_ui():
    return FileResponse(os.path.join(templates_dir, "remote.html"))

@app.get("/sw.js")
async def service_worker():
    return FileResponse(os.path.join(static_dir, "sw.js"), media_type="application/javascript")

# Serve static assets
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
else:
    logger.warning("Static directory not found.")

if __name__ == "__main__":
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description="Smart TV Backend")
    parser.add_argument("--host", default=os.getenv("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    parser.add_argument("--ssl-certfile", default=os.getenv("SSL_CERTFILE"))
    parser.add_argument("--ssl-keyfile", default=os.getenv("SSL_KEYFILE"))
    args = parser.parse_args()

    if bool(args.ssl_certfile) != bool(args.ssl_keyfile):
        parser.error("Both --ssl-certfile and --ssl-keyfile must be provided together.")

    uvicorn_kwargs = {"host": args.host, "port": args.port, "reload": True}
    if args.ssl_certfile and args.ssl_keyfile:
        for path in (args.ssl_certfile, args.ssl_keyfile):
            if not os.path.isfile(path):
                parser.error(f"SSL file not found: {path}")
        uvicorn_kwargs["ssl_certfile"] = args.ssl_certfile
        uvicorn_kwargs["ssl_keyfile"] = args.ssl_keyfile
        logger.info("Starting server with HTTPS on %s:%s", args.host, args.port)
    else:
        logger.info("Starting server with HTTP on %s:%s", args.host, args.port)

    uvicorn.run("main:app", **uvicorn_kwargs)
