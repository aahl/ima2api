import os
import asyncio
import logging
import struct

_LOGGER = logging.getLogger(__package__)
_LOGGER.setLevel(logging.INFO)


class Dict(dict):
    def __getattr__(self, item):
        return self.get(item)

    def __setattr__(self, key, value):
        self[key] = Dict(value) if isinstance(value, dict) else value

class ChatCompletions(Dict):
    @property
    def messages(self):
        return [
            ChatMessage(**v)
            for v in self.setdefault("messages", [])
        ]

class ChatMessage(Dict):
    def __init__(self, content, role="user", **kwargs):
        if isinstance(content, str):
            content = content.lstrip()
        super().__init__(role=role, content=content, **kwargs)


async def check_auth(request):
    if apikey := os.getenv("API_KEY"):
        auth_header = request.headers.get("Authorization", "")
        if auth_header not in [apikey, f"Bearer {apikey}"]:
            return False
    return True

def fix_wav_header(wav_bytes):
    if len(wav_bytes) < 44:
        return wav_bytes
    header = bytearray(wav_bytes[:44])
    max_size = 0xFFFFFFFF
    header[4:8]   = struct.pack('<I', max_size - 8)  # ChunkSize
    header[40:44] = struct.pack('<I', max_size - 44) # Subchunk2Size
    return bytes(header) + wav_bytes[44:]

async def ffmpeg_transcoder(
    stream: bytes,
    format: str = "mp3",
    speed: float = 1.0,
):
    speed = max(0.5, min(speed, 4.0))
    out_cmd = ['-c:a', 'copy']
    if format == "mp3":
        out_cmd = [
            '-c:a', 'libmp3lame',
            '-b:a', '128k',
            '-f', 'mp3',
        ]
    elif speed == 1.0:
        yield stream
    cmd = [
        'ffmpeg',
        '-i', 'pipe:0',
        '-filter:a', f'atempo={speed}',
        *out_cmd,
        '-bufsize', '64k',
        'pipe:1',
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL
    )

    async def feed_stdin():
        try:
            if stream:
                proc.stdin.write(stream)
                await proc.stdin.drain()
            proc.stdin.close()
        except Exception as e:
            _LOGGER.warning("Error writing to stdin: %s", e)
            try:
                proc.stdin.close()
            except:
                pass

    feeder_task = asyncio.create_task(feed_stdin())

    try:
        while True:
            data = await proc.stdout.read(4096)
            if not data:
                break
            yield data

    finally:
        if not feeder_task.done():
            feeder_task.cancel()
        if proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass
