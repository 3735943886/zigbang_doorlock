"""락↔relay 연결상태 센서, 직방 계정 등록 센서(계정 있을 때, 클래스 docstring 참조).

relay(0.1.7+)가 observer 로 내보내는 세션 이벤트(relay/session/<기기id>, relay/sessions 스냅샷)로 갱신 —
relay_client.py 의 OnSession 참조. 세션 이벤트가 없는 구버전 relay 에선 락 트래픽이 보이면 "연결"로만
바뀌고, observer 연결이 끊기면 "끊김"이 된다.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import _has_account
from .coordinator import ZigbangCoordinator
from .entity import ZigbangEntity, async_setup_lock_entities


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    has_account = _has_account(entry)
    async_setup_lock_entities(
        hass, entry, async_add_entities,
        lambda data, tp_id, lock_info: [
            ZigbangRelayConnectedSensor(data["coordinator"], tp_id, lock_info),
            # 직방 계정 등록 — 계정이 있을 때만 의미가 있음(없으면 확인할 목록이 없음).
            *([ZigbangCloudRegisteredSensor(data["coordinator"], tp_id, lock_info)] if has_account else []),
        ],
    )


class ZigbangRelayConnectedSensor(ZigbangEntity, BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "relay_connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _requires_relay = False  # 끊겨있다는 것 자체를 보여줘야 하므로 항상 available

    def __init__(self, coordinator: ZigbangCoordinator, tp_id: str, lock_info: dict[str, Any]) -> None:
        super().__init__(coordinator, tp_id, lock_info)
        self._attr_unique_id = f"{tp_id}_relay_connected"

    @property
    def is_on(self) -> bool | None:
        return self._state.get("relay_connected")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        changed_at = self._state.get("relay_changed_at")
        return {
            "peer": self._state.get("relay_peer"),
            "changed_at": changed_at.isoformat() if changed_at else None,
        }


class ZigbangCloudRegisteredSensor(ZigbangEntity, BinarySensorEntity):
    """이 도어락이 설정된 직방 계정의 도어락 목록에 있는지 — 시작/발견/새로고침 때 받은 목록 기준(미상이면 unknown).
    꺼져 있으면 아직 직방 등록 전이거나(relay 가 서버에 연결하는 모드여야 등록됨), 계정 없이/다른 계정으로 프로비저닝한
    도어락(등록 불가)이다. __init__.py 의 _schedule_cloud_link 참조."""

    _attr_has_entity_name = True
    _attr_translation_key = "cloud_registered"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:cloud-check"
    _requires_relay = False  # relay 연결과 무관한 클라우드 쪽 상태

    def __init__(self, coordinator: ZigbangCoordinator, tp_id: str, lock_info: dict[str, Any]) -> None:
        super().__init__(coordinator, tp_id, lock_info)
        self._attr_unique_id = f"{tp_id}_cloud_registered"

    @property
    def is_on(self) -> bool | None:
        return self._state.get("cloud_registered")
