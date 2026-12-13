"""Standardized single user data directory resolution and versioned JSON configuration."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import sys
import threading
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .admin import validate_admin_mapping
from .mail import Mailer
from .state import ensure_private_dir, is_unsafe_link, open_nofollow, replace_with_retry

LEGACY_CONFIG_VERSION: Literal[1] = 1
CONFIG_VERSION: Literal[2] = 2
CONFIG_FILENAME = 'config.json'
APP_DIR_NAME = 'seu-reserve'
DEFAULT_VPN_IP = '121.249.14.2'
DEFAULT_PORT = 8080
DEFAULT_SMTP_PORT = 465

TOP_LEVEL_KEYS = frozenset({'version', 'mode', 'host', 'port', 'vpn_ip', 'smtp', 'admins'})
SMTP_KEYS = frozenset({'host', 'port', 'username', 'password', 'mail_from'})
_MACOS_SYSTEM_ROOT_SYMLINKS = frozenset({'/var', '/tmp', '/etc'})


class ConfigError(ValueError):
    """Configuration error carrying a safe code (``str(exc)``) and sanitized guidance."""

    def __init__(self, reason: str, detail: str = ''):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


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


def _require_writable_dir(path: Path, info: os.stat_result) -> None:
    if is_unsafe_link(info) or not stat.S_ISDIR(info.st_mode) or not _dir_writable(path):
        raise ValueError('invalid_data_directory')


def resolve_program_dir(*, executable: Path | None = None, frozen: bool | None = None) -> Path:
    """Return the active program directory without touching the filesystem."""
    is_frozen = bool(getattr(sys, 'frozen', False)) if frozen is None else frozen
    if is_frozen:
        return (Path(executable) if executable is not None else Path(sys.executable)).resolve().parent
    return Path(__file__).resolve().parent.parent


def _expand_user_path(raw: str, *, home: Path | None = None) -> Path:
    if raw == '~':
        return home if home is not None else Path.home()
    if raw.startswith(('~/', '~\\')):
        base = home if home is not None else Path.home()
        return base / raw[2:]
    return Path(os.path.expanduser(raw))


def _canonical_without_creating(candidate: Path) -> Path:
    """Resolve existing non-link ancestors while keeping non-existent tail segments untouched."""
    current = candidate
    tail: list[str] = []
    while True:
        try:
            info = current.lstat()
        except FileNotFoundError:
            parent = current.parent
            if parent == current:
                return candidate
            tail.append(current.name)
            current = parent
            continue
        except OSError:
            return candidate
        if is_unsafe_link(info):
            return candidate
        resolved = current.resolve()
        return resolved.joinpath(*reversed(tail)) if tail else resolved


def _check_existing_ancestors_safe(path: Path) -> None:
    """Reject symlinks and Windows reparse points on existing ancestor directories."""
    ancestors: list[Path] = []
    current = path.parent
    while current != current.parent:
        ancestors.append(current)
        current = current.parent
    for ancestor in reversed(ancestors):
        if sys.platform == 'darwin' and str(ancestor) in _MACOS_SYSTEM_ROOT_SYMLINKS:
            continue
        try:
            info = ancestor.lstat()
        except FileNotFoundError:
            break
        if is_unsafe_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError('invalid_data_directory')


def resolve_data_dir(
    data_dir: str | Path | None = None,
    *,
    home: Path | None = None,
    cwd: Path | None = None,
    validate_writable: bool = True,
) -> Path:
    """Resolve the single active data directory (default ``~/.seu-reserve/`` or ``--data-dir``).

    When ``validate_writable`` is False (for read-only queries such as ``--paths``), no
    directories or write-probe files are created.
    """
    try:
        if data_dir is None:
            home_dir = home if home is not None else Path.home()
            candidate = Path(os.path.abspath(home_dir / f'.{APP_DIR_NAME}'))
            if not validate_writable:
                return _canonical_without_creating(candidate)
            home_info = home_dir.lstat()
            if is_unsafe_link(home_info) or not stat.S_ISDIR(home_info.st_mode):
                raise ValueError('invalid_data_directory')
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                _require_writable_dir(home_dir, home_info)
                return home_dir.resolve() / f'.{APP_DIR_NAME}'
            _require_writable_dir(candidate, info)
            return candidate.resolve()

        raw_text = str(data_dir).strip()
        if not raw_text:
            raise ValueError('invalid_data_directory')
        expanded = _expand_user_path(raw_text, home=home)
        base_cwd = cwd if cwd is not None else Path.cwd()
        raw_path = expanded if expanded.is_absolute() else (base_cwd / expanded)
        candidate = Path(os.path.abspath(raw_path))
        if not validate_writable:
            return _canonical_without_creating(candidate)

        _check_existing_ancestors_safe(candidate)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            current = candidate.parent
            tail = [candidate.name]
            while True:
                try:
                    parent_info = current.lstat()
                except FileNotFoundError:
                    next_parent = current.parent
                    if next_parent == current:
                        raise ValueError('invalid_data_directory') from None
                    tail.append(current.name)
                    current = next_parent
                    continue
                _require_writable_dir(current, parent_info)
                return current.resolve().joinpath(*reversed(tail))
        _require_writable_dir(candidate, info)
        return candidate.resolve()
    except ValueError:
        raise
    except (OSError, RuntimeError):
        raise ValueError('invalid_data_directory') from None


def is_outside_home(path: Path, *, home: Path | None = None) -> bool:
    """Return True when ``path`` lies outside the active user's home directory."""
    try:
        home_dir = Path(os.path.normcase(str((home if home is not None else Path.home()).resolve())))
        target = Path(os.path.normcase(str(path.resolve())))
        return not target.is_relative_to(home_dir)
    except (OSError, RuntimeError):
        return True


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


class _BaseAppConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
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
    def enforce_mode_invariants(self) -> '_BaseAppConfig':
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


class LegacyAppConfigV1(_BaseAppConfig):
    version: Literal[1] = LEGACY_CONFIG_VERSION


class AppConfig(_BaseAppConfig):
    version: Literal[2] = CONFIG_VERSION


def _recovery_hint(path: Path | None) -> str:
    prefix = f'配置文件：{path}\n' if path is not None else ''
    return (
        f'{prefix}原文件未修改。请修复该文件后重试；如需重新生成默认配置，'
        '可先将其改名备份再重启，无需删除整个数据目录。'
    )


def _validation_error(exc: ValidationError, *, path: Path | None) -> ConfigError:
    reason = 'configuration_or_state_invalid'
    key_name = ''
    for err in exc.errors():
        loc = err.get('loc', ())
        if loc and not key_name:
            key_name = '.'.join(str(part) for part in loc)
        if 'port' in loc:
            reason = 'invalid_port'
            break
        if 'vpn_ip' in loc:
            reason = 'invalid_vpn_ip'
            break
        if 'admins' in loc:
            reason = 'admin_configuration_invalid'
            break
        msg = str(err.get('msg', ''))
        matched = False
        for candidate in ('local_mode_requires_loopback', 'admin_configuration_invalid',
                          'invalid_vpn_ip', 'invalid_port'):
            if candidate in msg:
                reason = candidate
                matched = True
                break
        if matched:
            break
    where = f'字段 "{key_name}" 无效。' if key_name else '配置项校验失败。'
    return ConfigError(reason, f'{where}\n{_recovery_hint(path)}')


def _parse_config_bytes(raw: bytes, *, path: Path | None = None) -> tuple[AppConfig, bool]:
    """Parse and validate ``config.json`` bytes; return ``(config, needs_v1_upgrade)``."""
    duplicate_key: list[str] = []

    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                duplicate_key.append(key)
                raise ValueError('duplicate_key')
            result[key] = value
        return result

    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise ConfigError(
            'configuration_or_state_invalid',
            f'配置文件不是有效的 UTF-8 文本。\n{_recovery_hint(path)}',
        ) from None

    try:
        parsed = json.loads(text, object_pairs_hook=unique)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            'configuration_or_state_invalid',
            f'JSON 语法错误（第 {exc.lineno} 行，第 {exc.colno} 列）。\n{_recovery_hint(path)}',
        ) from None
    except ValueError:
        dup = duplicate_key[0] if duplicate_key else ''
        where = f'检测到重复键 "{dup}"。' if dup else '检测到重复键。'
        raise ConfigError(
            'configuration_or_state_invalid',
            f'{where}\n{_recovery_hint(path)}',
        ) from None

    if not isinstance(parsed, dict):
        raise ConfigError(
            'configuration_or_state_invalid',
            f'配置根节点必须是 JSON 对象。\n{_recovery_hint(path)}',
        )

    version = parsed.get('version')
    if type(version) is not int:
        raise ConfigError(
            'configuration_or_state_invalid',
            f'字段 "version" 必须为整数（当前支持 {LEGACY_CONFIG_VERSION} 或 {CONFIG_VERSION}）。\n{_recovery_hint(path)}',
        )
    if version > CONFIG_VERSION:
        prefix = f'配置文件：{path}\n' if path is not None else ''
        raise ConfigError(
            'unsupported_config_version',
            f'配置格式版本为 {version}，高于当前程序支持的最高版本 {CONFIG_VERSION}。'
            f'\n{prefix}原文件未修改，请升级到更新版本的 seu-reserve 后再启动。',
        )
    if version not in (LEGACY_CONFIG_VERSION, CONFIG_VERSION):
        raise ConfigError(
            'configuration_or_state_invalid',
            f'字段 "version" 的值 {version} 不受支持。\n{_recovery_hint(path)}',
        )

    unknown_top = sorted(set(parsed) - TOP_LEVEL_KEYS)
    if unknown_top:
        names = ', '.join(unknown_top)
        raise ConfigError(
            'unknown_configuration_key',
            f'包含未知配置字段：{names}。\n{_recovery_hint(path)}',
        )
    smtp_raw = parsed.get('smtp')
    if isinstance(smtp_raw, dict):
        unknown_smtp = sorted(set(smtp_raw) - SMTP_KEYS)
        if unknown_smtp:
            names = ', '.join(f'smtp.{k}' for k in unknown_smtp)
            raise ConfigError(
                'unknown_configuration_key',
                f'包含未知配置字段：{names}。\n{_recovery_hint(path)}',
            )

    if version == LEGACY_CONFIG_VERSION:
        try:
            legacy = LegacyAppConfigV1.model_validate(parsed)
        except ValidationError as exc:
            raise _validation_error(exc, path=path) from None
        upgraded_data = legacy.model_dump()
        upgraded_data['version'] = CONFIG_VERSION
        try:
            upgraded = AppConfig.model_validate(upgraded_data)
        except ValidationError as exc:
            raise _validation_error(exc, path=path) from None
        return upgraded, True

    try:
        return AppConfig.model_validate(parsed), False
    except ValidationError as exc:
        raise _validation_error(exc, path=path) from None


def _reject_unsafe_config_path(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError:
        raise ConfigError('unsafe_state_directory', f'无法检查配置文件：{path}') from None
    if is_unsafe_link(info) or not stat.S_ISREG(info.st_mode):
        raise ConfigError('unsafe_state_directory', f'配置文件不能是符号链接或非普通文件：{path}')


class ConfigStore:
    """Thread-safe atomic manager for ``config.json`` in a resolved data directory."""

    def __init__(self, root: Path):
        self.root = root
        self.path = root / CONFIG_FILENAME
        self._lock = threading.Lock()

    def _read_locked(self) -> tuple[AppConfig, str, bool]:
        _reject_unsafe_config_path(self.path)
        try:
            fd = open_nofollow(self.path, os.O_RDONLY)
        except FileNotFoundError:
            raise
        except OSError:
            raise ConfigError(
                'configuration_or_state_invalid',
                f'无法读取配置文件。\n{_recovery_hint(self.path)}',
            ) from None
        with os.fdopen(fd, 'rb') as source:
            raw = source.read()
        config, needs_upgrade = _parse_config_bytes(raw, path=self.path)
        return config, hashlib.sha256(raw).hexdigest(), needs_upgrade

    def _write_locked(self, config: AppConfig) -> str:
        ensure_private_dir(self.root)
        data = (json.dumps(config.model_dump(), indent=2, ensure_ascii=False) + '\n').encode('utf-8')
        temp_path = self.path.with_name(f'.{CONFIG_FILENAME}.{os.getpid()}.{secrets.token_hex(6)}.tmp')
        fd = open_nofollow(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            _reject_unsafe_config_path(self.path)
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
                config, revision, needs_upgrade = self._read_locked()
            except FileNotFoundError:
                default = AppConfig()
                revision = self._write_locked(default)
                return default, revision
            if needs_upgrade:
                revision = self._write_locked(config)
            return config, revision

    def load(self) -> tuple[AppConfig, str]:
        with self._lock:
            try:
                config, revision, _ = self._read_locked()
            except FileNotFoundError:
                raise ConfigError(
                    'configuration_or_state_invalid',
                    f'配置文件不存在。\n{_recovery_hint(self.path)}',
                ) from None
            return config, revision

    def public_view(self, config: AppConfig, revision: str, *, active_port: int | None = None) -> dict[str, Any]:
        return {
            'mode': config.mode,
            'host': config.host,
            'port': config.port,
            'active_port': active_port if active_port is not None else config.port,
            'data_dir': str(self.root),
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
                current, current_rev, _ = self._read_locked()
            except FileNotFoundError:
                raise ConfigError(
                    'configuration_or_state_invalid',
                    f'配置文件不存在。\n{_recovery_hint(self.path)}',
                ) from None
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
                version=CONFIG_VERSION,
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
