from __future__ import annotations

import os
import secrets
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from .db import Database
from .domain import DomainError, NewOrder, OrderType, Side
from .service import MarketService


class BootstrapRequest(BaseModel):
    cash: Decimal = Field(ge=0)
    positions: dict[str, int] = Field(default_factory=dict)


class OrderRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1, max_length=128)
    player_id: str = Field(min_length=1, max_length=128)
    side: Side
    order_type: OrderType
    quantity: int = Field(gt=0)
    limit_price: Decimal | None = None

    @model_validator(mode="after")
    def validate_price(self):
        if self.order_type is OrderType.LIMIT and (self.limit_price is None or self.limit_price <= 0):
            raise ValueError("limit_price must be positive for a limit order")
        if self.order_type is OrderType.MARKET and self.limit_price is not None:
            raise ValueError("market order cannot have limit_price")
        return self


class EventAckRequest(BaseModel):
    event_id: str = Field(min_length=1, max_length=128)


def parse_origins(value: str | None) -> list[str]:
    """Return an explicit allow-list; absent configuration means no browser CORS."""
    return [origin.strip() for origin in (value or "").split(",") if origin.strip()]


def create_app() -> FastAPI:
    database_path = os.getenv("MARKET_DATABASE_PATH", "market-engine.db")
    service = MarketService(Database(database_path), market_open=os.getenv("MARKET_CLOSED", "false").lower() != "true", max_quantity=int(os.getenv("MARKET_MAX_ORDER_QUANTITY", "1000000")))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.market = service
        yield

    app = FastAPI(
        title="FieldYield Market Engine API",
        version="1.0.0",
        description="Internal, versioned market service API. Authenticate with X-Market-Api-Key.",
        lifespan=lifespan,
    )
    origins = parse_origins(os.getenv("MARKET_CORS_ORIGINS"))
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Content-Type", "X-Request-ID", "X-Market-Api-Key"],
            expose_headers=["X-Request-ID"],
        )

    @app.middleware("http")
    async def correlation_id(request: Request, call_next):
        request.state.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    def require_service_key(x_market_api_key: str | None = Header(default=None)) -> None:
        configured_key = os.getenv("MARKET_API_KEY")
        if not configured_key:
            # Deliberately convenient for local development only. Deployments must
            # set a long, randomly generated value through their secret manager.
            if os.getenv("MARKET_ENV", "development") == "production":
                raise HTTPException(status_code=503, detail="MARKET_API_KEY is not configured")
            return
        if not x_market_api_key or not secrets.compare_digest(x_market_api_key, configured_key):
            raise HTTPException(status_code=401, detail="Invalid service credentials")

    @app.exception_handler(DomainError)
    async def domain_error(_: Request, exc: DomainError):
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready():
        service.db.conn.execute("SELECT 1").fetchone()
        return {"status": "ready"}

    @app.post("/v1/users/{user_id}/bootstrap", status_code=status.HTTP_201_CREATED)
    def bootstrap(user_id: str, payload: BootstrapRequest, _: None = Depends(require_service_key)):
        service.bootstrap_user(user_id, payload.cash, payload.positions)
        return {"user_id": user_id, "created": True}

    @app.post("/v1/orders", status_code=status.HTTP_201_CREATED)
    def submit(payload: OrderRequest, _: None = Depends(require_service_key)):
        return service.submit(NewOrder(**payload.model_dump()))

    @app.delete("/v1/orders/{order_id}")
    def cancel(order_id: str, user_id: str, _: None = Depends(require_service_key)):
        return service.cancel(order_id, user_id)

    @app.get("/v1/users/{user_id}/players/{player_id}/snapshot")
    def snapshot(user_id: str, player_id: str, _: None = Depends(require_service_key)):
        return service.snapshot(user_id, player_id)

    @app.get("/v1/orders/{order_id}")
    def get_order(order_id: str, user_id: str | None = None, _: None = Depends(require_service_key)):
        return service.get_order(order_id, user_id)

    @app.get("/v1/events")
    def events(limit: int = 100, _: None = Depends(require_service_key)):
        if not 1 <= limit <= 500:
            return JSONResponse(status_code=422, content={"error": {"code": "INVALID_LIMIT", "message": "limit must be 1..500"}})
        return {"delivery": "at-least-once", "events": service.pending_events(limit)}

    @app.post("/v1/events/ack")
    def acknowledge_event(payload: EventAckRequest, _: None = Depends(require_service_key)):
        service.acknowledge_event(payload.event_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


app = create_app()
