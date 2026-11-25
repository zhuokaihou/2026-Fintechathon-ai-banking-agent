"""Authenticated speech input and reply playback; neither invokes bank actions."""
import asyncio
import json
import logging
import os
from uuid import uuid4
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

from ..middleware.auth import get_current_user

router = APIRouter(prefix='/api/v1/nova/voice', tags=['voice'])
MAX_BYTES = 4 * 1024 * 1024
AUDIO_TYPES = {'audio/webm', 'audio/ogg', 'audio/mp4', 'audio/wav', 'audio/x-wav', 'audio/mpeg'}
active_users: set[str] = set()
speech_users: set[str] = set()
TTS_URL = 'https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation'
TTS_AUDIO_HOST = 'dashscope-result-bj.oss-cn-beijing.aliyuncs.com'
MAX_SPEECH_BYTES = 8 * 1024 * 1024
# 流式朗读用实时版：只有它支持语速参数 speech_rate（0.5–2.0）。
TTS_REALTIME_URL = 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=qwen3-tts-flash-realtime'
TTS_VOICE = 'Cherry'
DEFAULT_SPEECH_RATE = 1.1
TTS_TIMEOUT_SECONDS = 60
logger = logging.getLogger(__name__)


def _speech_rate() -> float:
    """朗读语速，默认 1.1 倍；NOVA_TTS_SPEECH_RATE 可调，限制在接口允许的 0.5–2.0。"""
    try:
        value = float(os.getenv('NOVA_TTS_SPEECH_RATE', '') or DEFAULT_SPEECH_RATE)
    except ValueError:
        value = DEFAULT_SPEECH_RATE
    return min(2.0, max(0.5, value))


def _realtime_event(kind: str, **fields) -> str:
    return json.dumps({'event_id': 'event_' + uuid4().hex, 'type': kind, **fields}, ensure_ascii=False)


async def _realtime_speech(key: str, text: str):
    """用实时版语音合成（WebSocket）生成整段朗读，逐段产出 Base64 PCM（24kHz、16 位、单声道）。

    顺序：等 session.created → session.update（commit 模式、语速）→ 等 session.updated →
    追加文本、commit、session.finish → 转发 response.audio.delta，直到 session.finished。
    上游的错误详情只记日志，不转发给前端。"""
    async with asyncio.timeout(TTS_TIMEOUT_SECONDS):
        async with ws_connect(TTS_REALTIME_URL, additional_headers={'Authorization': f'Bearer {key}'},
                              open_timeout=5, close_timeout=2, max_size=MAX_SPEECH_BYTES) as ws:
            async def receive() -> dict:
                payload = json.loads(await ws.recv())
                if not isinstance(payload, dict):
                    raise ValueError('TTS event invalid')
                if payload.get('type') == 'error':
                    error = payload.get('error') if isinstance(payload.get('error'), dict) else {}
                    logger.warning('实时朗读上游错误：%s', error.get('code'))
                    raise ValueError('TTS realtime error')
                return payload

            async def expect(kind: str) -> None:
                while (await receive()).get('type') != kind:
                    pass

            await expect('session.created')
            await ws.send(_realtime_event('session.update', session={
                'mode': 'commit', 'voice': TTS_VOICE, 'language_type': 'Chinese',
                'response_format': 'pcm', 'sample_rate': 24000, 'speech_rate': _speech_rate()}))
            await expect('session.updated')
            await ws.send(_realtime_event('input_text_buffer.append', text=text))
            await ws.send(_realtime_event('input_text_buffer.commit'))
            await ws.send(_realtime_event('session.finish'))
            completed = False
            while True:
                payload = await receive()
                kind = payload.get('type')
                if kind == 'response.audio.delta':
                    chunk = payload.get('delta') or ''
                    if not isinstance(chunk, str):
                        raise ValueError('TTS audio invalid')
                    if chunk:
                        yield chunk
                elif kind == 'response.done':
                    status = (payload.get('response') or {}).get('status')
                    if status != 'completed':
                        raise ValueError('TTS response ' + str(status))
                    completed = True
                elif kind == 'session.finished':
                    if not completed:
                        raise ValueError('TTS finished without audio')
                    return


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=600)


@router.post('/speech/stream')
async def stream_speech(body: SpeechRequest, user: dict = Depends(get_current_user)):
    """Relay only generated PCM chunks from the realtime TTS session; credentials stay server-side."""
    key = os.getenv('DASHSCOPE_API_KEY', '').strip()
    if not key:
        raise HTTPException(503, detail={'code': 'TTS_UNAVAILABLE', 'message': '朗读服务未配置，请联系管理员。'})
    if not body.text.strip():
        raise HTTPException(422, detail={'code': 'TTS_TEXT_EMPTY', 'message': '没有可朗读的文字。'})
    owner = user['user_id']
    if owner in speech_users or len(speech_users) >= 2:
        raise HTTPException(429, detail={'code': 'TTS_BUSY', 'message': '朗读服务繁忙，请稍后重试。'})
    speech_users.add(owner)

    async def events():
        def event(kind: str, **fields):
            return 'data: ' + json.dumps({'type': kind, **fields}, separators=(',', ':')) + '\n\n'

        sent_bytes = 0
        try:
            async for chunk in _realtime_speech(key, body.text.strip()):
                sent_bytes += len(chunk)
                if sent_bytes > MAX_SPEECH_BYTES * 2:
                    raise ValueError('TTS audio too large')
                yield event('audio', data=chunk)
            yield event('done')
        except TimeoutError:
            yield event('error', message='朗读生成超时，请稍后重试。')
        except (OSError, ValueError, TypeError, KeyError, WebSocketException):
            yield event('error', message='朗读服务暂不可用，请稍后重试。')
        finally:
            speech_users.discard(owner)

    return StreamingResponse(events(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@router.post('/speech')
async def synthesize_speech(body: SpeechRequest, user: dict = Depends(get_current_user)):
    """Turn one bounded reply segment into audio without exposing the cloud key or URL."""
    key = os.getenv('DASHSCOPE_API_KEY', '').strip()
    if not key:
        raise HTTPException(503, detail={'code': 'TTS_UNAVAILABLE', 'message': '朗读服务未配置，请联系管理员。'})
    if not body.text.strip():
        raise HTTPException(422, detail={'code': 'TTS_TEXT_EMPTY', 'message': '没有可朗读的文字。'})
    owner = user['user_id']
    if owner in speech_users or len(speech_users) >= 2:
        raise HTTPException(429, detail={'code': 'TTS_BUSY', 'message': '朗读服务繁忙，请稍后重试。'})
    speech_users.add(owner)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=5), trust_env=False,
                                     follow_redirects=False) as client:
            result = await client.post(TTS_URL, headers={'Authorization': f'Bearer {key}'}, json={
                'model': 'qwen3-tts-flash',
                'input': {'text': body.text.strip(), 'voice': 'Cherry', 'language_type': 'Chinese'},
            })
            result.raise_for_status()
            payload = result.json()
            if not isinstance(payload, dict) or payload.get('status_code', 200) != 200 or payload.get('code'):
                raise ValueError('TTS upstream error')
            output = payload.get('output')
            audio = output.get('audio') if isinstance(output, dict) else None
            if not isinstance(audio, dict):
                raise ValueError('TTS audio missing')
            url = audio.get('url')
            if not isinstance(url, str):
                raise ValueError('TTS audio URL missing')
            parts = urlsplit(url)
            if (parts.scheme not in {'http', 'https'} or parts.hostname != TTS_AUDIO_HOST
                    or parts.username or parts.password or parts.port or parts.fragment):
                raise ValueError('TTS audio URL rejected')
            async with client.stream('GET', url) as download:
                download.raise_for_status()
                data_buffer = bytearray()
                async for chunk in download.aiter_bytes():
                    data_buffer.extend(chunk)
                    if len(data_buffer) > MAX_SPEECH_BYTES:
                        raise ValueError('TTS audio too large')
                data = bytes(data_buffer)
            if not data or len(data) > MAX_SPEECH_BYTES:
                raise ValueError('TTS audio invalid')
        return Response(content=data, media_type='audio/wav', headers={'Cache-Control': 'no-store'})
    except httpx.TimeoutException:
        raise HTTPException(504, detail={'code': 'TTS_TIMEOUT', 'message': '朗读生成超时，请稍后重试。'}) from None
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        raise HTTPException(503, detail={'code': 'TTS_UNAVAILABLE', 'message': '朗读服务暂不可用，请稍后重试。'}) from None
    finally:
        speech_users.discard(owner)


def service_url():
    value = os.getenv('SENSEVOICE_URL', '').rstrip('/')
    if not value:
        raise HTTPException(503, detail={'code': 'ASR_UNAVAILABLE', 'message': '语音服务未配置，仍可输入文字。'})
    parts = urlsplit(value)
    if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password:
        raise HTTPException(503, detail={'code': 'ASR_UNAVAILABLE', 'message': '语音服务地址配置无效。'})
    return value


@router.get('/status')
async def status(response: Response, user: dict = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        url = service_url()
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            result = await client.get(url + '/health')
            result.raise_for_status()
            data = result.json()
        ready = data.get('ready') is True
        message = '语音输入已就绪' if ready else (
            '语音模型正在下载或加载，稍后点击重试；仍可输入文字。' if data.get('loading')
            else '语音模型加载失败，请检查语音服务日志；仍可输入文字。')
        return {'ready': ready, 'message': message, 'max_seconds': 45, 'max_bytes': MAX_BYTES}
    except HTTPException as error:
        return {'ready': False, 'message': error.detail['message'], 'max_seconds': 45, 'max_bytes': MAX_BYTES}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return {'ready': False, 'message': '语音服务暂不可用，请重试；仍可输入文字。',
                'max_seconds': 45, 'max_bytes': MAX_BYTES}


@router.post('/transcriptions')
async def transcribe(request: Request, response: Response, partial: bool = False,
                     user: dict = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'no-store'
    url = service_url()
    media_type = request.headers.get('content-type', '').split(';', 1)[0].lower()
    if media_type not in AUDIO_TYPES:
        raise HTTPException(415, detail={'code': 'ASR_AUDIO_TYPE', 'message': '录音格式不支持，请重新录音。'})
    owner = user['user_id']
    # Event-loop-local admission check before the first await; bounded across users.
    if owner in active_users or len(active_users) >= 2:
        raise HTTPException(429, detail={'code': 'ASR_BUSY', 'message': '语音识别忙，请稍后重试。'})
    active_users.add(owner)
    try:
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise HTTPException(413, detail={'code': 'ASR_TOO_LARGE', 'message': '录音超过4MB，请缩短录音。'})
        if not data:
            raise HTTPException(422, detail={'code': 'ASR_EMPTY', 'message': '录音为空，请重新录音。'})
        try:
            timeout = 6 if partial else 80
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=3), trust_env=False) as client:
                result = await client.post(url + '/transcribe', content=bytes(data),
                                           headers={'Content-Type': media_type})
                if result.status_code in {413, 422, 429}:
                    messages = {413: '录音超过限制，请缩短录音。',
                                422: '没有识别到有效语音，请检查麦克风并录制45秒以内的语音。',
                                429: '语音识别忙，请稍后重试。'}
                    raise HTTPException(result.status_code, detail={'code': 'ASR_REJECTED', 'message': messages[result.status_code]})
                result.raise_for_status()
                payload = result.json()
                text = payload.get('text')
                if not isinstance(text, str) or not text.strip() or len(text) > 2000:
                    raise HTTPException(422, detail={'code': 'ASR_TEXT_INVALID', 'message': '识别结果为空或过长，请缩短录音后重试。'})
                return {'text': text.strip(), 'model': 'SenseVoiceSmall'}
        except httpx.TimeoutException:
            raise HTTPException(504, detail={'code': 'ASR_TIMEOUT', 'message': '语音识别超时，请缩短录音后重试；未发送对话。'}) from None
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise HTTPException(503, detail={'code': 'ASR_UNAVAILABLE', 'message': '语音识别服务暂不可用，请稍后重试；未发送对话。'}) from None
    finally:
        active_users.discard(owner)
