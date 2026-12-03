"""Standardized data directory resolution and single-source JSON configuration."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import sys
import threading
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .admin import validate_admin_mapping
from .mail import Mailer
from .state import open_nofollow, replace_with_retry

CONFIG_VERSION: Literal[1] = 1
CONFIG_FILENAME = 'config.json'
APP_DIR_NAME = 'seu-reserve'
DEFAULT_VPN_IP = '121.249.14.2'
DEFAULT_PORT = 8080
DEFAULT_SMTP_PORT = 465

TOP_LEVEL_KEYS = frozenset({'version', 'mode', 'host', 'port', 'vpn_ip', 'smtp', 'admins'})
SMTP_KEYS = frozenset({'host', 'port', 'username', 'password', 'mail_from'})


@dataclass(frozen=True)
class DataLocation:
    root: Path
    source: Literal['portable', 'home']


def is_loopback_host(host: str) -> bool:
    cleaned = host.strip().strip('[]').lower()
    if cleaned == 'localhost':
        return True
    try:
        return ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _dir_writable(path: Path) -> bool:
    probe = path / f'.{APP_DIR_NAME}-write-probe-{os.getpid()}-{secrets.token_hex(4)}'
    try:
        fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        probe.unlink()
        return True
    except OSError:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def is_unsafe_link(info: os.stat_result) -> bool:
    """Identify symlinks and Windows reparse points from an lstat result."""
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _require_writable_dir(path: Path, info: os.stat_result) -> None:
    if is_unsafe_link(info) or not stat.S_ISDIR(info.st_mode) or not _dir_writable(path):
        raise ValueError('invalid_data_directory')


def resolve_data_dir(*, executable: Path | None = None, frozen: bool | None = None,
                     home: Path | None = None,
                     project_root: Path | None = None) -> DataLocation:
    """Use portable data when its entry exists, or use the user's data directory."""
    is_frozen = bool(getattr(sys, 'frozen', False)) if frozen is None else frozen
    try:
        if is_frozen:
            base = (Path(executable) if executable is not None else Path(sys.executable)).resolve().parent
            use_portable = True
        else:
            base = (project_root.resolve() if project_root is not None
                    else Path(__file__).resolve().parent.parent)
            installed = any(part.casefold() in {'site-packages', 'dist-packages'} for part in base.parts)
            use_portable = not installed and (project_root is not None or (base / 'pyproject.toml').is_file())

        if use_portable:
            portable = base / 'data'
            try:
                info = portable.lstat()
            except FileNotFoundError:
                pass
            else:
                _require_writable_dir(portable, info)
                return DataLocation(portable.resolve(), 'portable')

        home_dir = home if home is not None else Path.home()
        home_candidate = home_dir / f'.{APP_DIR_NAME}'
        try:
            info = home_candidate.lstat()
        except FileNotFoundError:
            _require_writable_dir(home_dir, home_dir.lstat())
        else:
            _require_writable_dir(home_candidate, info)
        return DataLocation(home_candidate.resolve(), 'home')
    except (OSError, RuntimeError):
        raise ValueError('invalid_data_directory') from None


def _clean_single_line(value: str) -> str:
    if '\r' in value or '\n' in value:
        raise ValueError('configuration_or_state_invalid')
    return value.strip()


class SmtpConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    host: str = Field(default='', max_length=255)
    port: int = Field(default=DEFAULT_SMTP_PORT, ge=1, le=65535)
    username: str = Field(default='', max_length=254)
    password: str = Field(default='', max_length=1024)
    mail_from: str = Field(default='', max_length=254)

    @field_validator('host', 'username', 'mail_from')
    @classmethod
    def strip_clean(cls, value: str) -> str:
        return _clean_single_line(value)

    @field_validator('password')
    @classmethod
    def check_password(cls, value: str) -> str:
        if '\r' in value or '\n' in value:
            raise ValueError('configuration_or_state_invalid')
        return value


class SettingsInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    port: int = Field(ge=1, le=65535)
    vpn_ip: str = Field(default='', max_length=64)
    smtp: SmtpConfig
    revision: str = Field(min_length=1, max_length=128)

    @field_validator('vpn_ip')
    @classmethod
    def valid_vpn_ip(cls, value: str) -> str:
        cleaned = _clean_single_line(value)
        if cleaned:
            try:
                ip_address(cleaned)
            except ValueError:
                raise ValueError('invalid_vpn_ip') from None
        return cleaned


class AppConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Literal[1] = CONFIG_VERSION
    mode: Literal['local', 'server'] = 'local'
    host: str = Field(default='127.0.0.1', max_length=255)
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535)
    vpn_ip: str = Field(default=DEFAULT_VPN_IP, max_length=64)
    smtp: SmtpConfig = Field(default_factory=SmtpConfig)
    admins: dict[str, str] = Field(default_factory=dict)

    @field_validator('vpn_ip')
    @classmethod
    def valid_vpn_ip(cls, value: str) -> str:
        cleaned = _clean_single_line(value)
        if cleaned:
            try:
                ip_address(cleaned)
            except ValueError:
                raise ValueError('invalid_vpn_ip') from None
        return cleaned

    @field_validator('host')
    @classmethod
    def clean_host(cls, value: str) -> str:
        return _clean_single_line(value)

    @model_validator(mode='after')
    def enforce_mode_invariants(self) -> 'AppConfig':
        if not self.host:
            self.host = '127.0.0.1' if self.mode == 'local' else '0.0.0.0'
        if self.mode == 'local':
            if not is_loopback_host(self.host):
                raise ValueError('local_mode_requires_loopback')
        else:
            validate_admin_mapping(self.admins)
        return self

    def shared_environ(self) -> dict[str, str]:
        result: dict[str, str] = {}
        if self.smtp.host:
            result['SMTP_HOST'] = self.smtp.host
        if self.smtp.username:
            result['SMTP_USERNAME'] = self.smtp.username
        if self.smtp.password:
            result['SMTP_PASSWORD'] = self.smtp.password
        if self.smtp.mail_from:
            result['MAIL_FROM'] = self.smtp.mail_from
        if self.smtp.port != DEFAULT_SMTP_PORT or any(
            (self.smtp.host, self.smtp.username, self.smtp.password, self.smtp.mail_from)
        ):
            result['SMTP_PORT'] = str(self.smtp.port)
        if self.vpn_ip:
            result['SEU_VPN_IP'] = self.vpn_ip
        return result


def _parse_config_bytes(raw: bytes) -> AppConfig:
    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError('configuration_or_state_invalid')
            result[key] = value
        return result

    try:
        parsed = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError('configuration_or_state_invalid') from None
    if not isinstance(parsed, dict):
        raise ValueError('configuration_or_state_invalid')
    if set(parsed) - TOP_LEVEL_KEYS:
        raise ValueError('unknown_configuration_key')
    smtp_raw = parsed.get('smtp')
    if isinstance(smtp_raw, dict) and (set(smtp_raw) - SMTP_KEYS):
        raise ValueError('unknown_configuration_key')
    try:
        return AppConfig.model_validate(parsed)
    except ValidationError as exc:
        for err in exc.errors():
            loc = err.get('loc', ())
            if 'port' in loc:
                raise ValueError('invalid_port') from None
            if 'vpn_ip' in loc:
                raise ValueError('invalid_vpn_ip') from None
            if 'admins' in loc:
                raise ValueError('admin_configuration_invalid') from None
            msg = str(err.get('msg', ''))
            for reason in ('local_mode_requires_loopback', 'admin_configuration_invalid',
                           'invalid_vpn_ip', 'invalid_port'):
                if reason in msg:
                    raise ValueError(reason) from None
        raise ValueError('configuration_or_state_invalid') from None


class ConfigStore:
    """Thread-safe atomic manager for ``config.json`` in a resolved data directory."""

    def __init__(self, location: DataLocation):
        self.location = location
        self.path = location.root / CONFIG_FILENAME
        self._lock = threading.Lock()

    def _read_locked(self) -> tuple[AppConfig, str]:
        if self.path.is_symlink() or self.path.is_junction():
            raise ValueError('unsafe_state_directory')
        try:
            fd = open_nofollow(self.path, os.O_RDONLY)
        except FileNotFoundError:
            raise
        except OSError:
            raise ValueError('configuration_or_state_invalid') from None
        with os.fdopen(fd, 'rb') as source:
            raw = source.read()
        config = _parse_config_bytes(raw)
        return config, hashlib.sha256(raw).hexdigest()

    def _write_locked(self, config: AppConfig) -> str:
        self.location.root.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(config.model_dump(), indent=2, ensure_ascii=False) + '\n').encode('utf-8')
        temp_path = self.path.with_name(f'.{CONFIG_FILENAME}.{os.getpid()}.{secrets.token_hex(6)}.tmp')
        fd = open_nofollow(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if self.path.is_symlink() or self.path.is_junction():
                raise ValueError('unsafe_state_directory')
            replace_with_retry(str(temp_path), self.path)
        except BaseException:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return hashlib.sha256(data).hexdigest()

    def load_or_create(self) -> tuple[AppConfig, str]:
        with self._lock:
            try:
                return self._read_locked()
            except FileNotFoundError:
                default = AppConfig()
                revision = self._write_locked(default)
                return default, revision

    def load(self) -> tuple[AppConfig, str]:
        with self._lock:
            try:
                return self._read_locked()
            except FileNotFoundError:
                raise ValueError('configuration_or_state_invalid') from None

    def public_view(self, config: AppConfig, revision: str, *, active_port: int | None = None) -> dict[str, Any]:
        return {
            'mode': config.mode,
            'host': config.host,
            'port': config.port,
            'active_port': active_port if active_port is not None else config.port,
            'data_dir': str(self.location.root),
            'data_source': self.location.source,
            'vpn_ip': config.vpn_ip,
            'smtp': {
                'host': config.smtp.host,
                'port': config.smtp.port,
                'username': config.smtp.username,
                'mail_from': config.smtp.mail_from,
                'has_password': bool(config.smtp.password),
            },
            'revision': revision,
        }

    def update_from_web(self, data: SettingsInput) -> tuple[AppConfig, str, bool, bool]:
        with self._lock:
            try:
                current, current_rev = self._read_locked()
            except FileNotFoundError:
                raise ValueError('configuration_or_state_invalid') from None
            if data.revision != current_rev:
                raise ValueError('configuration_conflict')
            next_smtp = SmtpConfig(
                host=data.smtp.host,
                port=data.smtp.port,
                username=data.smtp.username,
                password=data.smtp.password or current.smtp.password,
                mail_from=data.smtp.mail_from,
            )
            updated = AppConfig(
                version=current.version,
                mode=current.mode,
                host=current.host,
                port=data.port,
                vpn_ip=data.vpn_ip,
                smtp=next_smtp,
                admins=dict(current.admins),
            )
            shared = updated.shared_environ()
            if Mailer.configured(shared):
                Mailer({**shared, 'MAIL_TO': next_smtp.mail_from or next_smtp.username or 'check@example.com'})
            new_rev = self._write_locked(updated)
            shared_changed = updated.shared_environ() != current.shared_environ()
            port_changed = updated.port != current.port
            return updated, new_rev, shared_changed, port_changed
