"""Application factory for the CEDM cloud service."""

from sanic import Request, Sanic, json
from sanic.response import HTTPResponse
from sanic_ext import Extend


def create_app() -> Sanic:
    """Build the HTTP application without opening external connections."""
    app = Sanic("device_manager")
    app.config.OAS = False
    app.config.CORS = False
    Extend(app)

    @app.get("/health")
    async def health(request: Request) -> HTTPResponse:
        # Liveness only. No database or Redis readiness claim.
        return json({"code": 0, "message": "success", "data": {"status": "ok"}})

    return app
