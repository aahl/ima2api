import aiohttp
import logging
from aiohttp import web

from .ima import ImaClient, ImaCookie
from .util import _LOGGER

logging.basicConfig(level=logging.INFO)
IMA_CLIENT = ImaClient(logger=_LOGGER)


@web.middleware
async def cors_auth_middleware(request, handler):
    request.response_factory = lambda: web.StreamResponse()
    response = await handler(request)
    response.headers[aiohttp.hdrs.ACCESS_CONTROL_ALLOW_ORIGIN] = "*"
    response.headers[aiohttp.hdrs.ACCESS_CONTROL_ALLOW_METHODS] = "GET, POST, OPTIONS"
    response.headers[aiohttp.hdrs.ACCESS_CONTROL_ALLOW_HEADERS] = "Content-Type, Authorization"
    return response

app = web.Application(logger=_LOGGER, middlewares=[cors_auth_middleware])
app.on_startup.append(IMA_CLIENT.on_init)
app.on_cleanup.append(IMA_CLIENT.on_close)

app.router.add_get("/v1/models", IMA_CLIENT.get_models)
app.router.add_get("/v1/token/refresh", IMA_CLIENT.refresh_token)
app.router.add_post("/v1/chat/completions", IMA_CLIENT.chat_completions)
app.router.add_route("*", "/v1/audio/speech", IMA_CLIENT.audio_speech)


web.run_app(app, host="0.0.0.0", port=80)
