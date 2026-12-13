"""Local-first and server-authenticated HTTP console; school credentials stay local."""

import argparse
import errno
import hmac
import mimetypes
import multiprocessing
import socket
import sqlite3
import sys
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from getpass import getpass
from io import TextIOWrapper
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import __version__
from .accounts import AccountInput, Accounts, public_account
from .admin import Administrators, COOKIE_NAME, LocalSessionAuth, SESSION_SECONDS, hash_password
from .app import DEFAULT_CATEGORIES
from .config import (CONFIG_FILENAME, AppConfig, ConfigError, ConfigStore, SettingsInput,
                     is_loopback_host, is_outside_home, resolve_data_dir, resolve_program_dir)
from .manager import Manager
from .state import tighten_data_dir_permissions

ASSETS = Path(__file__).parent / 'web_assets'
# Windows registry often maps .js to application/javascript; enforce standard MIME types for static assets.
mimetypes.add_type('text/javascript', '.js')
mimetypes.add_type('text/css', '.css')
CAMPUSES = ['九龙湖校区', '四牌楼校区', '丁家桥校区', '无锡校区', '苏州校区']
MAX_BODY_BYTES = 65536

# Normal responses, including middleware early exits, carry the same browser hardening. Plain HTTP
# has no TLS to rely on for these, so they are always set; HSTS is deliberately absent. A 500 from
# Starlette's outer ServerErrorMiddleware bypasses this middleware and is the documented exception.
SECURITY_HEADERS = {
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'same-origin',
    'X-Frame-Options': 'DENY',
    'Cross-Origin-Opener-Policy': 'same-origin-allow-popups',
    'Cross-Origin-Resource-Policy': 'same-origin',
    'Permissions-Policy': 'camera=(), geolocation=(), microphone=()',
    'Content-Security-Policy': (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'self'; require-trusted-types-for 'script'"),
}

SAFE_ERRORS = {
    'invalid_port', 'invalid_data_directory', 'unknown_configuration_key', 'manager_already_running',
    'account_not_found', 'account_exists', 'account_already_running', 'account_stopping',
    'account_identity_immutable', 'account_deleting', 'reservation_protected',
    'mail_configuration_invalid', 'mail_disabled', 'challenge_expired', 'invalid_answer',
    'password_required', 'stop_timeout', 'service_stopping', 'state_in_use',
    'configuration_conflict', 'admin_configuration_invalid', 'invalid_admin_password',
    'login_rejected', 'login_rate_limited', 'local_mode_requires_loopback', 'invalid_vpn_ip',
    'local_token_required', 'configuration_or_state_invalid', 'unsafe_state_directory',
    'unsupported_config_version',
}

MAIL_FAILURE_REASONS = {
    'dns_failed', 'tls_failed', 'timeout', 'authentication_failed', 'sender_refused',
    'recipient_refused', 'message_rejected', 'connection_failed', 'smtp_failed',
    'network_failed', 'unknown',
}


class AnswerInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    challenge: str = Field(min_length=32, max_length=32)
    answer: str = Field(max_length=16)


class LoginInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=1024)


def rejected(detail: str, status_code: int) -> JSONResponse:
    return JSONResponse({'detail': detail}, status_code=status_code, headers=SECURITY_HEADERS)


def _host_allowed_local(raw_host: str) -> bool:
    if not raw_host or any(c in raw_host for c in ('/', '\\', '@', ' ', '\t', '\r', '\n')):
        return False
    try:
        parsed = urlsplit('//' + raw_host)
    except ValueError:
        return False
    hostname = (parsed.hostname or '').lower()
    return hostname in ('127.0.0.1', 'localhost', '::1')


class _BodyLimitMiddleware:
    """Cap the bytes actually received, not only the declared Content-Length.

    A chunked request can declare a small Content-Length and still stream a large body (h11
    prefers Transfer-Encoding), so checking the header alone would let unauthenticated callers
    make the server buffer an arbitrary body. The received messages are replayed downstream so
    the normal JSON parsing still sees the complete, already-limited body.
    """

    def __init__(self, app: Any, limit: int):
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (scope['type'] != 'http' or scope['method'] in ('GET', 'HEAD')
                or not scope['path'].startswith('/api/')):
            await self.app(scope, receive, send)
            return
        messages: list[dict[str, Any]] = []
        total = 0
        while True:
            message = await receive()
            messages.append(message)
            if message['type'] != 'http.request':
                break
            total += len(message.get('body', b''))
            if total > self.limit:
                await rejected('request_too_large', 413)(scope, receive, send)
                return
            if not message.get('more_body', False):
                break
        state = {'index': 0}

        async def replay() -> dict[str, Any]:
            if state['index'] < len(messages):
                message = messages[state['index']]
                state['index'] += 1
                return message
            return await receive()

        await self.app(scope, replay, send)


def create_app(accounts: Accounts, config_store: ConfigStore, *,
               config: AppConfig | None = None,
               manager: Manager | None = None,
               administrators: Administrators | None = None,
               local_auth: LocalSessionAuth | None = None,
               active_port: int | None = None) -> FastAPI:
    initial_config = config if config is not None else config_store.load_or_create()[0]
    if initial_config.mode == 'local':
        if not is_loopback_host(initial_config.host):
            raise ValueError('local_mode_requires_loopback')
        local_auth = local_auth or LocalSessionAuth()
    else:
        administrators = administrators or Administrators(initial_config.admins)
    supervisor = manager or Manager(accounts, initial_config.shared_environ())

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if administrators is not None:
            administrators.clear()
        if local_auth is not None:
            local_auth.clear()
        try:
            await run_in_threadpool(supervisor.open)
        except BaseException as exc:
            # uvicorn exits the process (SystemExit) on a lifespan startup failure; keep the reason
            # so main() can report a stable event instead of losing it in the server log.
            application.state.startup_error = str(exc) if isinstance(exc, ValueError) else ''
            raise
        try:
            yield
        finally:
            if administrators is not None:
                administrators.clear()
            if local_auth is not None:
                local_auth.clear()
            await run_in_threadpool(supervisor.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.manager = supervisor
    app.state.startup_error = ''
    app.state.administrators = administrators
    app.state.local_auth = local_auth
    app.state.config_store = config_store

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        # FastAPI's default error includes the rejected input, including passwords/SMS codes.
        return JSONResponse({'detail': 'invalid_request'}, status_code=422)

    @app.exception_handler(ValueError)
    async def business_error(request: Request, exc: ValueError):
        reason = str(exc)
        safe = SAFE_ERRORS | {'mail_' + item for item in MAIL_FAILURE_REASONS}
        status = {
            'account_not_found': 404,
            'login_rejected': 401,
            'login_rate_limited': 429,
            'local_token_required': 401,
        }.get(reason, 409)
        headers = {'Retry-After': '60'} if reason == 'login_rate_limited' else None
        return JSONResponse({'detail': reason if reason in safe else 'configuration_or_state_invalid'},
                            status_code=status, headers=headers)

    @app.middleware('http')
    async def protect(request: Request, call_next):
        if initial_config.mode == 'local':
            if not _host_allowed_local(request.headers.get('host', '')):
                return rejected('host_rejected', 403)
            if (request.method == 'GET' and request.url.path == '/'
                    and 'token' in request.query_params):
                assert local_auth is not None
                exchanged = local_auth.exchange(request.query_params['token'])
                if exchanged is None:
                    return rejected('local_token_required', 403)
                cookie_token, _ = exchanged
                redirect = RedirectResponse('/', status_code=303)
                redirect.headers.update(SECURITY_HEADERS)
                redirect.headers['Referrer-Policy'] = 'no-referrer'
                redirect.set_cookie(COOKIE_NAME, cookie_token, max_age=SESSION_SECONDS,
                                    httponly=True, samesite='strict', path='/')
                return redirect

        api = request.url.path.startswith('/api/')
        mutating = request.method not in ('GET', 'HEAD')
        if mutating and api:
            origin = request.headers.get('origin')
            if origin and origin != str(request.base_url).rstrip('/'):
                return rejected('origin_rejected', 403)
            media_type = request.headers.get('content-type', '').split(';')[0].strip().lower()
            if media_type != 'application/json':
                return rejected('json_required', 415)
            length = request.headers.get('content-length')
            if length is None:
                return rejected('content_length_required', 411)
            if not length.isdigit() or int(length) > MAX_BODY_BYTES:
                return rejected('request_too_large', 413)
        if api and (initial_config.mode == 'local' or request.url.path != '/api/login'):
            cookie = request.cookies.get(COOKIE_NAME, '')
            if initial_config.mode == 'local':
                assert local_auth is not None
                session = local_auth.session(cookie)
                if session is None:
                    return rejected('local_token_required', 401)
            else:
                assert administrators is not None
                session = administrators.session(cookie)
                if session is None:
                    return rejected('authentication_required', 401)
            if mutating and not hmac.compare_digest(
                    request.headers.get('x-csrf-token', '').encode(), session['csrf'].encode()):
                return rejected('csrf_rejected', 403)
            request.state.admin = session
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.post('/api/login')
    def login(request: Request, data: LoginInput):
        if initial_config.mode == 'local' or administrators is None:
            return rejected('not_found', 404)
        token, session = administrators.login(data.username, data.password,
                                              request.client.host if request.client else 'unknown')
        administrators.logout(request.cookies.get(COOKIE_NAME, ''))
        response = JSONResponse({'username': session['username'], 'csrf': session['csrf'],
                                 'mode': initial_config.mode})
        response.set_cookie(COOKIE_NAME, token, max_age=SESSION_SECONDS, httponly=True,
                            samesite='strict', path='/')
        return response

    @app.get('/api/session')
    def session(request: Request):
        return {
            'username': request.state.admin['username'],
            'csrf': request.state.admin['csrf'],
            'mode': initial_config.mode,
        }

    @app.post('/api/logout')
    def logout(request: Request):
        if initial_config.mode == 'local' or administrators is None:
            return rejected('not_found', 404)
        administrators.logout(request.cookies.get(COOKIE_NAME, ''))
        response = JSONResponse({'ok': True})
        response.delete_cookie(COOKIE_NAME, path='/')
        return response

    @app.get('/api/meta')
    def meta():
        return {'categories': list(DEFAULT_CATEGORIES), 'campuses': list(CAMPUSES)}

    @app.get('/api/settings')
    def get_settings():
        current_cfg, revision = config_store.load()
        return config_store.public_view(current_cfg, revision, active_port=active_port)

    @app.put('/api/settings')
    async def update_settings(data: SettingsInput):
        updated_cfg, revision, shared_changed, port_changed = config_store.update_from_web(data)
        restarted = (await run_in_threadpool(supervisor.update_shared, updated_cfg.shared_environ())
                     if shared_changed else [])
        view = config_store.public_view(updated_cfg, revision, active_port=active_port)
        view['restart_required'] = port_changed
        view['restarted_accounts'] = restarted
        return view

    @app.get('/api/accounts')
    def account_list():
        return [supervisor.snapshot(account) for account in accounts.list()]

    @app.post('/api/accounts', status_code=201)
    def create_account(data: AccountInput):
        return public_account(accounts.create(data))

    @app.put('/api/accounts/{identifier}')
    def edit_account(identifier: str, data: AccountInput):
        return public_account(supervisor.update(identifier, data))

    @app.delete('/api/accounts/{identifier}')
    def delete_account(identifier: str):
        supervisor.delete(identifier)
        return {'ok': True}

    @app.post('/api/accounts/{identifier}/start')
    def start_account(identifier: str):
        supervisor.start(identifier)
        return {'ok': True}

    @app.post('/api/accounts/{identifier}/stop')
    def stop_account(identifier: str):
        supervisor.stop(identifier)
        return {'ok': True}

    @app.post('/api/accounts/{identifier}/send-sms')
    def send_sms(identifier: str):
        account = accounts.get(identifier)
        challenge = supervisor.snapshot(account).get('challenge')
        if not isinstance(challenge, dict) or not isinstance(challenge.get('id'), str):
            raise ValueError('challenge_expired')
        supervisor.answer(identifier, challenge['id'], 'send')
        return {'ok': True}

    @app.post('/api/accounts/{identifier}/answer')
    def answer_challenge(identifier: str, data: AnswerInput):
        supervisor.answer(identifier, data.challenge, data.answer)
        return {'ok': True}

    @app.post('/api/accounts/{identifier}/test-mail')
    def test_mail(identifier: str):
        supervisor.test_mail(identifier)
        return {'ok': True, 'status': 'smtp_accepted'}

    @app.get('/')
    def index():
        return FileResponse(ASSETS / 'index.html', media_type='text/html')

    app.mount('/assets', StaticFiles(directory=ASSETS), name='assets')
    app.add_middleware(_BodyLimitMiddleware, limit=MAX_BODY_BYTES)
    return app


def _bind_socket(host: str, port: int, *, auto_fallback: bool) -> tuple[socket.socket, int]:
    info = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    family, socktype, proto, _, _ = info[0]
    candidates = [port]
    if auto_fallback:
        candidates.extend(range(port + 1, min(65535, port + 20) + 1))
        candidates.append(0)
    last_error: OSError | None = None
    for candidate in candidates:
        sock = socket.socket(family, socktype, proto)
        try:
            if family == socket.AF_INET6:
                try:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                except OSError:
                    pass
            if sys.platform != 'win32':
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, candidate))
            actual = int(sock.getsockname()[1])
            return sock, actual
        except OSError as exc:
            sock.close()
            last_error = exc
            if auto_fallback and exc.errno in (errno.EADDRINUSE, 10048, 98):
                continue
            raise
    assert last_error is not None
    raise last_error


def _configure_redirected_stdout() -> None:
    # Frozen Windows builds can keep the ANSI encoding when stdout is a file or pipe,
    # even when PYTHONUTF8 is set. Startup messages and paths may contain Chinese.
    if sys.platform == 'win32' and isinstance(sys.stdout, TextIOWrapper) and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(prog='seu-reserve', description='SEU lecture reservation console')
    parser.add_argument('-v', '--version', action='version', version=f'%(prog)s {__version__}')
    parser.add_argument('--paths', action='store_true',
                        help='show program directory, data directory, config and log paths and exit')
    parser.add_argument('--data-dir', metavar='PATH', default=None,
                        help='override the data directory for this run (default: ~/.seu-reserve)')
    parser.add_argument('--open', action='store_true', help='open the launch link in the default browser (local mode)')
    parser.add_argument('--hash-password', action='store_true', help='generate an administrator password hash locally')
    args = parser.parse_args(argv)
    try:
        _configure_redirected_stdout()
        if args.hash_password:
            password = getpass('管理员密码：')
            if password != getpass('再次输入密码：'):
                raise ValueError('invalid_admin_password')
            print(hash_password(password))
            return 0
        if args.paths:
            program_dir = resolve_program_dir()
            data_dir = resolve_data_dir(args.data_dir, validate_writable=False)
            print(f'程序目录：{program_dir}', flush=True)
            print(f'数据目录：{data_dir}', flush=True)
            print(f'配置文件：{data_dir / CONFIG_FILENAME}', flush=True)
            print(f'进程日志：{data_dir / "accounts" / "<id>" / "runner.log"}', flush=True)
            print(f'诊断日志：{data_dir / "accounts" / "<id>" / "diagnostics.jsonl"}', flush=True)
            return 0
        data_dir = resolve_data_dir(args.data_dir)
        store = ConfigStore(data_dir)
        config, _ = store.load_or_create()
        administrators = Administrators(config.admins) if config.mode == 'server' else None
        local_auth = LocalSessionAuth() if config.mode == 'local' else None
        accounts = Accounts(data_dir)
        tighten_data_dir_permissions(data_dir)
        sock, actual_port = _bind_socket(config.host, config.port, auto_fallback=(config.mode == 'local'))
        stop_opener = threading.Event()
        try:
            app = create_app(accounts, store, config=config, administrators=administrators,
                             local_auth=local_auth, active_port=actual_port)
            print(f'数据目录：{data_dir}', flush=True)
            print(f'配置文件：{store.path}', flush=True)
            if sys.platform == 'win32' and is_outside_home(data_dir):
                print('提示：当前数据目录位于用户主目录之外，请自行确认目录访问权限，避免其他系统账号读取学校密码与 Cookie。',
                      flush=True)
            launch_url = ''
            if config.mode == 'local':
                assert local_auth is not None
                url_host = ('localhost' if config.host.lower() == 'localhost'
                            else ('[::1]' if ':' in config.host else '127.0.0.1'))
                launch_url = f'http://{url_host}:{actual_port}/?token={local_auth.launch_token}'
                if actual_port != config.port:
                    print(f'默认端口 {config.port} 已被占用，已自动改用端口 {actual_port}', flush=True)
                print(f'本机模式已启动，点击或打开链接进入控制台：\n  {launch_url}', flush=True)
            elif config.host in ('0.0.0.0', '::'):
                print(f'服务器模式监听 {config.host}:{actual_port}；本机浏览器请打开 http://127.0.0.1:{actual_port}'
                      '（0.0.0.0 只是监听所有网卡的绑定地址，不能直接作为网址访问）', flush=True)
            else:
                print(f'服务器模式监听 {config.host}:{actual_port}；浏览器请打开 http://{config.host}:{actual_port}',
                      flush=True)
            import uvicorn
            server = uvicorn.Server(uvicorn.Config(
                app, host=config.host, port=actual_port, proxy_headers=False,
                access_log=False, server_header=False, timeout_graceful_shutdown=15))
            if args.open and config.mode == 'local' and launch_url:
                connect_host = '::1' if ':' in config.host else '127.0.0.1'

                def open_when_ready() -> None:
                    deadline = time.monotonic() + 10.0
                    while not stop_opener.is_set() and time.monotonic() < deadline:
                        if server.started:
                            try:
                                with socket.create_connection((connect_host, actual_port), timeout=0.5):
                                    pass
                            except OSError:
                                pass
                            webbrowser.open(launch_url)
                            return
                        stop_opener.wait(0.05)

                threading.Thread(target=open_when_ready, name='browser-opener', daemon=True).start()
            try:
                server.run(sockets=[sock])
            except SystemExit:
                raise ValueError(str(getattr(app.state, 'startup_error', '') or 'startup_failed')) from None
        finally:
            stop_opener.set()
            sock.close()
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and str(exc) in SAFE_ERRORS else 'configuration_or_state_invalid'
        print('event=web_configuration_or_state_invalid reason=' + reason, flush=True)
        if isinstance(exc, ConfigError) and exc.detail:
            print(exc.detail, flush=True)
        elif reason == 'manager_already_running':
            print('该数据目录已有正在运行的 seu-reserve 管理服务，请直接使用已运行的实例'
                  '（如需多开，请用 --data-dir 指定独立的数据目录）。', flush=True)
        elif reason == 'invalid_data_directory':
            print('数据目录不可用：请确认目标路径是可写的普通目录（或其父目录可写），且不是符号链接或 Windows 重解析点。',
                  flush=True)
        return 1
    except (KeyboardInterrupt, EOFError):
        return 130


if __name__ == '__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
