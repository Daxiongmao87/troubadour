"""Entry point: uvicorn on configured bind/port."""
import uvicorn

from . import config
from .app import app

if __name__ == "__main__":
    uvicorn.run(app, host=config.BIND, port=config.PORT)
