"""Zigbang Doorlock 통합 구성요소.

락 상태갱신/제어는 ../zigbang 로컬 relay 의 observer 포트를 통해 push 로 처리한다
(iot_class: local_push) — 클라우드는 상시 폴링하지 않는다.

단, pin 레지스트리(pinId->지문/카드/키패드 등 어떤 자격증명인지)와 doorlockStatusVO 기반
라이브상태(locked/battery/dummy_mode/use_magic_number/use_2way_auth/away_indoor_armed)는
REST 로도 받는다: relay observer 는 tap 이라 HA 가 뜨기 전 트래픽은 못 보고, 실측 로그
(private/logs/*ocpdataBus*.txt, ../zigbang) 확인 결과 pinInfoXXX 는 세션 부트스트랩에도 항상
오는 게 아니라 그 슬롯이 등록/터치될 때만 개별적으로 오며 실제 카드 언락 순간에도 안 실려있던
사례가 있었다. 게다가 **앱에서 pin 이름만 바꾸는 건 도어락 쪽에 아무 트래픽도 안 보낸다**(실측
확인) — relay 로는 그 변경을 원리적으로 절대 못 알아챈다. 보안설정 스위치들도 마찬가지로 HA가
막 시작했을 때는 relay 트래픽이 잡히기 전까지 unknown 상태로 남는데, membersdoorlocklist 응답의
doorlockStatusVO에 이미 이 값들이 실려있는 게 실측 확인돼서(fixtures/
membersdoorlocklist_response.json, api.py의 fetch_doorlocks 참조) 같이 REST로 시딩한다. 그래서:
  - async_setup_entry 에서 시작마다 1회 REST 로 초기 시딩(실패해도 lock/battery/rssi 등 핵심기능은
    relay 로 그대로 동작 — 아래 try/except).
  - button.py 의 "클라우드 데이터 새로고침" 버튼으로 언제든 다시 REST 로 받아올 수 있음(재시작 없이).
  - relay 의 Basic-AttrGroup/IDPEVENT push 는 그 사이 바뀐 값을 실시간으로 보조 반영.

직방 계정은 선택이다(decloud 는 계정 없이 쓰는 모드, 내장 relay 는 설정 → relay 기동 → 프로비저닝 순이라
설정 시점엔 계정에 도어락이 아직 없을 수 있음). 그래서 도어락 목록은 설정 때 고정하지 않고, relay 에 처음
접속하는 도어락을 그때 추가한다(_async_discover_lock — 엔티티도 재시작 없이 SIGNAL_NEW_LOCK 으로 추가).
계정이 없으면 위 REST 시딩은 전부 건너뛰고 relay 트래픽만으로 동작한다(키 이름은 락이 올리는 pinInfo 로).
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from . import embedded_relay
from .api import ZigbangCloudClient
from .const import (
    ACCESS_LABELS,
    CONF_HOST,
    CONF_IMEI,
    CONF_LOCKS,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_RELAY_MODE,
    CONF_RELAY_PASSWORD,
    CONF_RELAY_USERNAME,
    CONF_ROUTE_MODE,
    CONF_USERNAME,
    DEFAULT_LOCK_NAME,
    DOMAIN,
    HA_PIN_NAME,
    PIN_TYPE_LABELS,
    PLATFORMS,
    RELAY_MODE_EMBEDDED,
    RELAY_OFFLINE_GRACE,
    ROUTE_MODE_DECLOUD,
    SIGNAL_EVENT,
    SIGNAL_NEW_LOCK,
)
from .coordinator import ZigbangCoordinator
from .protocol import extract_basic_attrgroup_patch, extract_idpevent, extract_pin_registry_patch
from .relay_client import RelayClient

_LOGGER = logging.getLogger(__name__)

_SEED_TIMEOUT = 30  # 시작시 클라우드 REST 시딩 전체 상한(초)
# 계정 목록에 없는 도어락의 직방 등록 확인 간격(초, 누적 아님) — 도어락이 relay 를 거쳐 서버에 처음 접속해 등록되기까지.
_LINK_RETRY_DELAYS = (30, 120, 600)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # 내장 relay 는 클라우드 REST 보다 먼저 띄운다 — 못 띄우면(NotReady) 재시도마다 로그인을 반복하지 않게.
    host, port, relay_username, relay_password = await _async_relay_endpoint(hass, entry)

    locks: list[dict[str, Any]] = await _ensure_ha_pin_tokens(hass, entry, entry.data.get(CONF_LOCKS, []))
    locks_by_tpid = {lock["tp_id"]: lock for lock in locks}
    ha_pin_tokens = {tp_id: lock["ha_pin_token"] for tp_id, lock in locks_by_tpid.items()}

    has_account = _has_account(entry)
    if has_account:
        initial_registries, live_status_by_tpid, already_registered, adopted_tokens, registry_seed_ok = (
            await _fetch_initial_cloud_state(hass, entry, locks_by_tpid, ha_pin_tokens)
        )
    else:
        # 확인할 클라우드가 없음 — 경고 없이(seed_ok) 아래 entry 의 등록 기록만 믿는다.
        initial_registries, live_status_by_tpid, adopted_tokens = {}, {}, {}
        already_registered, registry_seed_ok = set(), True

    # HA pin 등록 기록(ha_pin_registered): REST 로 키 목록을 확인한 도어락은 그 결과로 갱신, 확인 못 한 도어락(계정
    # 없음/조회 실패/계정 목록에 없음)은 기록을 믿는다 — 안 그러면 재시작마다 이미 락에 있는 HA 키를 다시 등록(408)한다.
    rest_checked = set(initial_registries) if has_account and registry_seed_ok else set()
    already_registered |= {
        tp_id for tp_id, lock in locks_by_tpid.items() if tp_id not in rest_checked and lock.get("ha_pin_registered")
    }
    ha_pin_tokens.update(adopted_tokens)
    updated_locks = {
        tp_id: {
            **lock,
            **({"ha_pin_token": adopted_tokens[tp_id]} if tp_id in adopted_tokens else {}),
            **({"ha_pin_registered": tp_id in already_registered} if tp_id in rest_checked else {}),
            # 발견 때 계정 목록에 없었다가(직방 등록 전) 그 사이 등록된 도어락 — 클라우드의 deviceId/이름/모델로 채움.
            **(_cloud_lock_fields(live_status_by_tpid[tp_id], lock) if tp_id in live_status_by_tpid else {}),
        }
        for tp_id, lock in locks_by_tpid.items()
    }
    if updated_locks != locks_by_tpid:
        locks_by_tpid = updated_locks
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_LOCKS: list(locks_by_tpid.values())})

    coordinator = ZigbangCoordinator(hass, entry.entry_id)
    coordinator.data = {
        tp_id: {
            **_initial_lock_state(lock, live_status_by_tpid.get(tp_id), initial_registries.get(tp_id, {})),
            # 직방 계정 등록(binary_sensor) — 계정 목록을 받아봤을 때만 True/False, 아니면 미상.
            "cloud_registered": (tp_id in live_status_by_tpid) if has_account and registry_seed_ok else None,
        }
        for tp_id, lock in locks_by_tpid.items()
    }

    def on_message(tp_id: str, payload: dict[str, Any]) -> None:
        _handle_relay_message(hass, entry.entry_id, coordinator, tp_id, payload)

    def on_session(tp_id: str, online: bool, info: dict[str, Any]) -> None:
        _handle_relay_session(hass, entry, coordinator, tp_id, online, info)

    async def on_discover(tp_id: str) -> tuple[str, bool] | None:
        return await _async_discover_lock(hass, entry, coordinator, tp_id)

    def on_registered(tp_id: str) -> None:
        _update_lock(hass, entry, tp_id, ha_pin_registered=True)

    relay = RelayClient(
        host=host,
        port=port,
        username=relay_username,
        password=relay_password,
        tracked_tpids=set(locks_by_tpid),
        on_message=on_message,
        ha_pin_tokens=ha_pin_tokens,
        already_registered=already_registered,
        registry_seed_ok=registry_seed_ok,
        on_session=on_session,
        on_discover=on_discover,
        on_registered=on_registered,
    )
    relay_task = hass.loop.create_task(relay.run(), name=f"{DOMAIN}_relay_{entry.entry_id}")

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "coordinator": coordinator,
        "relay": relay,
        "relay_task": relay_task,
        "locks": locks_by_tpid,
        "reload_key": _reload_key(entry),
        "link_tasks": {},
    }
    for tp_id, state in coordinator.data.items():
        if state["cloud_registered"] is False:
            _schedule_cloud_link(hass, entry, tp_id)

    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        data = hass.data[DOMAIN].pop(entry.entry_id)
        await data["relay"].stop()
        data["relay_task"].cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await data["relay_task"]
    return unload_ok


def _reload_key(entry: ConfigEntry) -> tuple[Any, ...]:
    """이 값이 바뀔 때만 reload — 옵션(relay 방식/설정)과 계정. entry.data 의 도어락 목록/토큰/등록 기록은
    실행 중에 이 통합이 직접 갱신하는데(새 도어락 추가 등), 그때마다 reload 하면 내장 relay 까지 재시작돼서
    도어락 연결이 끊긴다."""
    return (dict(entry.options), *(entry.data.get(key) for key in (CONF_USERNAME, CONF_PASSWORD, CONF_IMEI)))


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    data = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if data is not None and data["reload_key"] == _reload_key(entry):
        return
    await hass.config_entries.async_reload(entry.entry_id)


def _has_account(entry: ConfigEntry) -> bool:
    return bool(entry.data.get(CONF_USERNAME) and entry.data.get(CONF_PASSWORD))


def _initial_lock_state(
    lock: dict[str, Any], live_status: dict[str, Any] | None, registry: dict[tuple[str, int], dict[str, Any]]
) -> dict[str, Any]:
    """coordinator 의 락별 초기 상태. live_status 는 REST(fetch_doorlocks) 결과 — 없으면(계정 없음/조회 실패)
    locked/battery_raw 만 entry 에 저장된 옛 스냅샷(계정으로 처음 등록한 시점)으로 폴백한다(아예 없는 것보단
    낫다). 보안설정 스위치 4종은 신뢰할 옛 스냅샷이 없어 relay 트래픽이 올 때까지 unknown."""
    if live_status is not None:
        status = _live_status_patch(live_status)
    else:
        status = {key: None for key in _LIVE_STATUS_FIELDS}
        status.update(locked=lock.get("locked"), battery_raw=lock.get("battery_raw"))
    return {
        **status,
        "rssi": None,
        "pin_registry": registry,
        "last_access": None,
        "last_method": None,
        "last_user_name": None,
        "last_pin_id": None,
        "last_unlock_at": None,
        "jammed": False,
        # 락이 relay 에 붙어있는지(binary_sensor.py) — relay 세션 이벤트/observer 연결로 갱신, 처음엔 미상.
        "relay_connected": None,
        "relay_peer": None,
        "relay_changed_at": None,
    }


def _update_lock(hass: HomeAssistant, entry: ConfigEntry, tp_id: str, **fields: Any) -> None:
    """도어락 하나의 저장정보(entry.data[CONF_LOCKS])를 갱신 — 메모리(hass.data)와 entry 를 같이. 바뀐 게
    없으면 아무것도 안 함. entry.data 는 불변 취급이라 새 dict 로 교체."""
    data = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if data is None or tp_id not in data["locks"]:
        return
    lock = data["locks"][tp_id]
    new_lock = {**lock, **fields}
    if new_lock == lock:
        return
    data["locks"] = {**data["locks"], tp_id: new_lock}
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_LOCKS: list(data["locks"].values())})


def _model_from_tpid(tp_id: str) -> str | None:
    """tpId = "<모델>.<MAC>"(예 SHP-DP960SG.AABBCCDDEEFF) — 계정 없이 추가한 도어락의 모델 표시용."""
    model, sep, _ = tp_id.partition(".")
    return model if sep and model else None


async def _async_discover_lock(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: ZigbangCoordinator, tp_id: str
) -> tuple[str, bool] | None:
    """relay 에 처음 보이는 도어락을 이 entry 에 추가(relay_client.OnDiscover). 반환: (HA pin 토큰, 이미 락에
    등록돼있는지), 안 맡으면 None.

    - 다른 entry 가 이미 맡은 도어락은 건너뜀(같은 relay 를 여러 entry 가 볼 때 엔티티 중복 방지).
    - 계정이 있으면 클라우드에서 이름/모델/deviceId/키 목록을 받는다. 계정 목록에 없으면(아직 직방 등록 전 —
      bridge 모드면 relay 를 거쳐 서버에 접속하면서 등록됨) 기본 이름으로 추가하고 등록 확인을 예약한다
      (_schedule_cloud_link). 조회 자체가 실패하면 기본 이름으로 추가(키 목록은 relay 로 채워짐).
    - 계정이 없으면 기본 이름(+ tpId 끝 4자리)과 tpId 의 모델명으로 추가."""
    for other_id, other in hass.data.get(DOMAIN, {}).items():
        if other_id != entry.entry_id and tp_id in other.get("locks", {}):
            _LOGGER.debug("도어락(tpId=%s)은 다른 설정 항목이 맡고 있어 건너뜁니다", tp_id)
            return None

    lock: dict[str, Any] = {
        "tp_id": tp_id,
        "device_id": None,
        "model": _model_from_tpid(tp_id),
        "name": f"{DEFAULT_LOCK_NAME} {tp_id[-4:]}",
        "ha_pin_token": secrets.token_hex(8),
    }
    live_status: dict[str, Any] | None = None
    registry: dict[tuple[str, int], dict[str, Any]] = {}
    registered = False
    cloud_registered: bool | None = None
    if _has_account(entry):
        try:
            async with asyncio.timeout(_SEED_TIMEOUT):
                client = _build_cloud_client(hass, entry)
                await client.login()
                cloud = next((item for item in await client.fetch_doorlocks() if item["tp_id"] == tp_id), None)
                cloud_registered = cloud is not None
                if cloud is not None:
                    lock.update(_cloud_lock_fields(cloud, lock))
                    live_status = cloud
                    raw = await client.fetch_pin_registry(cloud["device_id"])
                    registry = _strip_pin_tokens(raw)
                    _warn_if_duplicate_ha_pins(raw, tp_id)
                    existing = _find_named_pin(raw, HA_PIN_NAME)
                    if existing is not None:
                        lock["ha_pin_token"] = existing["pin_token"]
                        registered = True
        except Exception as err:  # noqa: BLE001 - 클라우드 실패로 도어락 추가 자체를 막지 않음
            _LOGGER.warning("새 도어락(tpId=%s)의 클라우드 정보 조회 실패 — 기본 이름으로 추가합니다: %s", tp_id, err or type(err).__name__)
    lock["ha_pin_registered"] = registered

    data = hass.data[DOMAIN][entry.entry_id]
    data["locks"] = {**data["locks"], tp_id: lock}
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_LOCKS: list(data["locks"].values())})
    coordinator.async_set_updated_data(
        {**coordinator.data, tp_id: {**_initial_lock_state(lock, live_status, registry), "cloud_registered": cloud_registered}}
    )
    async_dispatcher_send(hass, SIGNAL_NEW_LOCK.format(entry.entry_id), tp_id, lock)
    _LOGGER.info("relay 에 접속한 새 도어락을 추가했습니다(tpId=%s, 이름=%s)", tp_id, lock["name"])
    if cloud_registered is False:
        _schedule_cloud_link(hass, entry, tp_id)
    return lock["ha_pin_token"], registered


def _cloud_lock_fields(cloud: dict[str, Any], lock: dict[str, Any]) -> dict[str, Any]:
    """fetch_doorlocks 결과에서 도어락 저장정보로 옮길 값(deviceId/이름/모델)."""
    return {"device_id": cloud["device_id"], "name": cloud["name"], "model": cloud.get("model") or lock.get("model")}


class LockNotInAccountError(Exception):
    """설정된 직방 계정의 도어락 목록에 이 도어락이 없음(직방 등록 전, 또는 계정 없이 프로비저닝)."""


def _is_local_only(entry: ConfigEntry) -> bool:
    """내장 relay 가 decloud(직방 서버에 연결 안 함)면 직방 등록이 일어날 수 없음 — 외부 relay 의 모드는 모름."""
    conf = {**entry.data, **entry.options}
    return conf.get(CONF_RELAY_MODE) == RELAY_MODE_EMBEDDED and conf.get(CONF_ROUTE_MODE) == ROUTE_MODE_DECLOUD


def _schedule_cloud_link(hass: HomeAssistant, entry: ConfigEntry, tp_id: str) -> None:
    """계정 목록에 없는 도어락이 직방에 등록되는지(bridge 모드에서 relay 를 거쳐 서버에 접속하면 됨) 몇 번 다시
    확인한다. 이 통합이 등록을 대신 해주지는 않는다 — 도어락이 프로비저닝 때 받은 계정 정보로 스스로 등록하므로,
    계정 없이 프로비저닝한 도어락은 등록되지 않고 끝내 미등록으로 남는다(경고만)."""
    data = hass.data[DOMAIN][entry.entry_id]
    if tp_id in data["link_tasks"] or _is_local_only(entry):
        return
    task = entry.async_create_background_task(hass, _async_link_cloud(hass, entry, tp_id), f"{DOMAIN}_cloud_link_{tp_id}")
    data["link_tasks"][tp_id] = task
    task.add_done_callback(lambda _task: data["link_tasks"].pop(tp_id, None))


async def _async_link_cloud(hass: HomeAssistant, entry: ConfigEntry, tp_id: str) -> None:
    for delay in _LINK_RETRY_DELAYS:
        await asyncio.sleep(delay)
        try:
            # 키 재등록은 안 함 — 로컬(decloud)에서 등록한 HA 키가 클라우드 키 목록엔 없을 수 있는데, 같은 토큰을 다시
            # 보내는 건 미검증(protocol.build_register_key). 이름/키 목록/등록 상태만 채운다.
            await async_refresh_cloud_data(hass, entry, tp_id, reregister=False)
        except LockNotInAccountError:
            continue
        except Exception as err:  # noqa: BLE001 - 클라우드 일시 장애 — 다음 시도
            _LOGGER.debug("직방 등록 확인 실패(tpId=%s): %s", tp_id, err)
            continue
        _LOGGER.info("도어락(tpId=%s)이 직방 계정에 등록된 것을 확인했습니다", tp_id)
        return
    _LOGGER.warning(
        "도어락(tpId=%s)이 설정된 직방 계정에 등록되지 않았습니다. relay 가 직방 서버에 연결하는 모드(shadow/proxy)인지"
        " 확인하세요. 계정 없이(또는 다른 계정으로) 프로비저닝한 도어락은 직방 등록을 지원하지 않습니다 — 직방 앱에서"
        " 쓰려면 도어락을 리셋하고 이 계정으로(--login-id) 다시 프로비저닝하세요.", tp_id,
    )


def _build_cloud_client(hass: HomeAssistant, entry: ConfigEntry) -> ZigbangCloudClient:
    return ZigbangCloudClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_IMEI],
    )


async def _ensure_ha_pin_tokens(hass: HomeAssistant, entry: ConfigEntry, locks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """도어락마다 HA 전용 영구 unlock pin(16-hex)이 없으면 1회 생성해서 entry.data 에 영구저장.
    entry.data 는 불변 취급이 원칙이라 직접 mutate 하지 않고 새 리스트/딕셔너리로 교체."""
    updated: list[dict[str, Any]] = []
    changed = False
    for lock in locks:
        if not lock.get("ha_pin_token"):
            lock = {**lock, "ha_pin_token": secrets.token_hex(8)}
            changed = True
        updated.append(lock)
    if changed:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_LOCKS: updated})
    return updated


_LIVE_STATUS_FIELDS = ("locked", "battery_raw", "dummy_mode", "use_magic_number", "use_2way_auth", "away_indoor_armed")


def _live_status_patch(lock: dict[str, Any]) -> dict[str, Any]:
    """api.py의 fetch_doorlocks()가 반환하는 lock dict에서 coordinator에 얹을 라이브상태
    필드만 뽑는다 — 최초 REST 시딩(async_setup_entry)과 수동 새로고침(async_refresh_cloud_data)
    이 공용으로 쓴다."""
    return {key: lock.get(key) for key in _LIVE_STATUS_FIELDS}


def _strip_pin_tokens(
    registry: dict[tuple[str, int], dict[str, Any]]
) -> dict[tuple[str, int], dict[str, Any]]:
    """pin_token(원본 자격증명 값)은 절대 coordinator.data(엔티티가 읽는 공용 상태)에 안 둔다.
    pin_id는 남긴다 — IDPEVENT 처리에서 (pinType, pinId) 조합 키로 못 찾을 때 pin_id 단독으로
    다시 찾는 폴백(_handle_relay_message 참조)에 필요."""
    return {
        key: {"pin_id": info.get("pin_id"), "pin_type": info.get("pin_type"), "pin_name": info.get("pin_name")}
        for key, info in registry.items()
    }


async def _fetch_initial_cloud_state(
    hass: HomeAssistant,
    entry: ConfigEntry,
    locks_by_tpid: dict[str, dict[str, Any]],
    ha_pin_tokens: dict[str, str],
) -> tuple[dict[str, dict[tuple[str, int], dict[str, Any]]], dict[str, dict[str, Any]], set[str], dict[str, str], bool]:
    """모듈 docstring 참조 — 실패해도 빈 결과로 degrade, 핵심기능(lock/sensor)엔 영향 없음.
    반환: (엔티티용 공개 레지스트리, tpId별 doorlockStatusVO 기반 라이브상태(api.py의
    fetch_doorlocks 반환 dict — locked/battery_raw/dummy_mode/use_magic_number/use_2way_auth/
    away_indoor_armed), HA 영구키가 이미 등록 확인된 tpId 집합, 채택된 토큰들, 이 REST 시딩
    자체가 성공했는지).

    entry.data 에 저장된 토큰이 락과 안 맞아도, 이름이 HA_PIN_NAME 인 pin이 이미 락에 있으면
    새로 등록하지 않고 그 토큰을 채택한다 — 안 그러면 재시작마다 새 토큰이 생겨서(entry.data
    저장이 안 됐거나 재구성된 경우 등) self-heal이 매번 새 pin을 쌓는다(실측 확인된 버그,
    2026-08-20). 마지막 bool(seed_ok)이 False면 이 조회 자체가 실패한 거라, RelayClient의
    self-heal/lazy 등록이 "락에 이미 이 이름의 키가 있었는지" 확인 없이 등록하게 된다 —
    relay_client.py의 registry_seed_ok 참조."""
    public_registries: dict[str, dict[tuple[str, int], dict[str, Any]]] = {}
    live_status_by_tpid: dict[str, dict[str, Any]] = {}
    already_registered: set[str] = set()
    adopted_tokens: dict[str, str] = {}
    seed_ok = True
    try:
        # HA 공용 aiohttp 세션은 요청당 5분까지 기다린다 — 클라우드가 응답 없이 걸리면 그동안 entry 설정과
        # 엔티티 생성이 멈추므로 시딩 전체에 상한을 둔다(넘으면 아래와 같이 시딩 실패로 진행).
        async with asyncio.timeout(_SEED_TIMEOUT):
            client = _build_cloud_client(hass, entry)
            await client.login()
            for lock in await client.fetch_doorlocks():
                if lock["tp_id"] in locks_by_tpid:
                    live_status_by_tpid[lock["tp_id"]] = lock
            # 계정 목록에 없는 도어락(계정 없이/다른 계정으로 프로비저닝, 아직 직방에 등록 전)은 키 목록을 볼 수 없어
            # 건너뜀 — 호출측이 entry 의 등록 기록으로 대신한다. deviceId 는 클라우드 값(발견 때 몰랐을 수 있음).
            for tp_id in locks_by_tpid:
                cloud = live_status_by_tpid.get(tp_id)
                if cloud is None:
                    continue
                raw = await client.fetch_pin_registry(cloud["device_id"])
                public_registries[tp_id] = _strip_pin_tokens(raw)
                _warn_if_duplicate_ha_pins(raw, tp_id)
                if _has_ha_pin(raw, ha_pin_tokens[tp_id]):
                    already_registered.add(tp_id)
                    continue
                existing = _find_named_pin(raw, HA_PIN_NAME)
                if existing is not None:
                    _LOGGER.info(
                        "저장된 HA pin 토큰이 락과 안 맞아서, 락에 이미 등록된 HA pin 토큰을 재사용합니다"
                        "(tpId=%s) — 새로 등록하지 않음", tp_id,
                    )
                    adopted_tokens[tp_id] = existing["pin_token"]
                    already_registered.add(tp_id)
    except Exception as err:  # noqa: BLE001 - 여기서 실패는 치명적이지 않음(아래 docstring)
        seed_ok = False
        _LOGGER.warning("클라우드 상태 시딩 실패(카드/지문 세분화·보안설정 스위치 초기값은 안 되지만 나머지는 정상 동작): %s", err or type(err).__name__)
    return public_registries, live_status_by_tpid, already_registered, adopted_tokens, seed_ok


def _has_ha_pin(registry: dict[tuple[str, int], dict[str, Any]], ha_pin_token: str) -> bool:
    return any(info.get("pin_token") == ha_pin_token for info in registry.values())


def _find_named_pin(registry: dict[tuple[str, int], dict[str, Any]], pin_name: str) -> dict[str, Any] | None:
    return next((info for info in registry.values() if info.get("pin_name") == pin_name and info.get("pin_token")), None)


def _find_all_named_pins(registry: dict[tuple[str, int], dict[str, Any]], pin_name: str) -> list[tuple[int, str]]:
    """이름이 pin_name 인 pin 전부 -> [(pinId, pin_token), ...]. "HA 키 초기화" 버튼이
    지울 대상을 정확히 고르는 용도(_find_named_pin 은 하나만 리턴해서 중복 청소엔 안 맞음).
    registry 키는 (pinType, pinId)라 여기 리턴하는 pinId는 info["pin_id"]에서 뽑는다."""
    return [
        (info["pin_id"], info["pin_token"])
        for info in registry.values()
        if info.get("pin_name") == pin_name and info.get("pin_token")
    ]


def _warn_if_duplicate_ha_pins(registry: dict[tuple[str, int], dict[str, Any]], tp_id: str) -> None:
    """REST로 락의 실제 pin 목록을 확인할 때마다 호출 — 이름이 HA_PIN_NAME인 pin이 2개
    이상이면 경고만 하고 자동으로 지우지 않는다(삭제는 위험도가 높아서 "HA 키 초기화"
    버튼으로 사람이 직접 눌러야만 실행됨, button.py 참조)."""
    named = _find_all_named_pins(registry, HA_PIN_NAME)
    if len(named) > 1:
        _LOGGER.warning(
            "이름이 %r인 pin이 %d개 있습니다(pinId=%s, tpId=%s) — REST 시딩 실패 중 self-heal이"
            " 중복 등록했을 가능성이 있습니다. '%s 키 초기화' 버튼으로 정리하거나"
            " helper/manage_pins.py로 직접 확인해서 정리하는 걸 권장합니다.",
            HA_PIN_NAME, len(named), [pin_id for pin_id, _ in named], tp_id, HA_PIN_NAME,
        )


async def async_refresh_cloud_data(hass: HomeAssistant, entry: ConfigEntry, tp_id: str, *, reregister: bool = True) -> None:
    """button.py 의 "클라우드 데이터 새로고침"에서 호출 — pin 레지스트리뿐 아니라
    doorlockStatusVO 기반 라이브상태(locked/battery/dummy_mode/use_magic_number/use_2way_auth/
    away_indoor_armed)도 같이 갱신한다(fixtures/membersdoorlocklist_response.json 실측 —
    REST 응답에 이미 이 값들이 다 있음, api.py의 fetch_doorlocks 참조). 여기선 실패를 삼키지
    않고 그대로 올려서 버튼을 누른 사용자에게 실패가 보이게 한다(시작시 자동시딩과 반대 정책).
    REST 로 다시 받아본 결과 HA pin 이 안 보이면(사용자가 앱에서 직접 지웠거나 락 초기화 등)
    바로 재등록까지 한다 — 다음 unlock 을 기다리지 않음. HA pin 이 이미 있는 걸로 확인되면
    relay.mark_registered 로 그 사실을 알려서(시작시 REST 시딩이 실패했던 tpId라도) 다음
    relay 트래픽에서 self-heal이 이미 있는 키를 또 등록해 중복을 만들지 않게 한다."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: ZigbangCoordinator = data["coordinator"]
    lock_info = data["locks"][tp_id]
    relay: RelayClient = data["relay"]

    client = _build_cloud_client(hass, entry)
    await client.login()
    device_id = await _async_resolve_device_id(hass, entry, client, tp_id, coordinator)

    registry = await client.fetch_pin_registry(device_id)
    _replace_pin_registry(coordinator, tp_id, _strip_pin_tokens(registry))
    relay.mark_registry_seed_ok()
    _warn_if_duplicate_ha_pins(registry, tp_id)

    if _has_ha_pin(registry, lock_info["ha_pin_token"]):
        relay.mark_registered(tp_id)
        _update_lock(hass, entry, tp_id, ha_pin_registered=True)
        return

    existing = _find_named_pin(registry, HA_PIN_NAME)
    if existing is not None:
        _LOGGER.info(
            "저장된 HA pin 토큰이 락과 안 맞아서, 락에 이미 등록된 HA pin 토큰을 재사용합니다"
            "(tpId=%s) — 새로 등록하지 않음", tp_id,
        )
        adopted = existing["pin_token"]
        _update_lock(hass, entry, tp_id, ha_pin_token=adopted, ha_pin_registered=True)
        relay.adopt_token(tp_id, adopted)
        return

    if not reregister:
        _LOGGER.info("직방 키 목록에 HA 키가 없습니다(tpId=%s) — 필요하면 '클라우드 데이터 새로고침'으로 재등록", tp_id)
        return
    _LOGGER.info("HA pin 이 락에 없어서 재등록합니다(tpId=%s)", tp_id)
    # 앱에서 HA 키를 지운 경우 등 — relay 가 "등록됨"으로 기억하고 있으면 ensure_registered 가 아무것도 안 하므로.
    relay.mark_unregistered(tp_id)
    _update_lock(hass, entry, tp_id, ha_pin_registered=False)
    await relay.ensure_registered(tp_id)


async def _async_resolve_device_id(
    hass: HomeAssistant, entry: ConfigEntry, client: ZigbangCloudClient, tp_id: str, coordinator: ZigbangCoordinator | None = None
) -> str:
    """REST 키 목록 조회에 필요한 deviceId. 클라우드 조회 없이 추가된 도어락(계정 추가 전/조회 실패 시 발견)은
    없으므로 도어락 목록에서 찾아 저장한다. coordinator 를 주면 받은 라이브상태도 같이 반영."""
    data = hass.data[DOMAIN][entry.entry_id]
    lock_info = data["locks"][tp_id]
    device_id = lock_info.get("device_id")
    if device_id and coordinator is None:
        return device_id
    coordinator = coordinator or data["coordinator"]
    cloud = next((lock for lock in await client.fetch_doorlocks() if lock["tp_id"] == tp_id), None)
    if cloud is None:
        _merge_state(coordinator, tp_id, {"cloud_registered": False})
        raise LockNotInAccountError(f"설정된 직방 계정의 도어락 목록에 이 도어락(tpId={tp_id})이 없습니다")
    _merge_state(coordinator, tp_id, {**_live_status_patch(cloud), "cloud_registered": True})
    if not device_id:
        fields = _cloud_lock_fields(cloud, lock_info)
        _update_lock(hass, entry, tp_id, **fields)
        # 이미 만들어진 기기의 이름/모델도 클라우드 값으로(사용자가 HA 에서 바꾼 이름은 name_by_user 라 그대로).
        device_registry = dr.async_get(hass)
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
            if (DOMAIN, tp_id) in device.identifiers:
                device_registry.async_update_device(device.id, name=fields["name"], model=fields["model"])
    return cloud["device_id"]


async def async_reset_ha_pins(hass: HomeAssistant, entry: ConfigEntry, tp_id: str) -> int:
    """"HA 키 초기화" 버튼(button.py, 기본 비활성화) 전용 — 이름이 HA_PIN_NAME인 pin을 락에서
    전부 지우고 새 토큰으로 딱 하나만 재등록한다. 중복이 쌓였을 때 python을 직접 실행하기
    어려운 환경(HAOS 등)에서도 HA 안에서 정리할 수 있게 하는 최후 수단이라 위험도가 높다:
    - 지금 실제로 쓰이고 있는 키까지 포함해서 이름이 같은 건 전부 지운다(그래서 반드시
      뒤이어 새 키를 등록까지 한다 — 지우기만 하고 끝나면 그 사이엔 unlock이 안 된다).
    - 같은 토큰을 재등록하는 건 PROTOCOL.md §9가 미검증이라고 경고한 영역이라(protocol.py의
      build_register_key 참조) 재사용하지 않고 새 토큰을 만든다.
    반환값: 삭제한 pin 개수."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator: ZigbangCoordinator = data["coordinator"]
    relay: RelayClient = data["relay"]

    client = _build_cloud_client(hass, entry)
    await client.login()
    device_id = await _async_resolve_device_id(hass, entry, client, tp_id)
    registry = await client.fetch_pin_registry(device_id)
    targets = _find_all_named_pins(registry, HA_PIN_NAME)

    for _pin_id, pin_token in targets:
        await relay.delete_pin(tp_id, pin_token)

    new_token = secrets.token_hex(8)
    _update_lock(hass, entry, tp_id, ha_pin_token=new_token, ha_pin_registered=False)
    relay.replace_ha_pin_token(tp_id, new_token)
    await relay.ensure_registered(tp_id)

    registry_after = await client.fetch_pin_registry(device_id)
    _replace_pin_registry(coordinator, tp_id, _strip_pin_tokens(registry_after))

    return len(targets)


async def _async_relay_endpoint(hass: HomeAssistant, entry: ConfigEntry) -> tuple[str, int, str | None, str | None]:
    """RelayClient 가 붙을 observer (host, port, username, password). 내장 모드면 relay 를 띄운다."""
    conf = {**entry.data, **entry.options}
    if conf.get(CONF_RELAY_MODE) != RELAY_MODE_EMBEDDED:
        return (*_relay_target(entry), *_relay_auth(entry))
    try:
        port = await embedded_relay.async_acquire(hass, entry.entry_id, embedded_relay.EmbeddedConfig.from_conf(conf))
    except embedded_relay.EmbeddedRelayError as err:
        raise ConfigEntryNotReady(str(err)) from err
    # 이후 단계에서 setup 이 실패해도(NotReady 포함) on_unload 는 불리므로 refcount 가 안 샌다.
    entry.async_on_unload(lambda: embedded_relay.async_release(hass, entry.entry_id))
    return "127.0.0.1", port, None, None  # loopback 전용 observer 라 무인증


def _relay_target(entry: ConfigEntry) -> tuple[str, int]:
    # options 에서 설정 변경 가능(OptionsFlow) — 없으면 최초 설정값(entry.data) 사용.
    host = entry.options.get(CONF_HOST, entry.data[CONF_HOST])
    port = entry.options.get(CONF_PORT, entry.data[CONF_PORT])
    return host, port


def _relay_auth(entry: ConfigEntry) -> tuple[str | None, str | None]:
    """relay observer(9883)의 선택적 basic auth(zigbang addon 0.1.5+). 빈 문자열(미설정)은
    aiomqtt 에 무인증으로 그대로 넘기면 안 되니 None 으로 정규화한다."""
    username = entry.options.get(CONF_RELAY_USERNAME, entry.data.get(CONF_RELAY_USERNAME, ""))
    password = entry.options.get(CONF_RELAY_PASSWORD, entry.data.get(CONF_RELAY_PASSWORD, ""))
    return username or None, password or None


def _handle_relay_message(
    hass: HomeAssistant,
    entry_id: str,
    coordinator: ZigbangCoordinator,
    tp_id: str,
    payload: dict[str, Any],
) -> None:
    msg_code = payload.get("msgCode")
    data = payload.get("data")
    if not isinstance(data, dict):
        return

    # relay observer의 ocp/dataBus retain 캐시(zigbang/src/transport.rs의 merge_retain)는
    # tpId당 "가장 최근 메시지의 헤더(msgCode) + 그동안 관측된 모든 data 키의 합집합"을 재생한다
    # — 그래서 HA 재시작 직후 재생되는 메시지의 msgCode가 우연히 IDPEVENT여도 data 안에는 예전
    # Basic-AttrGroup 풀덤프의 wifiStrength/battery/dummyMode가 그대로 섞여 들어와있다(실측
    # 확인, 2026-08-27). msgCode로만 분기해서 한쪽 파서만 돌리면 이 필드들이 조용히 유실되니까
    # (wifi_signal/battery_raw가 재시작마다 unknown이 되는 원인), attrgroup류 필드 추출은
    # msgCode와 무관하게 항상 시도한다 — 해당 키가 없는 메시지(ACK 등)에는 그냥 no-op이라 안전.
    registry_patch = extract_pin_registry_patch(data)
    if registry_patch:
        _merge_pin_registry(coordinator, tp_id, registry_patch)
    attr_patch = extract_basic_attrgroup_patch(data)
    if attr_patch:
        _merge_state(coordinator, tp_id, attr_patch)

    if msg_code == "IDPEVENT":
        event = extract_idpevent(data, payload.get("msgDate"))
        if event is None:
            return

        if "event_type" not in event:
            # 638/660/661/662(보안설정 스위치 상태에코) — 활동기록이 아니라 연속상태라
            # event.py 활동엔티티로는 안 보내고 coordinator만 갱신한다. protocol.py 참조.
            _merge_state(coordinator, tp_id, event["patch"])
            return

        patch: dict[str, Any] = dict(event.get("patch") or {})
        if "locked" in event:
            patch["locked"] = event["locked"]
            # 622(잠금상태변경)는 락이 다시 정상 상태를 보고한 거라, 직전에 652(재밍)로 선 jammed
            # 플래그를 여기서 해제한다 — 652 자체엔 "풀림" 신호가 없어서 다음 상태보고를 그 대용으로
            # 쓴다(lock.py의 is_jammed 참조).
            patch["jammed"] = False

            access = event.get("access")
            pin_id = event.get("pin_id")
            pin_info = None
            if pin_id is not None:
                registry = coordinator.data.get(tp_id, {}).get("pin_registry", {})
                # registry 키는 (pinType, pinId) — pinId는 타입별로 독립적으로 매겨져 타입이
                # 다르면 겹칠 수 있다(api.py의 fetch_pin_registry 참조, 실측 확인된 버그
                # 2026-09-22). access가 곧 pinType 코드인 물리 자격증명(RFC/FGP/MST/NFC)은
                # 그 조합으로 바로 찾고, SVR처럼 access가 pinType이 아닌 경우만 pin_id
                # 단독으로 스캔한다(여러 타입이 같은 pinId를 쓰면 여전히 모호할 수 있음 —
                # 기존에도 있던 한계, pin_id 하나로만 키였을 때와 동일).
                pin_info = registry.get((access, pin_id)) if access is not None else None
                if pin_info is None:
                    pin_info = next((info for info in registry.values() if info.get("pin_id") == pin_id), None)

            # 레지스트리의 pinType이 이번 이벤트의 access와 일치할 때만 그 자격증명으로 확정한다.
            # access 값 자체가 대부분 pinType 코드와 동일하게 오므로(실측 2026-08-20: RFC=카드/키태그,
            # FGP=지문, MST=마스터/번호코드) 이 매칭 하나로 하드코딩된 access 허용목록 없이도 지금 아는
            # 코드는 물론 앞으로 나올 새 코드까지 커버된다. 불일치(RMC/AUTO/INDOOR처럼 pinId가 다른
            # 슬롯을 가리키거나 필러인 경우 등)는 자연스럽게 폴백으로 빠진다.
            #
            # SVR은 예외: "무슨 자격증명이냐"가 아니라 "원격으로 열렸다"는 채널을 뜻하는 값이라
            # pinType과 애초에 같을 수가 없다(실측 2026-08-21: HA가 등록해둔 영구 NFC 키로 407
            # 트리거하면 access="SVR", pinId/pin은 그 키의 진짜 값 그대로 옴 — 캡처에서 pin 필드가
            # 등록시 값과 정확히 일치해 확인). 예전엔 이걸 "임시키라 못 믿는다"고 오판해서 SVR 오픈은
            # 전부 unknown으로 떨어졌었는데, pinId 자체는 신뢰 가능한 걸로 실측 확인됐다 — method는
            # 그대로 "remote"로 두고(실제로 원격 트리거니까) name/pin_type만 레지스트리에서 채운다.
            if pin_info and access == "SVR":
                method = ACCESS_LABELS.get(access, access)
                user_name = pin_info.get("pin_name")
                event["pin_type"] = pin_info.get("pin_type")
                event["pin_name"] = pin_info.get("pin_name")
            elif pin_info and pin_info.get("pin_type") == access:
                method = PIN_TYPE_LABELS.get(access, access)
                user_name = pin_info.get("pin_name")
                event["pin_type"] = access
                event["pin_name"] = pin_info.get("pin_name")
            else:
                method = ACCESS_LABELS.get(access, access)
                user_name = None
                event["pin_type"] = None
                event["pin_name"] = None

            # 잠길 때(AUTO 자동재잠김/MNU 수동잠금 등)는 pinId가 대부분 필러라 method/name이
            # 항상 unknown으로 나온다 — 그걸로 직전 unlock의 "누가/무엇으로 열었는지" 상태를
            # 덮어쓰면 자동재잠김 한 번에 몇 초 만에 사라져서(실측 확인, 2026-08-21), 열릴 때
            # (locked=False)만 이 상태들을 갱신한다. event 자체(활동기록 엔티티용, event.py)는
            # 이 판별과 무관하게 이번 이벤트의 실제 결과를 그대로 담는다.
            if not event["locked"]:
                patch["last_access"] = access
                patch["last_pin_id"] = pin_id
                patch["last_method"] = method
                patch["last_user_name"] = user_name
                patch["last_unlock_at"] = event.get("at")

        _merge_state(coordinator, tp_id, patch)
        async_dispatcher_send(hass, SIGNAL_EVENT.format(entry_id, tp_id), event)
        return


def _handle_relay_session(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: ZigbangCoordinator, tp_id: str, online: bool, info: dict[str, Any]
) -> None:
    """락↔relay 접속상태 갱신(relay_client.OnSession). 락 메시지마다도 불리므로 바뀐 게 없으면 아무것도 안 함."""
    state = coordinator.data.get(tp_id, {})
    patch: dict[str, Any] = {}
    if state.get("relay_connected") != online:
        patch["relay_connected"] = online
        # relay 가 보낸 at 이 아니라 HA 수신시각 — 외부 relay 와 시계가 어긋나도 유예(entity.available)가 정확하게.
        patch["relay_changed_at"] = dt_util.utcnow()
        if not online:
            # 유예가 끝나는 시점에 엔티티 available 을 다시 계산시킴(그 사이 재접속했으면 그대로 available).
            # @callback 필수 — 일반 함수면 HA 가 워커 스레드에서 돌려서 async_write_ha_state 스레드 에러.
            @callback
            def _recheck_available(_now: Any) -> None:
                coordinator.async_update_listeners()

            entry.async_on_unload(async_call_later(hass, RELAY_OFFLINE_GRACE + 1, _recheck_available))
    if info.get("peer") and info["peer"] != state.get("relay_peer"):
        patch["relay_peer"] = info["peer"]
    if patch:
        _merge_state(coordinator, tp_id, patch)


def _merge_state(coordinator: ZigbangCoordinator, tp_id: str, patch: dict[str, Any]) -> None:
    new_data = dict(coordinator.data)
    new_data[tp_id] = {**new_data.get(tp_id, {}), **patch}
    coordinator.async_set_updated_data(new_data)


def _merge_pin_registry(coordinator: ZigbangCoordinator, tp_id: str, registry_patch: dict[tuple[str, int], dict[str, Any]]) -> None:
    """relay 로부터 온 부분patch를 기존 레지스트리에 얹는다(union) — 삭제는 반영 못 함(그래서
    button.py 의 수동새로고침은 이거 대신 _replace_pin_registry 를 씀).

    필드 단위로 merge한다(patch 쪽 값이 None인 필드는 기존 값을 유지) — 통째로 replace하면
    안 되는 이유: IDPEVENT(실제 언락) 메시지 자체에 그 pin의 pinInfoXXX가 이름 없이 같이 실려
    오는 경우가 있는데(모듈 docstring 참조, 실측 확인된 사례), _handle_relay_message가 이
    merge를 끝낸 직후 같은 메시지의 IDPEVENT 처리에서 방금 merge한 레지스트리를 바로 읽어
    last_user_name을 채운다 — 통째로 replace하면 REST로 이미 알고 있던 이름이 바로 그 순간에
    지워져서, method(예: "fingerprint")는 제대로 나오는데 이름만 빈 채로 뜬다(실측 확인,
    2026-09-22)."""
    new_data = dict(coordinator.data)
    state = dict(new_data.get(tp_id, {}))
    registry = dict(state.get("pin_registry", {}))
    for key, patch_info in registry_patch.items():
        existing = registry.get(key, {})
        registry[key] = {**existing, **{field: value for field, value in patch_info.items() if value is not None}}
    state["pin_registry"] = registry
    new_data[tp_id] = state
    coordinator.async_set_updated_data(new_data)


def _replace_pin_registry(coordinator: ZigbangCoordinator, tp_id: str, registry: dict[tuple[str, int], dict[str, Any]]) -> None:
    """REST 로 받은 전체 목록으로 통째로 교체 — 앱에서 pin 을 삭제한 경우도 정확히 반영."""
    new_data = dict(coordinator.data)
    state = dict(new_data.get(tp_id, {}))
    state["pin_registry"] = registry
    new_data[tp_id] = state
    coordinator.async_set_updated_data(new_data)
