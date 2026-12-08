"""config_flow: 1) relay 방식 선택 — 외부(권장: HA 와 별도로 도는 App/Docker/바이너리 relay 의 observer
host/port + 선택적 basic auth) 또는 내장(HA 가 직접 띄움, 도메인+cert 경로, 접힌 고급 섹션에 listen 포트/모드),
2) 직방 계정(선택) — 내장 decloud 면 건너뜀.

relay 가 먼저인 이유: 내장 relay 는 이 설정이 끝나야 뜨고, 도어락 프로비저닝은 relay 가 뜬 뒤에 한다. 그래서 설정
시점엔 계정에 도어락이 없을 수 있고(decloud 면 계정 자체가 없음), 도어락은 relay 에 처음 접속할 때 추가된다
(__init__.py 의 _async_discover_lock). 계정은 이름/키 목록/클라우드 버튼용이라 옵션에서 나중에 넣거나 뺄 수 있다."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.hassio import is_hassio
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import (
    ZigbangAuthError,
    ZigbangCloudClient,
    ZigbangConnectionError,
    generate_imei,
)
from .const import (
    CERT_DIR,
    CERT_FILE_NAME,
    CERT_KEY_NAME,
    CONF_CERT_FILE,
    CONF_CERT_KEY,
    CONF_CERT_NAME,
    CONF_HOST,
    CONF_IMEI,
    CONF_LOCKS,
    CONF_MEMBER_ID,
    CONF_MQTTS_PORT,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_RELAY_MODE,
    CONF_RELAY_PASSWORD,
    CONF_RELAY_USERNAME,
    CONF_ROUTE_MODE,
    CONF_UDP_PORT,
    CONF_USERNAME,
    DATA_DIR,
    DEFAULT_MQTTS_PORT,
    DEFAULT_RELAY_PORT,
    DEFAULT_ROUTE_MODE,
    DEFAULT_UDP_PORT,
    DOMAIN,
    HAOS_CERT_FILE,
    HAOS_CERT_KEY,
    RELAY_MODE_EMBEDDED,
    RELAY_MODE_EXTERNAL,
    ROUTE_MODE_DECLOUD,
    ROUTE_MODES,
    SECTION_ADVANCED,
)

_LOGGER = logging.getLogger(__name__)

_ACCOUNT_KEYS = (CONF_USERNAME, CONF_PASSWORD, CONF_IMEI)


def _account_schema(current: dict[str, Any]) -> vol.Schema:
    # 전부 선택 — 아이디/비밀번호를 둘 다 비우면 계정 없이(로컬 relay 트래픽만으로) 동작.
    return vol.Schema(
        {
            vol.Optional(CONF_USERNAME, default=current.get(CONF_USERNAME, "")): str,
            vol.Optional(CONF_PASSWORD, default=current.get(CONF_PASSWORD, "")): str,
            vol.Optional(CONF_IMEI, default=current.get(CONF_IMEI, "")): str,
        }
    )


async def _async_validate_account(
    hass: HomeAssistant, user_input: dict[str, Any]
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None, str | None]:
    """계정 폼 검증. 반환 (저장할 계정 data — 계정 없음이면 {}, 계정의 도어락 목록, memberId, 에러키).
    도어락이 0개여도 에러가 아님 — 프로비저닝 전이면 아직 없는 게 정상."""
    username = (user_input.get(CONF_USERNAME) or "").strip()
    password = user_input.get(CONF_PASSWORD) or ""
    if not username and not password:
        return {}, [], None, None
    if not username or not password:
        return None, [], None, "account_incomplete"
    imei = (user_input.get(CONF_IMEI) or "").strip() or generate_imei()
    client = ZigbangCloudClient(async_get_clientsession(hass), username, password, imei)
    try:
        locks = await client.fetch_doorlocks()
    except ZigbangAuthError:
        return None, [], None, "invalid_auth"
    except ZigbangConnectionError:
        return None, [], None, "cannot_connect"
    return {CONF_USERNAME: username, CONF_PASSWORD: password, CONF_IMEI: imei}, locks, client.member_id, None


_RELAY_MENU = [RELAY_MODE_EXTERNAL, RELAY_MODE_EMBEDDED]  # 권장(외부)을 위로
_OPTIONS_MENU = [*_RELAY_MENU, "account"]


def _default_cert_paths(hass: HomeAssistant) -> tuple[str, str]:
    """HAOS /ssl 에 둘 다 있으면 그쪽(Let's Encrypt App 이 갱신까지 해줌), 아니면 <config>/zigbang_doorlock/certs/."""
    if Path(HAOS_CERT_FILE).is_file() and Path(HAOS_CERT_KEY).is_file():
        return HAOS_CERT_FILE, HAOS_CERT_KEY
    return hass.config.path(DATA_DIR, CERT_DIR, CERT_FILE_NAME), hass.config.path(DATA_DIR, CERT_DIR, CERT_KEY_NAME)


def _embedded_schema(current: dict[str, Any], default_cert: tuple[str, str]) -> vol.Schema:
    cert_name = current.get(CONF_CERT_NAME)
    advanced = vol.Schema(
        {
            vol.Required(CONF_MQTTS_PORT, default=current.get(CONF_MQTTS_PORT, DEFAULT_MQTTS_PORT)): cv.port,
            vol.Required(CONF_UDP_PORT, default=current.get(CONF_UDP_PORT, DEFAULT_UDP_PORT)): cv.port,
            vol.Required(CONF_ROUTE_MODE, default=current.get(CONF_ROUTE_MODE, DEFAULT_ROUTE_MODE)): SelectSelector(
                SelectSelectorConfig(options=ROUTE_MODES, mode=SelectSelectorMode.LIST, translation_key=CONF_ROUTE_MODE)
            ),
        }
    )
    return vol.Schema(
        {
            vol.Required(CONF_CERT_NAME, **({"default": cert_name} if cert_name else {})): str,
            vol.Required(CONF_CERT_FILE, default=current.get(CONF_CERT_FILE, default_cert[0])): str,
            vol.Required(CONF_CERT_KEY, default=current.get(CONF_CERT_KEY, default_cert[1])): str,
            # 대부분은 기본값(provision 시 주입한 18883/5683, shadow) 그대로라 접어둠.
            vol.Required(SECTION_ADVANCED): section(advanced, {"collapsed": True}),
        }
    )


def _flatten_embedded(user_input: dict[str, Any]) -> dict[str, Any]:
    """폼의 advanced 섹션(중첩 dict)을 펴서 entry 에 평평하게 저장 — EmbeddedConfig.from_conf 가 읽는 모양."""
    flat = {key: value for key, value in user_input.items() if key != SECTION_ADVANCED}
    return {**flat, **user_input.get(SECTION_ADVANCED, {})}


def _cert_files_exist(cert_file: str, cert_key: str) -> bool:
    return Path(cert_file).is_file() and Path(cert_key).is_file()


async def _async_embedded_step(
    flow: config_entries.ConfigFlow | config_entries.OptionsFlow,
    user_input: dict[str, Any] | None,
    current: dict[str, Any],
) -> tuple[dict[str, Any] | None, config_entries.FlowResult | None]:
    """config/options flow 공용 내장 relay 폼. 검증 통과시 (저장할 평평한 data, None), 아니면 (None, 폼)."""
    errors: dict[str, str] = {}
    if user_input is not None:
        data = _flatten_embedded(user_input)
        if await flow.hass.async_add_executor_job(_cert_files_exist, data[CONF_CERT_FILE], data[CONF_CERT_KEY]):
            return {CONF_RELAY_MODE: RELAY_MODE_EMBEDDED, **data}, None
        errors["base"] = "cert_not_found"
        current = data
    default_cert = await flow.hass.async_add_executor_job(_default_cert_paths, flow.hass)
    form = flow.async_show_form(step_id="embedded", data_schema=_embedded_schema(current, default_cert), errors=errors)
    return None, form


_ADDON_SLUG = "zigbang_relay"


@callback
def _relay_addon_host(hass: HomeAssistant) -> str | None:
    """설치된 Zigbang Doorlock Relay add-on 의 호스트명(HA 내부망에서 observer 9883 에 닿는 이름) — 없으면 None.

    add-on slug 는 `<저장소 해시>_zigbang_relay`, 호스트명은 그 `_` 를 `-` 로 바꾼 것(hassio
    hostname_from_addon_slug 와 같은 규칙). HAOS/Supervised 가 아니거나 Supervisor 정보가 아직 없으면 None."""
    if not is_hassio(hass):
        return None
    try:
        from homeassistant.components.hassio import (
            get_addons_list,  # hassio 가 로드된 뒤라 이미 import 돼 있음
        )

        addons = get_addons_list(hass)
    except Exception:  # noqa: BLE001 — 자동 채우기는 편의 기능, 실패하면 빈 칸으로
        return None
    for addon in addons:
        slug = str(addon.get("slug", ""))
        if slug == _ADDON_SLUG or slug.endswith(f"_{_ADDON_SLUG}"):
            return slug.replace("_", "-")
    return None


def _relay_schema(current: dict[str, Any] | None = None, default_host: str | None = None) -> vol.Schema:
    # relay_username/relay_password는 zigbang addon 0.1.5+의 observer basic auth 대응 —
    # 둘 다 비워두면(기본값) 예전처럼 무인증으로 접속(RelayClient 참조).
    if current is None:
        host_key = vol.Required(CONF_HOST, default=default_host) if default_host else vol.Required(CONF_HOST)
        return vol.Schema(
            {
                host_key: str,
                vol.Required(CONF_PORT, default=DEFAULT_RELAY_PORT): int,
                vol.Optional(CONF_RELAY_USERNAME, default=""): str,
                vol.Optional(CONF_RELAY_PASSWORD, default=""): str,
            }
        )
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=current[CONF_HOST]): str,
            vol.Required(CONF_PORT, default=current[CONF_PORT]): int,
            vol.Optional(CONF_RELAY_USERNAME, default=current.get(CONF_RELAY_USERNAME, "")): str,
            vol.Optional(CONF_RELAY_PASSWORD, default=current.get(CONF_RELAY_PASSWORD, "")): str,
        }
    )


async def _test_relay_connection(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()
    return True


class ZigbangConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._relay_data: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        # 메뉴의 step_id 도 같은 이름의 async_step_* 가 있어야 함(없으면 HA 가 UnknownStep 으로 거부).
        return self.async_show_menu(step_id="user", menu_options=_RELAY_MENU)

    async def async_step_embedded(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        data, form = await _async_embedded_step(self, user_input, {})
        if data is None:
            return form
        self._relay_data = data
        # 내장 relay 는 HA 당 하나 — 계정과 무관하게 같은 relay 를 두 번 설정하지 않게.
        await self.async_set_unique_id(RELAY_MODE_EMBEDDED)
        self._abort_if_unique_id_configured()
        if data.get(CONF_ROUTE_MODE) == ROUTE_MODE_DECLOUD:
            return self._create_entry({}, [])  # 클라우드를 안 쓰는 모드 — 계정 단계 없음
        return await self.async_step_account()

    async def async_step_external(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            if await _test_relay_connection(user_input[CONF_HOST], user_input[CONF_PORT]):
                await self.async_set_unique_id(f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}")
                self._abort_if_unique_id_configured()
                self._relay_data = {CONF_RELAY_MODE: RELAY_MODE_EXTERNAL, **user_input}
                return await self.async_step_account()
            errors["base"] = "relay_unreachable"

        schema = _relay_schema(default_host=_relay_addon_host(self.hass))
        return self.async_show_form(step_id="external", data_schema=schema, errors=errors)

    async def async_step_account(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            account, locks, member_id, error = await _async_validate_account(self.hass, user_input)
            if account is not None:
                if member_id and _account_in_use(self.hass, member_id, None):
                    errors["base"] = "account_in_use"
                else:
                    return self._create_entry({**account, **({CONF_MEMBER_ID: member_id} if member_id else {})}, locks)
            else:
                errors["base"] = error or "unknown"
        return self.async_show_form(step_id="account", data_schema=_account_schema(user_input or {}), errors=errors)

    def _create_entry(self, account: dict[str, Any], locks: list[dict[str, Any]]) -> config_entries.FlowResult:
        # 계정의 도어락 목록은 미리 넣어둠(relay 접속 전에도 엔티티가 보이게). 나머지는 relay 접속 때 추가.
        return self.async_create_entry(
            title="Zigbang 도어락",
            data={**account, **self._relay_data, CONF_LOCKS: locks},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> ZigbangOptionsFlow:
        return ZigbangOptionsFlow()


def _account_in_use(hass: HomeAssistant, member_id: str, entry_id: str | None) -> bool:
    """같은 직방 계정을 쓰는 다른 entry 가 있는지 — 예전 entry 는 unique_id 가 memberId, 새 entry 는 data 에 저장."""
    return any(
        other.entry_id != entry_id and member_id in (other.unique_id, other.data.get(CONF_MEMBER_ID))
        for other in hass.config_entries.async_entries(DOMAIN)
    )


class ZigbangOptionsFlow(config_entries.OptionsFlow):
    """relay 방식(내장/외부)과 그 설정(cert 경로, 외부 relay 이사 등), 직방 계정(추가/변경/삭제)을 변경."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        return self.async_show_menu(step_id="init", menu_options=_OPTIONS_MENU)

    async def async_step_account(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        """계정은 entry.data 에 둔다(options 는 relay 설정 전용 — 저장 때마다 통째로 교체됨). data 를 바꾸면
        __init__ 의 update listener 가 계정 변경을 보고 리로드한다."""
        entry = self.config_entry
        errors: dict[str, str] = {}
        if user_input is not None:
            account, _locks, member_id, error = await _async_validate_account(self.hass, user_input)
            if account is not None:
                if member_id and _account_in_use(self.hass, member_id, entry.entry_id):
                    errors["base"] = "account_in_use"
                else:
                    data = {key: value for key, value in entry.data.items() if key not in (*_ACCOUNT_KEYS, CONF_MEMBER_ID)}
                    data.update(account)
                    if member_id:
                        data[CONF_MEMBER_ID] = member_id
                    self.hass.config_entries.async_update_entry(entry, data=data)
                    return self.async_create_entry(title="", data=dict(entry.options))
            else:
                errors["base"] = error or "unknown"
        current = user_input or {key: entry.data.get(key, "") for key in _ACCOUNT_KEYS}
        return self.async_show_form(step_id="account", data_schema=_account_schema(current), errors=errors)

    async def async_step_embedded(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        current = {**self.config_entry.data, **self.config_entry.options}
        data, form = await _async_embedded_step(self, user_input, current)
        return self.async_create_entry(title="", data=data) if data is not None else form

    async def async_step_external(self, user_input: dict[str, Any] | None = None) -> config_entries.FlowResult:
        errors: dict[str, str] = {}
        current = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            # 내장→외부 전환이면 접속확인을 건너뜀: 같은 호스트의 외부 relay 는 내장 relay 가 18883/5683 을 쥐고
            # 있는 동안 bind 실패로 못 떠서 observer 가 닫혀있는 게 정상이다. 저장→reload 로 내장 relay 가
            # 내려가 포트가 비면 외부 relay(restart=always)가 뜨고 RelayClient 가 재접속한다("relay 연결" 센서로 확인).
            switching_from_embedded = current.get(CONF_RELAY_MODE) == RELAY_MODE_EMBEDDED
            if switching_from_embedded or await _test_relay_connection(user_input[CONF_HOST], user_input[CONF_PORT]):
                return self.async_create_entry(title="", data={CONF_RELAY_MODE: RELAY_MODE_EXTERNAL, **user_input})
            errors["base"] = "relay_unreachable"

        # 내장 모드였던 entry 엔 host/port 가 없음 — 그땐 빈 폼(최초 설정과 동일)으로.
        schema = _relay_schema(current) if CONF_HOST in current else _relay_schema(default_host=_relay_addon_host(self.hass))
        return self.async_show_form(step_id="external", data_schema=schema, errors=errors)
