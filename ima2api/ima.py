import os
import json
import time
import aiohttp
import logging
from aiohttp import web
from base64 import b64decode

from .util import (
    _LOGGER,
    Dict,
    ChatCompletions,
    check_auth,
    fix_wav_header,
    ffmpeg_transcoder,
)

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36 IMA/138.0.7204.3669"

class ImaClient:
    session = None
    def __init__(self, logger=None):
        self.cookie = ImaCookie().from_str(os.getenv("IMA_COOKIE", ""))
        self.logger = logger or logging.getLogger(__name__)
        self.models = {}

    async def on_init(self, *args):
        if not self.session:
            self.session = aiohttp.ClientSession(
                base_url=b64decode("aHR0cHM6Ly9pbWEucXEuY29tL2NnaS1iaW4v").decode(),
            )
        return self.session

    async def on_close(self, *args):
        if self.session:
            await self.session.close()
            self.session = None

    async def post(self, api, json=None, headers=None, **kwargs):
        self.logger.info("%s: %s", api, json)
        return await self.session.post(
            api,
            json=json,
            headers={
                aiohttp.hdrs.ACCEPT: "application/json",
                aiohttp.hdrs.ACCEPT_LANGUAGE: "zh-CN,zh;q=0.9",
                aiohttp.hdrs.USER_AGENT: USER_AGENT,
                "from_browser_ima": "1",
                "x-ima-bkn": self.cookie.get_bkn(),
                "x-ima-cookie": self.cookie.to_str(),
                **(headers or {}),
            },
            **kwargs,
        )

    async def refresh_token(self, request=None):
        if request:
            self.logger.info("%s", request.rel_url)
        res = await self.post("auth_login/refresh", {
            "user_id": self.cookie.uid,
            "refresh_token": self.cookie.refresh_token,
        })
        result = await res.json() or {}
        self.logger.info("Refresh token: %s", await res.text())
        if token := result.get("token"):
            self.cookie["IMA-TOKEN"] = token
        return web.Response(body=await res.text(), status=res.status, headers={
            aiohttp.hdrs.CONTENT_TYPE: res.headers.get(aiohttp.hdrs.CONTENT_TYPE),
        })

    async def get_all_models(self, renew=None):
        if not self.models or renew:
            self.models = {}
            res = await self.post("intelligent_assistant_http_nl/get_models", {}) or {}
            data = await res.json()
            models = data.pop("models", [])
            for model in models:
                id = model.get("model_name", "").lower().replace(" ", "-")
                model.update({"id": id})
                self.models[id] = model
        return self.models

    async def get_models(self, request):
        self.logger.info("%s", request.rel_url)
        models = await self.get_all_models()
        return web.json_response({"data": models.values()})

    async def assistant_qa(self, session_id, model=None, enhancement=None, **kwargs):
        models = await self.get_all_models()
        model_info = models.get(model) or {}
        if enhancement is None:
            enhancement = model_info.get("enable_enhancement", False)
        res = await self.post(
            "assistant/qa",
            {
                "session_id": session_id,
                "robot_type": 10000,
                "question": "",
                "question_type": 2,
                "client_id": "",
                "model_info": {
                    "model_type": model_info.get("model_type", 5),
                    "enable_enhancement": enhancement,
                },
                "history_info": {},
                **kwargs,
            },
            headers={
                aiohttp.hdrs.ACCEPT: "text/event-stream",
            },
            timeout=aiohttp.ClientTimeout(total=None, sock_read=None, sock_connect=60),
        )
        res.raise_for_status()
        buffer = b""
        async for chunk in res.content.iter_any():
            buffer += chunk
            if b"\n" not in chunk:
                continue
            lines = buffer.split(b"\n")
            buffer = lines.pop()
            for line_bytes in lines:
                if line_bytes:
                    yield line_bytes.decode().strip()
        if buffer:
            yield buffer.decode().strip()

    async def init_session(self, data=None, retries=0):
        res = await self.post("session_logic/init_session", data or {})
        try:
            result = await res.json()
        except Exception:
            result = {"text": await res.text()}
        if res.status == 401 or result.get("code") == 600001:
            self.logger.info("Auth failed: %s", [result, str(res.request_info)])
            await self.refresh_token()
            if retries < 3:
                return await self.init_session(data, retries=retries + 1)
        return res

    async def bind_media_to_session(self, session_id, media_info=None, media_req=None, data=None):
        return await self.post("session_logic/bind_media_to_session", {
            "session_id": session_id,
            "create_media_req": {
                "media_type": 2,
                "title": "",
                "web_url": "http://localhost",
                "raw_ext_info": {
                    "web_media_info": {
                        "content": "",
                        "cover_urls": [],
                        "jump_url": "",
                        "logo": "",
                        "title": "",
                        "md_5_sum": "",
                        **(media_info or {}),
                    },
                },
                **(media_req or {}),
            },
            **(data or {}),
        })

    async def chat_completions(self, request):
        self.logger.info("%s", request.rel_url)
        if not await check_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        payload = ChatCompletions(await request.json())
        if not payload.messages:
            return web.json_response({"error": "Invalid request"}, status=400)
        message = payload.messages[-1]
        res = await self.init_session({
            "name": message.content,
            "sessionType": 0,
            "envInfo": {"robotType": 10000, "interactType": 2},
        })
        session_id = (await res.json() or {}).get("session_id")
        if not session_id:
            return web.Response(body=await res.text(), status=res.status, headers={
                aiohttp.hdrs.CONTENT_TYPE: res.headers.get(aiohttp.hdrs.CONTENT_TYPE),
            })

        resp = web.StreamResponse(status=res.status, headers={
            aiohttp.hdrs.CONTENT_TYPE: "text/event-stream",
            aiohttp.hdrs.CACHE_CONTROL: "no-cache",
            aiohttp.hdrs.CONNECTION: "keep-alive",
        })
        await resp.prepare(request)

        event = None
        extra = {}
        if knowledge_ids := payload.get("knowledge_ids"):
            extra = {
                "command_info": {
                    "type": 14,
                    "knowledge_qa_info": {"knowledge_ids": knowledge_ids},
                },
            }
        async for line in self.assistant_qa(
            session_id,
            model=payload.model,
            question=message.content,
            question_type=2,
            robot_type=10000,
            **extra,
        ):
            if line.startswith("event:"):
                event = line[6:].strip()
                continue
            elif not line.startswith("data:"):
                if line:
                    _LOGGER.debug("New line: %s", line)
                continue
            text = line[5:].strip()
            if text == "[DONE]":
                await resp.write(f"{line}\n\n".encode())
                break
            try:
                data = json.loads(text)
                if isinstance(data, dict):
                    data = Dict(data)
            except ValueError:
                _LOGGER.warning("Not json: %s ... %s", text[0:100], text[-100:])
                continue
            choice = {}
            delta = {"content": ""}
            if event == "THINKING" and data.Message:
                delta = {"reasoning_content": data.Message}
            elif event == "MESSAGE":
                delta = {"content": data.Text}
            elif event == "SEARCH_MEDIAS":
                delta = {"reasoning_content": "", event.lower(): data}
            elif event == "SUGGEST_QUESTION":
                delta = {"content": "", event.lower(): data}
            elif event == "COMPLETED":
                choice = {"finish_reason": "stop"}
            else:
                continue
            chunk = {
                "id": session_id,
                "created": int(time.time()),
                "object": "chat.completion.chunk",
                "model": payload.model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", **delta},
                        **choice,
                    },
                ],
            }
            await resp.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
        await resp.write_eof()
        return resp


    async def audio_speech(self, request):
        self.logger.info("%s", request.rel_url)
        if not await check_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        stream = b""
        payload = await request.json() if request.content_type == "application/json" else request.query
        content = payload.get("input")
        if not content:
            return web.Response(body=stream, status=400)
        speed = round(float(payload.get("speed", 1.0)), 1)
        audio_format = payload.get("audio_format", "mp3")

        res = await self.init_session({
            "envInfo": {"robotType":3, "interactType":1},
            "relatedUrl": "http://localhost",
            "byKeyword": "",
            "msgsLimit": 10,
            "forbidAutoAddToHistoryList": False,
        })
        session_id = (await res.json() or {}).get("session_id")
        if not session_id:
            return web.Response(body=await res.text(), status=res.status, headers={
                aiohttp.hdrs.CONTENT_TYPE: res.headers.get(aiohttp.hdrs.CONTENT_TYPE),
            })

        await self.bind_media_to_session(session_id, media_info={
            "content": content,
        })

        resp = web.StreamResponse(status=res.status, headers={
            aiohttp.hdrs.CONTENT_TYPE: "audio/mp3",
        })
        await resp.prepare(request)

        wav_header_sent = False
        async for line in self.assistant_qa(
            session_id,
            model=payload.model,
            enhancement=False,
            question="生成播客",
            question_type=3,
            robot_type=3,
            command_info={"type": 28, "generate_podcast_info": {}},
        ):
            if not line.startswith("data:"):
                if line:
                    _LOGGER.debug("New line: %s", line)
                continue
            text = line[5:].strip()
            if text == "[DONE]":
                break
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                _LOGGER.warning("Not json: %s ... %s", text[0:100], text[-100:])
                continue
            podcast = data.get("Data", {}).get("podcast_generate") or {}
            outputs =  podcast.get("outputs") or {}
            if url := outputs.get("audio_url"):
                _LOGGER.info("Audio URL: %s", url)
            if not (audio := outputs.pop("audio", "")):
                _LOGGER.info("New %s", line)
                continue
            if not outputs.get("audio_start_time"):
                continue
            audio_bytes = b64decode(audio)
            if text := outputs.get("audio_text"):
                _LOGGER.info("Audio text: %s", text)
            async for chunk in ffmpeg_transcoder(audio_bytes, speed=speed, format=audio_format):
                if audio_format != "wav":
                    await resp.write(chunk)
                elif not wav_header_sent:
                    wav_header_sent = True
                    await resp.write(fix_wav_header(audio_bytes))
                else:
                    await resp.write(audio_bytes[44:])
        await resp.write_eof()
        return resp



class ImaCookie(dict):
    @property
    def uid(self):
        return self.get("IMA-UID")

    @property
    def refresh_token(self):
        return self.get("IMA-REFRESH-TOKEN")

    def from_str(self, cookie):
        if not cookie:
            raise ValueError("Cookie is empty")
        for c in cookie.split(";"):
            k, v = c.strip().split("=", 1)
            self[k] = v
        return self

    def to_str(self):
        return "; ".join(f"{k}={v}" for k, v in self.items())

    def get_bkn(self):
        if not (token := self.get("IMA-TOKEN")):
            return ""
        hash_val = 5381
        for char in token:
            hash_val += (hash_val << 5) + ord(char)
        return str(hash_val & 2147483647)
