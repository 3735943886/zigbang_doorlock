"""플랫폼 공용 베이스 엔티티 — device_info + 상태캐시 접근자."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo, Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MANUFACTURER, RELAY_OFFLINE_GRACE, SIGNAL_NEW_LOCK
from .coordinator import ZigbangCoordinator


def async_setup_lock_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[dict[str, Any], str, dict[str, Any]], Iterable[Entity]],
) -> None:
    """플랫폼 공용: 지금 아는 도어락마다 factory(hass.data 의 entry 데이터, tp_id, lock_info) 엔티티를 추가하고,
    실행 중 relay 에 새로 나타난 도어락(SIGNAL_NEW_LOCK)에도 같은 엔티티를 추가한다(재시작/리로드 없이).
    목록을 읽는 것과 시그널 연결 사이에 await 가 없어서 그 사이에 추가된 도어락을 놓치지 않는다."""
    data = hass.data[DOMAIN][entry.entry_id]
    entities = [entity for tp_id, lock_info in data["locks"].items() for entity in factory(data, tp_id, lock_info)]
    if entities:
        async_add_entities(entities)

    @callback
    def _add_lock(tp_id: str, lock_info: dict[str, Any]) -> None:
        new_entities = list(factory(hass.data[DOMAIN][entry.entry_id], tp_id, lock_info))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_NEW_LOCK.format(entry.entry_id), _add_lock))


class ZigbangEntity(CoordinatorEntity[ZigbangCoordinator]):
    # 락이 relay 에서 RELAY_OFFLINE_GRACE 초 넘게 끊겨있으면 unavailable — 연결상태 센서 자신만 False.
    _requires_relay = True

    def __init__(self, coordinator: ZigbangCoordinator, tp_id: str, lock_info: dict[str, Any]) -> None:
        super().__init__(coordinator)
        self._tp_id = tp_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, tp_id)},
            name=lock_info.get("name") or "Zigbang 도어락",
            manufacturer=MANUFACTURER,
            model=lock_info.get("model"),
        )

    @property
    def _state(self) -> dict[str, Any]:
        return self.coordinator.data.get(self._tp_id, {})

    @property
    def available(self) -> bool:
        if not super().available or not self._requires_relay:
            return super().available
        state = self._state
        # None(아직 모름: HA 시작 직후, 세션 이벤트 없는 구버전 relay)이면 예전처럼 available.
        if state.get("relay_connected") is not False:
            return True
        changed_at = state.get("relay_changed_at")
        return changed_at is not None and dt_util.utcnow() - changed_at < timedelta(seconds=RELAY_OFFLINE_GRACE)
