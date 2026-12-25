"""Test the connected-device option and conservative registry cleanup."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bbox.const import DOMAIN
from custom_components.bbox.switch import (
    _async_remove_host_parental_control_switches,
    _host_mac_part,
)

from .const import DEVICES, SERIAL_NUMBER


@pytest.mark.parametrize(
    ("identifier", "connections", "expected"),
    [
        ("02_12_34_56_78_9a", {("mac", "02:12:34:56:78:9A")}, "02_12_34_56_78_9a"),
        ("02_12_34_56_78_9a", set(), None),
        ("02_12_34_56_78_9a", {("mac", "invalid")}, None),
        ("02_12_34_56_78_9a", {("mac", "02:12:34:56:78:9b")}, None),
        ("02_12_34_56_78_zz", {("mac", "02:12:34:56:78:9a")}, None),
    ],
)
def test_host_mac_identity(identifier, connections, expected):
    """Both identifier and MAC must agree."""
    device = SimpleNamespace(
        identifiers={(DOMAIN, f"{SERIAL_NUMBER}_{identifier}")},
        connections=connections,
    )
    assert _host_mac_part(device, SERIAL_NUMBER) == expected


def _host_switches(registry, config_entry):
    return [
        entity
        for entity in er.async_entries_for_config_entry(registry, config_entry.entry_id)
        if entity.domain == "switch"
        and entity.unique_id.endswith("_parental_control")
        and entity.unique_id.startswith(f"{SERIAL_NUMBER}_")
    ]


@pytest.mark.parametrize("options", [{}, {"track_devices": True}])
async def test_disable_host_switches(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    router: MagicMock,
    entity_registry: er.EntityRegistry,
    entity_id,
    options,
):
    """Disable, reload, refresh and enable without changing router identities."""
    hass.config_entries.async_update_entry(config_entry, options=options)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    devices = dr.async_get(hass)
    box = devices.async_get_device_by_identifier(
        (DOMAIN, SERIAL_NUMBER), config_entry.entry_id
    )
    assert box is not None
    before = {
        (e.entity_id, e.unique_id)
        for e in er.async_entries_for_device(
            entity_registry, box.id, include_disabled_entities=True
        )
    }
    hosts = _host_switches(entity_registry, config_entry)
    expected = {
        f"{SERIAL_NUMBER}_{host['macaddress'].replace(':', '_')}_parental_control"
        for host in DEVICES[0]["hosts"]["list"]
        if host.get("macaddress")
    }
    assert {e.unique_id for e in hosts} == expected
    entity_registry.async_update_entity(
        hosts[0].entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    for enabled in (False, True):
        hass.config_entries.async_update_entry(
            config_entry, options={"track_devices": enabled}
        )
        await hass.async_block_till_done()
        assert await hass.config_entries.async_reload(config_entry.entry_id)
        await hass.async_block_till_done()
        await config_entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        actual = {e.unique_id for e in _host_switches(entity_registry, config_entry)}
        assert actual == (expected if enabled else set())
        assert {
            (e.entity_id, e.unique_id)
            for e in er.async_entries_for_device(
                entity_registry, box.id, include_disabled_entities=True
            )
        } == before
        connected = hass.states.get(entity_id("sensor", "devices.hosts.active_count"))
        assert connected.state == "2"
        assert connected.attributes["total_known"] == 3


@pytest.mark.parametrize("shared", [True, False])
async def test_shared_host_preserved(
    hass, config_entry, router, entity_registry, shared
):
    """Keep legacy shared or foreign-owned devices and their switches."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    host = _host_switches(entity_registry, config_entry)[0]
    other = MockConfigEntry(domain="other", data={})
    other.add_to_hass(hass)
    devices = dr.async_get(hass)
    device = devices.async_get(host.device_id)
    assert device is not None
    owners = {other.entry_id}
    if shared:
        owners.add(config_entry.entry_id)
    # Current HA forbids creating a shared device. Simulate legacy registry
    # ownership only at the lookup boundary, leaving the real registry intact.
    guarded = SimpleNamespace(
        id=device.id,
        config_entries=owners,
        via_device_id=device.via_device_id,
        identifiers=device.identifiers,
        connections=device.connections,
    )
    lookup = devices.async_get

    def get_device(device_id):
        return guarded if device_id == device.id else lookup(device_id)

    with patch.object(type(devices), "async_get", side_effect=get_device):
        _async_remove_host_parental_control_switches(
            hass, config_entry, config_entry.runtime_data
        )
    assert entity_registry.async_get(host.entity_id) is not None
    assert devices.async_get(device.id) is not None
