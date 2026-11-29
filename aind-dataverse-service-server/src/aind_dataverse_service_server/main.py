"""Starts and runs a FastAPI Server"""

from asyncio import Semaphore
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi_cache import FastAPICache
from fastapi_cache.backends.inmemory import InMemoryBackend
from fastapi_cache.backends.redis import RedisBackend
from redis.asyncio import from_url  # noqa
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from aind_dataverse_service_server import __version__ as service_version
from aind_dataverse_service_server.configs import settings
from aind_dataverse_service_server.route import router

description = """
## aind-dataverse-service

Service to pull data from Allen Institute's Dataverse database.

"""


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Init cache and add to lifespan of app"""
    # noinspection PyUnresolvedReferences
    app.state.semaphore = Semaphore(settings.app_concurrency_limit)
    if settings.redis_url is not None:
        # Time out instead of hanging if Redis is unreachable, and replace
        # dead connections (e.g., after a Redis restart) instead of failing
        redis = from_url(
            settings.redis_url.unicode_string(),
            socket_timeout=5,
            socket_connect_timeout=5,
            health_check_interval=30,
            retry=Retry(ExponentialBackoff(), 3),
            retry_on_error=[RedisConnectionError, RedisTimeoutError],
        )
        FastAPICache.init(RedisBackend(redis), prefix="fastapi-cache")
    else:
        FastAPICache.init(InMemoryBackend(), prefix="fastapi-cache")
    yield


# noinspection PyTypeChecker
app = FastAPI(
    title="aind-dataverse-service",
    description=description,
    summary="Retrieves information from Dataverse.",
    version=service_version,
    lifespan=lifespan,
)

# noinspection PyTypeChecker
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)
app.include_router(router)
